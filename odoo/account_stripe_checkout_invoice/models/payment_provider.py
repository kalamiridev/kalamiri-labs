import logging

import requests

from odoo import api, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.payment_stripe import utils as stripe_utils

_logger = logging.getLogger(__name__)

# The answers of the requests made for invoicing have the structure of this API version,
# whatever the version of payment_stripe or the default of the Stripe account is.
API_VERSION = "2024-06-20"


class StripeConnectionError(UserError):
    """No usable answer from Stripe now (connection, timeout, rate limit, Stripe error):
    the same request can be repeated later."""


class PaymentProvider(models.Model):
    _inherit = "payment.provider"

    @api.model
    def _stripe_checkout_get_provider(self, company):
        """The Stripe payment provider of the company (sudo), an active one first."""
        providers = self.sudo().search([("code", "=", "stripe"), ("company_id", "=", company.id)])
        return (providers.filtered(lambda p: p.state != "disabled") or providers)[:1]

    @api.model
    def _stripe_checkout_active_providers(self):
        """The Stripe providers whose Checkout payments are invoiced (sudo)."""
        providers = self.sudo().search([("code", "=", "stripe"), ("state", "in", ("enabled", "test"))])
        return providers.filtered(lambda p: p._stripe_checkout_is_active())

    def _stripe_checkout_is_active(self):
        """On for invoicing: enabled or in test mode, with the secret key and the webhook
        signing secret."""
        self.ensure_one()
        provider = self.sudo()
        return (
            provider.code == "stripe"
            and provider.state in ("enabled", "test")
            and bool(stripe_utils.get_secret_key(provider))
            and bool(stripe_utils.get_webhook_secret(provider))
        )

    def _stripe_checkout_mode(self):
        """'live' or 'test': the Stripe mode of the provider's keys and webhook."""
        self.ensure_one()
        return "live" if self.state == "enabled" else "test"

    # ------------------------------------------------------------------
    # Stripe API (read only), with the standard request of payment_stripe
    # ------------------------------------------------------------------
    def _stripe_checkout_request(self, endpoint, data=None):
        """GET an object of the Stripe API with the provider's secret key."""
        self.ensure_one()
        try:
            return self.sudo().with_context(stripe_checkout_api_version=True)._send_api_request(
                "GET", endpoint, data=data)
        except ValidationError as exc:
            raise self._stripe_checkout_error(exc) from exc

    def _stripe_checkout_list_all(self, endpoint, data=None):
        """All the items of a Stripe list (pages of 100)."""
        data = dict(data or {}, limit=100)
        items = []
        while True:
            answer = self._stripe_checkout_request(endpoint, data)
            items += answer.get("data") or []
            if not answer.get("has_more") or not items:
                return items
            data["starting_after"] = items[-1]["id"]

    def _get_stripe_extra_request_headers(self):
        """Override of payment_stripe: the requests made for invoicing ask for the API
        version the module reads (later keys win over the standard Stripe-Version)."""
        headers = super()._get_stripe_extra_request_headers()
        if self.env.context.get("stripe_checkout_api_version"):
            headers = dict(headers, **{"Stripe-Version": API_VERSION})
        return headers

    def _stripe_checkout_error(self, exc):
        """The error to show for a failed request: _send_api_request raises a
        ValidationError while handling the error of requests, which tells what happened."""
        _ = self.env._
        message = exc.args[0] if exc.args else str(exc)
        cause = exc.__cause__ or exc.__context__
        for _depth in range(10):
            if cause is None or isinstance(cause, requests.RequestException):
                break
            cause = cause.__cause__ or cause.__context__
        if not isinstance(cause, requests.RequestException):
            cause = None
        response = getattr(cause, "response", None)
        status = response.status_code if response is not None else None
        _logger.info("Stripe request failed (%s): %s", status or type(cause).__name__, message)
        if cause is not None and (status is None or status == 429 or status >= 500):
            return StripeConnectionError(_("Stripe is not available now: %s", message))
        if status == 401:
            return UserError(_(
                "Stripe did not accept the Secret Key of the Stripe payment provider: %s Check the key "
                "(Accounting > Configuration > Payment Providers > Stripe).", message))
        if status == 403:
            return UserError(_(
                "The Secret Key of the Stripe payment provider has no permission for this: %s Enter "
                "the secret key (sk_...) of the Stripe account (Accounting > Configuration > Payment "
                "Providers > Stripe).", message))
        return UserError(_(
            "Stripe answered with an error: %s Check that the keys of the Stripe payment provider "
            "(Accounting > Configuration > Payment Providers > Stripe) are from the same Stripe "
            "account and mode as the webhook, then try again.", message))
