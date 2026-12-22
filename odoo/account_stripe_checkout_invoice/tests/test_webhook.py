import json
from unittest.mock import patch

from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from odoo.addons.account_stripe_checkout_invoice.tools import stripe

from .common import WEBHOOK_SECRET, StripeCheckoutCommon

WEBHOOK_URL = "/payment/stripe/webhook"  # the standard webhook of payment_stripe


@tagged("post_install", "-at_install")
class TestStripeWebhook(StripeCheckoutCommon, HttpCase):

    def _post(self, payload, secret=WEBHOOK_SECRET, header=None):
        headers = {
            "Content-Type": "application/json",
            "Stripe-Signature": header if header is not None else stripe.sign(payload, secret),
            # As set by a proxy when the server has several databases.
            "X-Odoo-Database": self.env.cr.dbname,
        }
        return self.url_open(WEBHOOK_URL, data=payload, headers=headers)

    def _events(self):
        return self.env["stripe.event"].search([])

    def test_event_stored_once(self):
        payload = self._payload(self._session())
        with patch.object(self.env.registry["ir.cron"], "_trigger") as trigger:
            response = self._post(payload)
        self.assertEqual(response.status_code, 200)
        event = self._events()
        self.assertRecordValues(event, [{
            "name": "evt_1",
            "state": "received",
            "company_id": self.company.id,
            "session_id": "cs_test_1",
            "payment_intent_id": "pi_cs_test_1",
            "client_reference": "app-user-1",
            "customer_email": "ana@example.com",
            "amount_total": 39.0,
            "livemode": False,
        }])
        trigger.assert_called_once()
        # Stripe delivers the same event again: answered, not stored twice.
        self.assertEqual(self._post(payload).status_code, 200)
        self.assertEqual(len(self._events()), 1)

    @mute_logger("odoo.addons.account_stripe_checkout_invoice.models.stripe_event")
    def test_invalid_signature(self):
        payload = self._payload(self._session())
        self.assertEqual(self._post(payload, secret="whsec_other").status_code, 400)
        self.assertEqual(self._post(payload, header="").status_code, 400)
        self.assertEqual(self._post(payload, header=stripe.sign(payload, WEBHOOK_SECRET, timestamp=1)).status_code, 400)
        self.assertFalse(self._events())

    @mute_logger("odoo.addons.payment_stripe.controllers.main", "odoo.addons.payment_stripe.models.payment_transaction")
    def test_other_events_standard(self):
        """The events of Odoo's online payments go to the standard handler of payment_stripe."""
        payload = json.dumps({
            "id": "evt_2", "object": "event", "type": "payment_intent.succeeded", "livemode": False,
            "data": {"object": {"id": "pi_1", "object": "payment_intent", "description": "S00001-unknown"}},
        }).encode()
        self.assertEqual(self._post(payload).status_code, 200)
        self.assertFalse(self._events())

    def test_company_by_secret(self):
        """One webhook URL: the company is the one whose Stripe provider's signing secret fits."""
        company_data_2 = self.setup_other_company()
        company_2 = company_data_2["company"]
        self._setup_stripe_provider(company_2, "whsec_company_2", company_data_2["default_journal_bank"])
        payload = self._payload(self._session())
        self.assertEqual(self._post(payload, secret="whsec_company_2").status_code, 200)
        self.assertEqual(self.env["stripe.event"].sudo().search([]).company_id, company_2)

    @mute_logger("odoo.addons.account_stripe_checkout_invoice.models.stripe_event")
    def test_off_with_provider_disabled(self):
        """A disabled Stripe provider: its Checkout events are rejected (Stripe sends them again)."""
        self.provider.state = "disabled"
        self.assertEqual(self._post(self._payload(self._session())).status_code, 400)
        self.assertFalse(self._events())

    @mute_logger("odoo.addons.account_stripe_checkout_invoice.models.stripe_event")
    def test_url_check(self):
        """The signed test event of Test connection is answered, never stored."""
        payload = json.dumps({"id": "evt_odoo_url_check", "object": "event", "type": "odoo.url_check"}).encode()
        self.assertEqual(self._post(payload).status_code, 200)
        self.assertEqual(self._post(payload, secret="whsec_other").status_code, 400)
        self.assertFalse(self._events())
