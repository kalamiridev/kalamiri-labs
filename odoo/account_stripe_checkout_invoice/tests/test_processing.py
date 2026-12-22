from datetime import date
from unittest.mock import Mock, patch

import psycopg2

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from odoo.addons.account_stripe_checkout_invoice.models.payment_provider import API_VERSION
from odoo.addons.account_stripe_checkout_invoice.tools import stripe
from odoo.addons.payment_stripe import const as stripe_const

from .common import WEBHOOK_SECRET, StripeCheckoutCommon


@tagged("post_install", "-at_install")
class TestStripeProcessing(StripeCheckoutCommon):

    def _licence_invoices(self):
        return self.env["account.move"].search([
            ("move_type", "=", "out_invoice"),
            ("company_id", "=", self.company.id),
            ("invoice_line_ids.product_id", "=", self.licence.id),
        ])

    def assertDone(self, event):
        self.assertEqual(event.state, "done", event.message)

    # ------------------------------------------------------------------
    # Successful flow
    # ------------------------------------------------------------------
    def test_paid_session_invoiced_paid_and_sent(self):
        event = self._process(self._session())
        self.assertDone(event)
        invoice = event.invoice_id
        self.assertRecordValues(invoice, [{
            "move_type": "out_invoice",
            "state": "posted",
            "journal_id": self.company_data["default_journal_sale"].id,
            "currency_id": self.company.currency_id.id,
            "invoice_user_id": self.issuer.id,
            "invoice_date": fields.Date.context_today(invoice.with_context(tz="Europe/Zagreb")),
            # Paid at 01:30 on 15 October in the issuer's time zone (23:30 UTC on the 14th).
            "delivery_date": date(2026, 10, 15),
            "ref": False,  # the Stripe IDs are on the payment and the event, not printed as the customer reference
            "invoice_origin": False,  # technical IDs stay on the event, not on the printed invoice
            "amount_total": 39.0,
            "amount_untaxed": 31.2,
            "is_move_sent": True,
        }])
        self.assertIn(invoice.payment_state, ("paid", "in_payment"))
        payment = invoice.matched_payment_ids
        self.assertRecordValues(payment, [{
            "journal_id": self.company_data["default_journal_bank"].id,
            "date": date(2026, 10, 15),
            "amount": 39.0,
            "memo": "pi_cs_test_1",
        }])
        # The payment method of the Stripe payment provider, as for its online payments.
        self.assertEqual(payment.payment_method_line_id.payment_provider_id, self.provider)
        self.assertRecordValues(invoice.partner_id, [{
            "name": "Ana Horvat",
            "email": "ana@example.com",
            "is_company": False,
            "country_id": self.company.country_id.id,
            "lang": "en_US",
        }])
        self.assertEqual(invoice.invoice_line_ids.product_id, self.licence)
        if "l10n_hr_cis_payment_method" in invoice._fields:
            # Croatian Fiscalization 1.0 installed: the payment method actually used in Stripe.
            self.assertEqual(invoice.l10n_hr_cis_payment_method, "K")
        self.assertEqual(event.message, False)

    def test_default_sales_journal(self):
        """No Stripe sales journal: the default sales journal of the company, as for any invoice."""
        self.assertFalse(self.company.stripe_checkout_sale_journal_id)
        default_journal = self.env["account.move"].with_company(self.company).new(
            {"move_type": "out_invoice"}).journal_id
        event = self._process(self._session())
        self.assertDone(event)
        self.assertEqual(event.invoice_id.journal_id, default_journal)

    def test_chosen_sales_journal(self):
        journal = self.env["account.journal"].create({
            "name": "Stripe sales", "code": "STRS", "type": "sale", "company_id": self.company.id,
            "default_account_id": self.company_data["default_journal_sale"].default_account_id.id,
        })
        self.company.stripe_checkout_sale_journal_id = journal
        event = self._process(self._session())
        self.assertDone(event)
        self.assertEqual(event.invoice_id.journal_id, journal)

    def test_product_by_stripe_product_id(self):
        event = self._process(self._session(items=[self._item(price="price_new", product="prod_addon")]))
        self.assertDone(event)
        self.assertEqual(event.invoice_id.invoice_line_ids.product_id, self.addon)

    def test_fiscalization_payment_method(self):
        if "l10n_hr_cis_payment_method" not in self.env["account.move"]._fields:
            self.skipTest("Croatian Fiscalization 1.0 (l10n_hr_cis) is not installed")
        for stripe_type, method in (("link", "K"), ("sepa_debit", "T"), ("paypal", "O")):
            session = self._session(f"cs_{stripe_type}", payment_method=stripe_type)
            event = self._process(session, f"evt_{stripe_type}")
            self.assertDone(event)
            self.assertEqual(event.invoice_id.l10n_hr_cis_payment_method, method, stripe_type)

    def test_existing_individual(self):
        ana = self.env["res.partner"].create({"name": "Ana H.", "email": "ANA@example.com"})
        # A contact person of a company with the same e-mail is not the private customer.
        company = self.env["res.partner"].create({"name": "Firma d.o.o.", "is_company": True})
        self.env["res.partner"].create({"name": "Ana", "email": "ana@example.com", "parent_id": company.id})
        event = self._process(self._session())
        self.assertDone(event)
        self.assertEqual(event.invoice_id.partner_id, ana)

    def test_company_with_tax_id(self):
        session = self._session(name="Firma d.o.o.", tax_ids=[{"type": "eu_vat", "value": "BE0477472701"}])
        event = self._process(session)
        self.assertDone(event)
        self.assertRecordValues(event.invoice_id.partner_id, [{
            "name": "Firma d.o.o.", "is_company": True, "vat": "BE0477472701",
        }])
        # The next payment of the same company finds it by its VAT number.
        self._session("cs_test_2", name="Firma", email="other@example.com",
                      tax_ids=[{"type": "eu_vat", "value": "be 0477472701"}])
        event_2 = self._process(self.stripe.sessions["cs_test_2"], "evt_2")
        self.assertEqual(event_2.invoice_id.partner_id, event.invoice_id.partner_id)

    def test_company_with_another_tax_id(self):
        """The same e-mail (e.g. of an accountant) at a company with another VAT number: another company."""
        other = self.env["res.partner"].create({
            "name": "Prva d.o.o.", "is_company": True, "vat": "BE0477472701", "email": "racuni@example.com",
        })
        event = self._process(self._session(
            name="Druga d.o.o.", email="racuni@example.com", tax_ids=[{"type": "eu_vat", "value": "BE0428759497"}]))
        self.assertDone(event)
        self.assertNotEqual(event.invoice_id.partner_id, other)
        self.assertRecordValues(event.invoice_id.partner_id, [{"name": "Druga d.o.o.", "vat": "BE0428759497"}])

    def test_company_missing_data_filled(self):
        """An existing company gets only what it does not have: the VAT number, the e-mail."""
        without_vat, without_email = self.env["res.partner"].create([
            {"name": "Bez OIB-a d.o.o.", "is_company": True, "email": "ured@example.com"},
            {"name": "Bez e-poste d.o.o.", "is_company": True, "vat": "BE0428759497"},
        ])
        event = self._process(self._session(
            name="X", email="ured@example.com", tax_ids=[{"type": "eu_vat", "value": "BE0477472701"}]))
        self.assertDone(event)
        self.assertEqual(event.invoice_id.partner_id, without_vat)
        self.assertRecordValues(without_vat, [{"name": "Bez OIB-a d.o.o.", "vat": "BE0477472701"}])
        event = self._process(self._session(
            "cs_test_2", name="Y", email="kupac@example.com",
            tax_ids=[{"type": "eu_vat", "value": "BE0428759497"}]), "evt_2")
        self.assertDone(event)
        self.assertEqual(event.invoice_id.partner_id, without_email)
        self.assertRecordValues(without_email, [{"name": "Bez e-poste d.o.o.", "email": "kupac@example.com"}])

    def test_payment_term_of_customer_not_used(self):
        """The invoice is already paid: no due date in 30 days, no early payment discount."""
        term = self.env["account.payment.term"].create({
            "name": "30 days, 2 % discount", "early_discount": True, "discount_percentage": 2, "discount_days": 10,
            "line_ids": [Command.create({"value": "percent", "value_amount": 100, "nb_days": 30})],
        })
        self.env["res.partner"].create({
            "name": "Ana", "email": "ana@example.com", "property_payment_term_id": term.id})
        event = self._process(self._session())
        self.assertDone(event)
        invoice = event.invoice_id
        self.assertFalse(invoice.invoice_payment_term_id)
        self.assertEqual(invoice.invoice_date_due, invoice.invoice_date)
        self.assertEqual(invoice.matched_payment_ids.amount, 39.0)

    def test_payment_in_currency_of_invoice(self):
        """The payment is in the currency paid in Stripe, whatever the currency of the journal is."""
        currency = self.setup_other_currency("CHF", rates=[("2026-01-01", 2.0)])
        journal = self.company_data["default_journal_bank"]
        journal.currency_id = self.company.currency_id
        session = self._session()
        session["currency"] = "chf"
        event = self._process(session)
        self.assertDone(event)
        self.assertEqual(event.invoice_id.currency_id, currency)
        self.assertRecordValues(event.invoice_id.matched_payment_ids, [{"amount": 39.0, "currency_id": currency.id}])

    def test_several_lines_and_quantity(self):
        items = [self._item(), self._item(price="price_x", product="prod_addon", quantity=3, subtotal=3000)]
        event = self._process(self._session(items=items))
        self.assertDone(event)
        self.assertEqual(event.invoice_id.invoice_line_ids.mapped("quantity"), [1, 3])
        self.assertEqual(event.invoice_id.amount_total, 69.0)

    # ------------------------------------------------------------------
    # Discounts
    # ------------------------------------------------------------------
    def test_discount_percent(self):
        event = self._process(self._session(items=[self._item(discount=390)]))
        self.assertDone(event)
        line = event.invoice_id.invoice_line_ids
        self.assertRecordValues(line, [{"price_unit": 39.0, "discount": 10.0}])
        self.assertEqual(event.invoice_id.amount_total, 35.1)

    def test_discount_in_unit_price_when_percent_misses(self):
        # 3.33 off 1000.00 is 0.333 %: rounded to 0.33 % it would be 996.70 instead of 996.67.
        event = self._process(self._session(items=[self._item(subtotal=100000, discount=333)]))
        self.assertDone(event)
        self.assertRecordValues(event.invoice_id.invoice_line_ids, [{"price_unit": 996.67, "discount": 0.0}])
        self.assertEqual(event.invoice_id.amount_total, 996.67)

    def test_discount_with_taxes_rounded_globally(self):
        # 10.00 % is right for the line, but the total of the invoice would be 13549.03.
        self.company.tax_calculation_rounding_method = "round_globally"
        event = self._process(self._session(items=[self._item(quantity=7, subtotal=1505448, discount=150544)]))
        self.assertDone(event)
        self.assertEqual(event.invoice_id.amount_total, 13549.04)

    def test_nothing_paid_skipped(self):
        session = self._session(items=[self._item(discount=3900)], payment_status="no_payment_required")
        event = self._process(session)
        self.assertEqual(event.state, "skipped")
        self.assertFalse(event.invoice_id)

    # ------------------------------------------------------------------
    # What is not invoiced automatically
    # ------------------------------------------------------------------
    def test_unpaid_then_async_payment(self):
        session = self._session(payment_status="unpaid", payment_method="sepa_debit")
        event = self._process(session)
        self.assertEqual(event.state, "skipped")
        self.assertFalse(event.invoice_id)
        session["payment_status"] = "paid"
        event_2 = self._process(session, "evt_2", event_type="checkout.session.async_payment_succeeded")
        self.assertDone(event_2)

    def test_subscription_skipped(self):
        event = self._process(self._session(mode="subscription"))
        self.assertEqual(event.state, "skipped")

    def test_same_session_invoiced_once(self):
        session = self._session()
        event = self._process(session)
        event_2 = self._process(session, "evt_2", event_type="checkout.session.async_payment_succeeded")
        self.assertEqual(event_2.state, "skipped")
        self.assertEqual(event_2.invoice_id, event.invoice_id)
        self.assertEqual(len(self._licence_invoices()), 1)

    def test_two_events_of_a_session_not_at_the_same_time(self):
        """While another worker processes an event of the same Checkout Session, this one waits."""
        session = self._session()
        event = self._receive(session)
        other = self._receive(session, "evt_2", event_type="checkout.session.async_payment_succeeded")
        with patch.object(self.env.registry["stripe.event"], "try_lock_for_update", lambda events: events - other):
            event._stripe_process()
        self.assertEqual(event.state, "received")
        self.assertFalse(event.invoice_id)
        event._stripe_process()
        self.assertDone(event)

    def test_refunded_payment_needs_review(self):
        session = self._session()
        session["payment_intent"]["latest_charge"].update(amount_refunded=1000)
        event = self._process(session)
        self.assertEqual(event.state, "review")
        self.assertIn("10.00", event.message)
        self.assertFalse(event.invoice_id)
        event.action_process()
        self.assertDone(event)
        self.assertEqual(event.invoice_id.amount_total, 39.0)

    def test_foreign_customer_needs_review(self):
        event = self._process(self._session(country=self.foreign_country.code))
        self.assertEqual(event.state, "review")
        # Messages are in the language of the user the invoices are issued by.
        self.assertIn(self.foreign_country.with_context(lang=self.issuer.lang).name, event.message)
        self.assertFalse(event.invoice_id)
        event.action_process()
        self.assertDone(event)
        self.assertTrue(event.reviewed)
        self.assertEqual(event.invoice_id.partner_id.country_id, self.foreign_country)

    def test_skip(self):
        event = self._process(self._session(country=self.foreign_country.code))
        event.action_skip()
        self.assertEqual(event.state, "skipped")
        event._stripe_process()
        self.assertFalse(event.invoice_id)

    # ------------------------------------------------------------------
    # Errors
    # ------------------------------------------------------------------
    def test_unknown_product(self):
        event = self._process(self._session(items=[self._item(price="price_unknown", product="prod_unknown")]))
        self.assertEqual(event.state, "error")
        self.assertIn("price_unknown", event.message)
        self.assertFalse(event.invoice_id)
        self.assertFalse(self.env["res.partner"].search([("email", "=", "ana@example.com")]))
        # Linked afterwards: processed again with the button.
        self.addon.stripe_id = "prod_unknown"
        event.action_process()
        self.assertDone(event)

    def test_tax_not_included_in_price(self):
        self.licence.taxes_id = self.company_data["default_tax_sale"]
        event = self._process(self._session())
        self.assertEqual(event.state, "error")
        self.assertIn(self.company_data["default_tax_sale"].name, event.message)
        self.assertFalse(event.invoice_id)
        self.assertFalse(self._licence_invoices())

    def test_amount_differs(self):
        event = self._process(self._session(total=4400))  # e.g. shipping costs
        self.assertEqual(event.state, "error")
        self.assertFalse(self._licence_invoices())

    def test_live_event_with_provider_in_test_mode(self):
        event = self._process(self._session(), livemode=True)
        self.assertEqual(event.state, "error")
        self.assertIn("live mode", event.message)
        self.assertFalse(self.stripe.calls)

    def test_provider_disabled(self):
        event = self._receive(self._session())
        self.provider.state = "disabled"
        event._stripe_process()
        self.assertEqual(event.state, "error")
        self.assertIn("disabled", event.message)
        self.assertFalse(self.stripe.calls)

    def test_missing_settings(self):
        self.company.stripe_checkout_user_id = False
        event = self._process(self._session())
        self.assertEqual(event.state, "error")
        self.assertIn("issued by", event.message)

    def test_stripe_not_available(self):
        for failure in ({}, {"status": 503}):
            self.stripe.failure = failure
            name = failure.get("status", "timeout")
            event = self._process(self._session(f"cs_{name}"), f"evt_{name}")
            self.assertEqual(event.state, "received")
            self.assertIn("not available", event.message)
            # Processed again by the cron, which takes the received events.
            self.stripe.failure = None
            event._stripe_process()
            self.assertDone(event)

    def test_concurrent_change_tried_again(self):
        """The same data changed by another transaction: tried again automatically, not an error."""
        event = self._receive(self._session())
        with patch.object(self.env.registry["stripe.event"], "_stripe_register_payment",
                          side_effect=psycopg2.errors.SerializationFailure("concurrent update")):
            event._stripe_process()
        self.assertEqual(event.state, "received")
        self.assertIn("automatically", event.message)
        self.assertFalse(self._licence_invoices())
        event._stripe_process()
        self.assertDone(event)

    def test_secret_key_refused(self):
        self.stripe.failure = {"status": 401}
        event = self._process(self._session())
        self.assertEqual(event.state, "error")
        self.assertIn("Secret Key", event.message)
        self.assertFalse(event.invoice_id)

    def test_sending_fails_then_sent(self):
        with self._send_fails():
            event = self._process(self._session())
        self.assertEqual(event.state, "error")
        self.assertIn("mail server", event.message)
        invoice = event.invoice_id
        self.assertEqual(invoice.state, "posted")
        self.assertIn(invoice.payment_state, ("paid", "in_payment"))
        # Processed again: only sent, no second invoice.
        event.action_process()
        self.assertDone(event)
        self.assertEqual(event.invoice_id, invoice)
        self.assertEqual(len(self._licence_invoices()), 1)

    @mute_logger("odoo.addons.account_stripe_checkout_invoice.models.stripe_event")
    def test_unexpected_error_when_sending(self):
        """The invoice exists: the message must not tell the user to make another one."""
        with patch.object(self.env.registry["account.move.send"], "_generate_and_send_invoices",
                          side_effect=ValueError("broken")):
            event = self._process(self._session())
        self.assertEqual(event.state, "error")
        self.assertIn(event.invoice_id.name, event.message)
        self.assertNotIn("invoice the payment yourself", event.message)

    def test_customer_without_email(self):
        event = self._process(self._session(
            email=None, name="Firma", tax_ids=[{"type": "eu_vat", "value": "BE0477472701"}]))
        self.assertEqual(event.state, "error")
        self.assertIn("e-mail", event.message)
        invoice = event.invoice_id
        self.assertEqual(invoice.state, "posted")
        self.assertFalse(invoice.is_move_sent)
        invoice.partner_id.email = "firma@example.com"
        event.action_process()
        self.assertDone(event)
        self.assertEqual(event.invoice_id, invoice)

    # ------------------------------------------------------------------
    # Settings and products
    # ------------------------------------------------------------------
    def test_settings_admin_only(self):
        # A user who may change companies (Access Rights), but not the settings.
        manager = new_test_user(self.env, login="stripe_erp_manager", groups="base.group_user,base.group_erp_manager",
                                company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        company = self.company.with_user(manager)
        company.check_access("write")  # the company itself may be changed
        for field, value in (
            ("stripe_checkout_sale_journal_id", self.company_data["default_journal_sale"].id),
            ("stripe_checkout_user_id", manager.id),
        ):
            with self.assertRaises(AccessError, msg=field):
                company.write({field: value})

    def test_webhook_url(self):
        settings = self.env["res.config.settings"].create({})
        target = "odoo.addons.account_stripe_checkout_invoice.models.res_config_settings.requests.post"
        # The URL of the endpoint in Stripe (Stripe may reach Odoo through another address than web.base.url).
        problem, url = settings._stripe_checkout_endpoint_problem(self.provider)
        self.assertIsNone(problem)
        self.assertEqual(url, "https://odoo.example.com/payment/stripe/webhook")
        with patch(target, return_value=Mock(status_code=200)) as post:
            self.assertIsNone(settings._stripe_checkout_webhook_problem(self.provider, url))
        # Signed with the provider's secret, as Stripe signs.
        sent = post.call_args
        self.assertEqual(sent.args[0], url)
        stripe.verify_signature(sent.kwargs["data"], sent.kwargs["headers"]["Stripe-Signature"], WEBHOOK_SECRET)
        with patch(target, return_value=Mock(status_code=404)):
            self.assertIn("404", settings._stripe_checkout_webhook_problem(self.provider, url))
        with patch(target, return_value=Mock(status_code=400)):
            self.assertIn("Signing Secret", settings._stripe_checkout_webhook_problem(self.provider, url))
        # No endpoint with the standard path: say what to change in Stripe, nothing is posted.
        self.stripe.webhook_endpoints[0]["url"] = "https://odoo.example.com/stripe/webhook"
        problem, url = settings._stripe_checkout_endpoint_problem(self.provider)
        self.assertIn("/payment/stripe/webhook", problem)
        self.assertIsNone(url)

    def test_test_connection(self):
        settings = self.env["res.config.settings"].create({})
        target = "odoo.addons.account_stripe_checkout_invoice.models.res_config_settings.requests.post"
        with patch(target, return_value=Mock(status_code=200)):
            params = settings.action_stripe_checkout_test_connection()["params"]
        self.assertEqual(params["type"], "success", params["message"])
        self.assertIn("checkout/sessions", self.stripe.calls)
        # The endpoint made by Generate your webhook sends only the events of online payments.
        self.stripe.webhook_endpoints[0]["enabled_events"] = ["payment_intent.succeeded"]
        with patch(target, return_value=Mock(status_code=200)):
            params = settings.action_stripe_checkout_test_connection()["params"]
        self.assertEqual(params["type"], "warning")
        self.assertIn("checkout.session.completed", params["message"])
        # Disabled provider: nothing to test, the message says what to do.
        self.provider.state = "disabled"
        with self.assertRaisesRegex(UserError, "Payment Providers"):
            settings.action_stripe_checkout_test_connection()

    def test_open_provider(self):
        settings = self.env["res.config.settings"].create({})
        action = settings.action_stripe_checkout_open_provider()
        self.assertEqual((action["res_model"], action["res_id"]), ("payment.provider", self.provider.id))

    def test_api_version(self):
        """The requests for invoicing ask for the API version the module reads; the other
        requests of the provider keep the version of payment_stripe."""
        provider = self.provider.sudo()
        headers = provider.with_context(stripe_checkout_api_version=True)._build_request_headers("GET")
        self.assertEqual(headers["Stripe-Version"], API_VERSION)
        self.assertEqual(headers["AUTHORIZATION"], "Bearer sk_test_123")
        self.assertEqual(provider._build_request_headers("GET")["Stripe-Version"], stripe_const.API_VERSION)

    def test_stripe_id_checks(self):
        with self.assertRaises(ValidationError):
            self.addon.stripe_id = "pk_wrong"
        with self.assertRaises(ValidationError):
            self.addon.stripe_id = "price_licence"
