import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch

import requests

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests.common import new_test_user

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

WEBHOOK_SECRET = "whsec_test_secret"
# 23:30 UTC on 14 October = 01:30 on 15 October in Zagreb (time zone of the issuer).
PAID_AT = int(datetime(2026, 10, 14, 23, 30, tzinfo=timezone.utc).timestamp())
CHECKOUT_EVENTS = ["checkout.session.completed", "checkout.session.async_payment_succeeded"]


def api_error(status=None):
    """The error of payment.provider._send_api_request: a ValidationError raised while
    handling the error of requests (HTTP status, or no answer)."""
    try:
        if status:
            response = requests.Response()
            response.status_code = status
            raise requests.exceptions.HTTPError(f"{status} Client Error", response=response)
        raise requests.exceptions.Timeout("timeout")
    except requests.RequestException as exc:
        try:
            raise ValidationError(f"The communication with the API failed. Details: {exc}")
        except ValidationError as error:
            return error


class FakeStripe:
    """Answers of the Stripe API, by endpoint (as payment.provider._send_api_request)."""

    def __init__(self):
        self.sessions = {}
        self.line_items = {}
        self.webhook_endpoints = [{
            "id": "we_1", "url": "https://odoo.example.com/payment/stripe/webhook", "status": "enabled",
            "enabled_events": ["payment_intent.succeeded", *CHECKOUT_EVENTS],
        }]
        self.failure = None  # {"status": 401} or {} (no answer)
        self.calls = []

    def request(self, method, endpoint, data=None):
        self.calls.append(endpoint)
        if self.failure is not None:
            raise api_error(**self.failure)
        parts = endpoint.split("/")
        if endpoint.endswith("/line_items"):
            return {"object": "list", "data": self.line_items[parts[2]], "has_more": False}
        if endpoint.startswith("checkout/sessions/"):
            return self.sessions[parts[2]]
        if endpoint == "webhook_endpoints":
            return {"object": "list", "data": self.webhook_endpoints, "has_more": False}
        return {"object": "list", "data": [], "has_more": False}


class StripeCheckoutCommon(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A database installed with another language only has no English: the customer of an
        # English Checkout then gets the default language.
        cls.env["res.lang"]._activate_lang("en_US")
        cls.company = cls.company_data["company"]
        if not cls.company.country_id:
            cls.company.country_id = cls.env.ref("base.us")
        cls.country_code = cls.company.country_id.code
        cls.foreign_country = cls.env.ref("base.de") if cls.country_code != "DE" else cls.env.ref("base.fr")
        cls.currency_code = cls.company.currency_id.name.lower()

        cls.issuer = new_test_user(
            cls.env, login="stripe_issuer", groups="base.group_user,account.group_account_invoice",
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)], tz="Europe/Zagreb", lang="en_US",
        )
        # No sales journal: the default sales journal of the company.
        cls.company.stripe_checkout_user_id = cls.issuer
        cls.provider = cls._setup_stripe_provider(cls.company, WEBHOOK_SECRET, cls.company_data["default_journal_bank"])
        cls.tax_included = cls.env["account.tax"].create({
            "name": "VAT 25 % included",
            "amount": 25.0,
            "type_tax_use": "sale",
            "price_include_override": "tax_included",
            "company_id": cls.company.id,
        })
        cls.licence = cls.env["product.product"].create({
            "name": "Annual licence",
            "type": "service",
            "list_price": 39.0,
            "taxes_id": [Command.set(cls.tax_included.ids)],
            "stripe_id": "price_licence",
        })
        cls.addon = cls.env["product.product"].create({
            "name": "Add-on",
            "type": "service",
            "taxes_id": [Command.set(cls.tax_included.ids)],
            "stripe_id": "prod_addon",
        })

    @classmethod
    def _setup_stripe_provider(cls, company, webhook_secret, journal):
        """The Stripe payment provider of the company in test mode (as payment's tests
        prepare it: a copy of the Stripe provider when the company has none)."""
        Provider = cls.env["payment.provider"].sudo()
        provider = Provider.search([("code", "=", "stripe"), ("company_id", "=", company.id)], limit=1)
        if not provider:
            provider = Provider.search([("code", "=", "stripe")], limit=1).copy({"company_id": company.id, "state": "disabled"})
        provider.write({
            "stripe_publishable_key": "pk_test_123",
            "stripe_secret_key": "sk_test_123",
            "stripe_webhook_secret": webhook_secret,
            "state": "test",
        })
        provider.journal_id = journal
        return provider

    def setUp(self):
        super().setUp()
        self.stripe = FakeStripe()
        patcher = patch.object(
            self.env.registry["payment.provider"], "_send_api_request",
            lambda provider, method, endpoint, **kwargs: self.stripe.request(method, endpoint, kwargs.get("data")))
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------
    # Stripe objects
    # ------------------------------------------------------------------
    def _item(self, price="price_licence", product="prod_licence", quantity=1, subtotal=3900, discount=0):
        return {
            "id": f"li_{price}",
            "object": "item",
            "description": "Annual licence",
            "quantity": quantity,
            "currency": self.currency_code,
            "amount_subtotal": subtotal,
            "amount_discount": discount,
            "amount_tax": 0,
            "amount_total": subtotal - discount,
            "price": {"id": price, "object": "price", "product": product, "unit_amount": subtotal // quantity},
        }

    def _session(self, session_id="cs_test_1", items=None, total=None, email="ana@example.com",
                 name="Ana Horvat", country=None, tax_ids=None, payment_status="paid", mode="payment",
                 locale="en", payment_method="card"):
        items = items if items is not None else [self._item()]
        if total is None:
            total = sum(item["amount_total"] for item in items)
        session = {
            "id": session_id,
            "object": "checkout.session",
            "mode": mode,
            "payment_status": payment_status,
            "currency": self.currency_code,
            "amount_total": total,
            "client_reference_id": "app-user-1",
            "locale": locale,
            "created": PAID_AT - 60,
            "customer_details": {
                "email": email,
                "name": name,
                "phone": None,
                "address": {"country": country or self.country_code, "line1": None, "city": None,
                            "postal_code": "10000"},
                "tax_ids": tax_ids or [],
            },
            "payment_intent": {
                "id": f"pi_{session_id}",
                "object": "payment_intent",
                "created": PAID_AT - 30,
                "latest_charge": {
                    "id": f"ch_{session_id}",
                    "object": "charge",
                    "created": PAID_AT,
                    "payment_method_details": {"type": payment_method},
                },
            },
        }
        self.stripe.sessions[session_id] = session
        self.stripe.line_items[session_id] = items
        return session

    def _payload(self, session, event_id="evt_1", event_type="checkout.session.completed", livemode=False):
        webhook_session = dict(session, payment_intent=session["payment_intent"]["id"])
        return json.dumps({
            "id": event_id,
            "object": "event",
            "type": event_type,
            "livemode": livemode,
            "created": PAID_AT + 1,
            "data": {"object": webhook_session},
        }).encode()

    def _receive(self, session, event_id="evt_1", **kwargs):
        self.env["stripe.event"].sudo()._stripe_receive(self.company, self._payload(session, event_id, **kwargs))
        return self.env["stripe.event"].search([("name", "=", event_id)])

    def _process(self, session, event_id="evt_1", **kwargs):
        event = self._receive(session, event_id, **kwargs)
        event._stripe_process()
        return event

    @contextmanager
    def _send_fails(self, message="The mail server is not available."):
        from odoo.exceptions import UserError
        with patch.object(self.env.registry["account.move.send"], "_generate_and_send_invoices",
                          side_effect=UserError(message)):
            yield
