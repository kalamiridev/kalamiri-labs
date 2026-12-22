import json

import requests

from odoo import fields, models
from odoo.exceptions import UserError

from odoo.addons.payment_stripe import utils as stripe_utils
from odoo.addons.payment_stripe.controllers.main import StripeController

from ..tools import stripe
from .stripe_event import HANDLED_EVENTS, URL_CHECK_EVENT


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    stripe_checkout_sale_journal_id = fields.Many2one(
        related="company_id.stripe_checkout_sale_journal_id", readonly=False,
        domain="[('type', '=', 'sale'), ('company_id', '=', company_id)]")
    stripe_checkout_user_id = fields.Many2one(
        related="company_id.stripe_checkout_user_id", readonly=False,
        domain="[('share', '=', False), ('company_ids', 'in', company_id)]")

    def action_stripe_checkout_open_provider(self):
        """The Stripe payment provider of the company: keys, webhook, mode, payment journal."""
        self.ensure_one()
        company = self.company_id
        provider = company._stripe_checkout_provider()
        if not provider:
            # A company created after Stripe was installed: a copy of the Stripe provider,
            # disabled and without keys, as Odoo's payment module prepares one.
            template = self.env.ref("payment.payment_provider_stripe", raise_if_not_found=False)
            if not template:
                raise UserError(self.env._(
                    "There is no Stripe payment provider. Create it in Accounting > Configuration > "
                    "Payment Providers."))
            provider = template.sudo().copy({"company_id": company.id, "state": "disabled"})
        return {
            "type": "ir.actions.act_window",
            "res_model": "payment.provider",
            "res_id": provider.id,
            "views": [(False, "form")],
            "target": "current",
        }

    def action_stripe_checkout_test_connection(self):
        """Settings are saved by the button click before the action runs."""
        self.ensure_one()
        _ = self.env._
        company = self.company_id
        provider = company._stripe_checkout_provider()
        problems = company._stripe_checkout_setting_problems()
        where = _("Stripe payment provider: Accounting > Configuration > Payment Providers > Stripe.")
        if not provider or provider.state not in ("enabled", "test") or not stripe_utils.get_secret_key(provider):
            raise UserError("\n".join(problems + [where]))
        for endpoint in ("checkout/sessions", "payment_intents", "charges"):
            provider._stripe_checkout_request(endpoint, {"limit": 1})
        mode = provider._stripe_checkout_mode()
        mode_name = _("test mode") if mode == "test" else _("live mode")
        warnings = problems
        key_mode = stripe.key_mode(stripe_utils.get_secret_key(provider))
        if key_mode and key_mode != mode:
            warnings.append(_(
                "The Secret Key is a Stripe %(key_mode)s key, but the Stripe payment provider is in "
                "%(provider_mode)s. Set the provider State to Test Mode for test keys and to Enabled "
                "for live keys.",
                key_mode=_("live mode") if key_mode == "live" else _("test mode"), provider_mode=mode_name))
        endpoint_problem, endpoint_url = self._stripe_checkout_endpoint_problem(provider)
        if endpoint_problem:
            warnings.append(endpoint_problem)
        webhook_problem = endpoint_url and self._stripe_checkout_webhook_problem(provider, endpoint_url)
        if webhook_problem:
            warnings.append(webhook_problem)
        last_event = self.env["stripe.event"].search([("company_id", "=", company.id)], limit=1)
        if last_event and last_event.livemode != (mode == "live"):
            warnings.append(_(
                "The last event received from Stripe is from %(event_mode)s, but the Stripe payment "
                "provider is in %(provider_mode)s. Use the keys and the webhook of the same mode.",
                event_mode=_("live mode") if last_event.livemode else _("test mode"), provider_mode=mode_name))
        message = _("Connection to Stripe successful (%s).", mode_name)
        if endpoint_url and stripe_utils.get_webhook_secret(provider) and not webhook_problem:
            message += " " + _("The webhook URL %s leads to this database.", endpoint_url)
        if warnings:
            message += "\n" + "\n".join(warnings + [where])
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Stripe Checkout invoices"),
                "message": message,
                "type": "warning" if warnings else "success",
                "sticky": bool(warnings),
            },
        }

    def _stripe_checkout_endpoint_problem(self, provider):
        """The webhook endpoint of Odoo in Stripe must send the Checkout events (the button
        Generate your webhook of the provider adds only the events of online payments).
        Returns (warning or None, URL of the endpoint in Stripe or None)."""
        _ = self.env._
        try:
            endpoints = provider._stripe_checkout_list_all("webhook_endpoints")
        except UserError as exc:
            return _("The webhook endpoints could not be read from Stripe: %s", exc.args[0]), None
        path = StripeController._webhook_url
        endpoints = [
            endpoint for endpoint in endpoints
            if (endpoint.get("url") or "").split("?")[0].rstrip("/").endswith(path) and endpoint.get("status") != "disabled"
        ]
        if not endpoints:
            return _(
                "Stripe has no webhook endpoint ending with %(path)s (in this mode of Stripe). In Stripe "
                "(Developers > Webhooks) change the URL of the endpoint to https://<address of this Odoo>"
                "%(path)s, or add one, with the events %(events)s.",
                path=path, events=", ".join(HANDLED_EVENTS)), None
        url = endpoints[0]["url"]
        enabled = {event for endpoint in endpoints for event in endpoint.get("enabled_events") or []}
        missing = [event for event in HANDLED_EVENTS if "*" not in enabled and event not in enabled]
        if missing:
            return _(
                "The webhook endpoint in Stripe does not send the events %s. Add them to the endpoint "
                "in Stripe (Developers > Webhooks).", ", ".join(missing)), url
        return None, url

    def _stripe_checkout_webhook_problem(self, provider, url):
        """Send a signed test event to the URL Stripe uses, as Stripe would: only the database
        with this provider's signing secret accepts it. Returns a warning or None."""
        _ = self.env._
        secret = stripe_utils.get_webhook_secret(provider.sudo())
        if not secret:
            return None
        payload = json.dumps({"id": "evt_odoo_url_check", "object": "event", "type": URL_CHECK_EVENT}).encode()
        headers = {"Content-Type": "application/json", "Stripe-Signature": stripe.sign(payload, secret)}
        try:
            response = requests.post(url, data=payload, headers=headers, timeout=(5, 15))
        except requests.RequestException as exc:
            return _("The webhook URL %(url)s cannot be reached: %(error)s", url=url, error=exc)
        if response.status_code == 200:
            return None
        if response.status_code == 400:
            return _(
                "The webhook URL %s leads to an Odoo that does not know the Webhook Signing Secret of "
                "this Stripe payment provider: the URL leads to another database (see the README of "
                "the module, section Database).", url)
        if response.status_code == 404:
            return _(
                "The webhook URL %s does not lead to this database (HTTP 404): the server does not "
                "know which database to use, or the module is not installed there. See the README "
                "of the module, section Database.", url)
        return _("The webhook URL %(url)s answered with HTTP %(code)s.", url=url, code=response.status_code)
