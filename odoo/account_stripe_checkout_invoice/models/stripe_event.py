import json
import logging
from datetime import datetime, timezone

import psycopg2

from odoo import Command, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import email_normalize, float_round, mute_logger
from odoo.tools.misc import formatLang

from odoo.addons.payment_stripe import utils as stripe_utils

from ..tools import stripe
from .payment_provider import StripeConnectionError

_logger = logging.getLogger(__name__)

HANDLED_EVENTS = ("checkout.session.completed", "checkout.session.async_payment_succeeded")
# Signed test event of Test connection: checked by the webhook, never stored.
URL_CHECK_EVENT = "odoo.url_check"
# Stripe tax ID types whose value has no country prefix, but is a VAT number with one.
TAX_ID_PREFIXES = {"hr_oib": "HR"}
# Payment method actually used in Stripe -> payment method of Croatian Fiscalization 1.0 (module
# l10n_hr_cis, when installed; others: Other).
CIS_PAYMENT_METHODS = {
    "card": "K",  # also Apple Pay and Google Pay
    "link": "K",  # saved cards
    "sepa_debit": "T",
    "customer_balance": "T",  # bank transfer
}


def _from_timestamp(value):
    return datetime.fromtimestamp(int(value), timezone.utc).replace(tzinfo=None) if value else False


class StripeEvent(models.Model):
    _name = "stripe.event"
    _description = "Stripe event"
    _order = "id desc"

    name = fields.Char(string="Event ID", required=True, readonly=True, index=True)
    event_type = fields.Char(string="Event type", readonly=True)
    event_time = fields.Datetime(string="Event time", readonly=True)
    livemode = fields.Boolean(string="Live mode", readonly=True,
                              help="Off: the event comes from the Stripe test mode.")
    company_id = fields.Many2one("res.company", required=True, readonly=True, index=True)
    session_id = fields.Char(string="Checkout Session", readonly=True, index=True)
    payment_intent_id = fields.Char(string="PaymentIntent", readonly=True)
    client_reference = fields.Char(
        string="Client reference", readonly=True,
        help="client_reference_id of the Checkout Session: the customer's ID in the application "
        "that started the payment.")
    customer_email = fields.Char(string="Customer e-mail", readonly=True)
    currency_id = fields.Many2one("res.currency", readonly=True)
    amount_total = fields.Monetary(string="Amount", readonly=True)
    state = fields.Selection(
        selection=[
            ("received", "Received"),
            ("done", "Processed"),
            ("error", "Error"),
            ("review", "Needs review"),
            ("skipped", "Skipped"),
        ],
        default="received", required=True, readonly=True, index=True,
    )
    reviewed = fields.Boolean(
        string="Reviewed", readonly=True,
        help="Processed after a review although the customer is from another country or the "
        "payment was refunded.")
    invoice_id = fields.Many2one("account.move", string="Invoice", readonly=True, index="btree_not_null")
    partner_id = fields.Many2one(related="invoice_id.partner_id", string="Customer")
    message = fields.Text(readonly=True)
    payload = fields.Text(string="Raw data", readonly=True)

    _name_unique = models.Constraint("UNIQUE(name)", "This Stripe event has already been received.")

    # ------------------------------------------------------------------
    # Receiving (webhook)
    # ------------------------------------------------------------------
    @api.model
    def _stripe_provider_for_signature(self, payload, header):
        """The active Stripe payment provider whose webhook signing secret proves the
        signature (one webhook URL for all companies), or an empty recordset."""
        providers = self.env["payment.provider"]._stripe_checkout_active_providers()
        reasons = []
        for provider in providers:
            try:
                stripe.verify_signature(payload, header, stripe_utils.get_webhook_secret(provider))
            except stripe.SignatureError as exc:
                reasons.append(f"{provider.company_id.name}: {exc}")
                continue
            return provider
        _logger.warning("Stripe Checkout event rejected: %s",
                        "; ".join(reasons) or "no Stripe payment provider is enabled with a webhook signing secret")
        return providers.browse()

    @api.model
    def _stripe_currency(self, code):
        """The currency of a Stripe amount (also an inactive one), or an empty recordset."""
        if not code:
            return self.env["res.currency"]
        return self.env["res.currency"].with_context(active_test=False).search([("name", "=", code.upper())], limit=1)

    @api.model
    def _stripe_receive(self, company, payload):
        """Store a verified event of a handled type. True when it is new."""
        try:
            data = json.loads(payload)
        except ValueError:
            _logger.warning("Stripe webhook: the body is not JSON")
            return False
        if data.get("object") != "event" or data.get("type") not in HANDLED_EVENTS:
            return False
        if self.search_count([("name", "=", data.get("id"))]):
            return False
        session = (data.get("data") or {}).get("object") or {}
        code = session.get("currency") or ""
        currency = self._stripe_currency(code)
        payment_intent = session.get("payment_intent")
        vals = {
            "name": data["id"],
            "event_type": data["type"],
            "event_time": _from_timestamp(data.get("created")),
            "livemode": bool(data.get("livemode")),
            "company_id": company.id,
            "session_id": session.get("id"),
            "payment_intent_id": payment_intent if isinstance(payment_intent, str) else False,
            "client_reference": session.get("client_reference_id") or False,
            "customer_email": (session.get("customer_details") or {}).get("email") or session.get("customer_email"),
            "currency_id": currency.id,
            "amount_total": stripe.to_amount(session.get("amount_total"), code),
            "payload": payload.decode() if isinstance(payload, bytes) else payload,
        }
        try:
            with self.env.cr.savepoint():
                self.create(vals)
        except psycopg2.IntegrityError:
            return False  # the same event delivered twice at the same time
        cron = self.env.ref("account_stripe_checkout_invoice.ir_cron_stripe_event_process", raise_if_not_found=False)
        if cron:
            cron._trigger()
        return True

    # ------------------------------------------------------------------
    # Processing
    # ------------------------------------------------------------------
    @api.model
    def _cron_stripe_process(self):
        events = self.sudo().search([("state", "=", "received")], order="id")
        cron = self.env["ir.cron"]
        cron._commit_progress(remaining=len(events))
        for event in events:
            event._stripe_process()
            if not cron._commit_progress(1):
                break

    def action_process(self):
        self.check_access("write")
        self.filtered(lambda e: e.state == "review").write({"reviewed": True})
        self._stripe_process()
        return True

    def action_skip(self):
        for event in self.filtered(lambda e: e.state in ("error", "review", "received")):
            event.write({
                "state": "skipped",
                "message": self.env._("Skipped by %(user)s. %(message)s",
                                      user=self.env.user.name, message=event.message or ""),
            })
        return True

    def _stripe_process(self):
        can_commit = self.env["account.move.send"]._can_commit()
        for event in self:
            if event._stripe_lock():
                event._stripe_process_one(can_commit)
                if can_commit:
                    self.env.cr.commit()

    def _stripe_lock(self):
        """Lock the event until the next commit; True when it is still to be processed. All the
        events of its Checkout Session are locked: two of them are never invoiced at the same time."""
        self.ensure_one()
        events = self.sudo()
        if self.session_id:
            events |= events.search([("company_id", "=", self.company_id.id), ("session_id", "=", self.session_id)])
        try:
            with self.env.cr.savepoint(), mute_logger("odoo.sql_db"):  # concurrent update: skipped
                locked = events.try_lock_for_update()
        except psycopg2.errors.SerializationFailure:
            return False  # changed by another worker since this transaction started
        if locked != events:
            return False  # processed by another worker now
        events.invalidate_recordset()
        return self.state in ("received", "error") or (self.state == "review" and self.reviewed)

    def _stripe_process_one(self, can_commit):
        """Invoice (step A) and send it (step B), with a commit in between: the
        fiscalization modules finish their work when the confirmation is committed, so
        the customer gets the final invoice."""
        self.ensure_one()
        company = self.company_id
        problems = company._stripe_checkout_setting_problems()
        if problems:
            self._stripe_set_state("error", "\n".join(problems + [self.env._(
                "Complete the Stripe payment provider (Accounting > Configuration > Payment Providers > "
                "Stripe) or the settings (Settings, section Stripe Checkout invoices) and process the "
                "event again.")]))
            return
        user = company.sudo().stripe_checkout_user_id
        event = self.with_user(user).with_company(company).with_context(tz=user.tz, lang=user.lang).sudo()
        if not event.invoice_id:
            if not event._stripe_run(event._stripe_create_invoice):
                return
            if can_commit:
                self.env.cr.commit()  # ends the lock too
                if not event._stripe_lock():
                    return
        # Sending may commit itself (an eInvoice delivered must be kept): no savepoint then.
        event._stripe_run(event._stripe_send_invoice, savepoint=not can_commit)

    def _stripe_run(self, step, savepoint=True):
        """Run one step in a savepoint (or roll back the transaction when the step
        may commit); a failure is written on the event."""
        _ = self.env._
        try:
            if not savepoint:
                return step()
            with self.env.cr.savepoint():
                return step()
        except Exception as exc:  # noqa: BLE001 - one event must not stop the others
            if not savepoint:
                self.env.cr.rollback()
            if isinstance(exc, StripeConnectionError):
                self._stripe_set_state("received", _(
                    "Not processed yet: %s It is tried again automatically.", exc.args[0]))
            elif isinstance(exc, psycopg2.OperationalError):
                # The same data changed by another transaction, deadlock, lock timeout.
                _logger.info("Stripe event %s is processed later: %s", self.name, exc)
                self._stripe_set_state("received", _(
                    "Not processed yet: %s It is tried again automatically.",
                    _("the same data was being changed at that moment.")))
            elif isinstance(exc, (UserError, ValidationError)):
                self._stripe_set_state("error", exc.args[0])
            elif self.invoice_id:
                _logger.exception("Stripe event %s: the invoice could not be sent", self.name)
                self._stripe_set_state("error", _(
                    "The invoice %(invoice)s was created and paid, but not sent: unexpected error "
                    "(%(error)s). Click Process again; if the error stays, send the invoice yourself "
                    "and click Skip (the details are in the server log).",
                    invoice=self.invoice_id.name, error=exc))
            else:
                _logger.exception("Stripe event %s could not be processed", self.name)
                self._stripe_set_state("error", _(
                    "Unexpected error (%s). Click Process again; if the error stays, invoice the payment "
                    "yourself and click Skip (the details are in the server log).", exc))
        return False

    def _stripe_set_state(self, state, message=False):
        self.write({"state": state, "message": message or False})
        return False

    # ------------------------------------------------------------------
    # Step A: invoice, confirmation, payment
    # ------------------------------------------------------------------
    def _stripe_create_invoice(self):
        """Create, confirm and pay the invoice. True when the invoice exists."""
        self.ensure_one()
        _ = self.env._
        company = self.company_id
        provider = company._stripe_checkout_provider()
        provider_live = provider._stripe_checkout_mode() == "live"
        if self.livemode != provider_live:
            raise UserError(_(
                "This event comes from the Stripe %(event_mode)s, but the Stripe payment provider is in "
                "%(provider_mode)s. Use the keys and the webhook signing secret of the same mode on the "
                "provider (Accounting > Configuration > Payment Providers > Stripe; Enabled = live mode), "
                "then process the event again or skip it.",
                event_mode=_("live mode") if self.livemode else _("test mode"),
                provider_mode=_("live mode") if provider_live else _("test mode"),
            ))
        session = provider._stripe_checkout_request(
            f"checkout/sessions/{self.session_id}", {"expand[]": ["payment_intent.latest_charge"]})
        if session.get("mode") != "payment":
            return self._stripe_set_state("skipped", _(
                "Only one-time payments are invoiced (Checkout mode: %s).", session.get("mode")))
        status = session.get("payment_status")
        if status == "no_payment_required":
            return self._stripe_set_state("skipped", _("Nothing was paid (e.g. a 100 % discount): no invoice."))
        if status != "paid":
            return self._stripe_set_state("skipped", _(
                "Not paid yet (payment status: %s). A delayed payment (e.g. SEPA Direct Debit) is "
                "invoiced when Stripe reports that it succeeded.", status))
        invoiced = self.search([
            ("id", "!=", self.id),
            ("company_id", "=", company.id),
            ("session_id", "=", self.session_id),
            ("invoice_id", "!=", False),
        ], limit=1)
        if invoiced:
            self.invoice_id = invoiced.invoice_id
            return self._stripe_set_state("skipped", _("Already invoiced (event %s).", invoiced.name))

        country = self._stripe_country(session)
        code = (session.get("currency") or "").upper()
        if not self.reviewed:
            reasons = []
            if country != company.country_id:
                reasons.append(_(
                    "The customer is from %(country)s. Check the VAT rules for this sale (e.g. EU OSS), "
                    "then click Process to invoice it with the taxes of the products, or invoice it "
                    "yourself and click Skip.", country=country.name or "?"))
            refunded = stripe.to_amount(self._stripe_charge(session).get("amount_refunded"), code)
            if refunded:
                reasons.append(_(
                    "%(refunded)s of this payment was already refunded in Stripe. Click Skip if there is "
                    "nothing to invoice, or Process to invoice the whole payment (then issue a credit "
                    "note for the refund).",
                    refunded=formatLang(self.env, refunded, currency_obj=self._stripe_currency(code))))
            if reasons:
                return self._stripe_set_state("review", "\n".join(reasons))

        currency = self._stripe_currency(code)
        if not currency.active:
            raise UserError(_("Activate the currency %s (Accounting > Configuration > Currencies).", code))
        lines = provider._stripe_checkout_list_all(f"checkout/sessions/{self.session_id}/line_items")
        if not lines:
            raise UserError(_(
                "The Checkout Session has no line items, so there is nothing to invoice. Invoice the "
                "payment yourself and click Skip."))
        products = self._stripe_products(lines)
        partner = self._stripe_partner(session, country)

        invoice = self.env["account.move"].create(
            self._stripe_prepare_invoice_vals(session, lines, products, partner, currency))
        self._stripe_check_invoice(invoice, session, lines, currency)
        invoice.action_post()
        self._stripe_register_payment(invoice, session)
        invoice.message_post(body=_(
            "Created from the Stripe Checkout payment %(session)s (%(payment)s).",
            session=session["id"], payment=self._stripe_payment_intent(session) or "-"))
        self.write({
            "invoice_id": invoice.id,
            "payment_intent_id": self._stripe_payment_intent(session) or self.payment_intent_id,
            "message": False,
        })
        return True

    @api.model
    def _stripe_payment_intent(self, session):
        payment_intent = session.get("payment_intent")
        return payment_intent.get("id") if isinstance(payment_intent, dict) else payment_intent

    @api.model
    def _stripe_charge(self, session):
        payment_intent = session.get("payment_intent")
        charge = payment_intent.get("latest_charge") if isinstance(payment_intent, dict) else None
        return charge if isinstance(charge, dict) else {}

    @api.model
    def _stripe_payment_method_type(self, session):
        """Payment method actually used (card, sepa_debit, paypal, ...), from the charge."""
        return (self._stripe_charge(session).get("payment_method_details") or {}).get("type") or ""

    def _stripe_paid_date(self, session):
        """Payment date in the time zone of the user the invoices are issued by."""
        paid_at = _from_timestamp(self._stripe_charge(session).get("created") or session.get("created"))
        return fields.Date.context_today(self, timestamp=paid_at or None)

    def _stripe_country(self, session):
        address = (session.get("customer_details") or {}).get("address") or {}
        code = address.get("country")
        country = self.env["res.country"].search([("code", "=", code.upper())], limit=1) if code else None
        return country or self.company_id.country_id

    def _stripe_products(self, lines):
        """Product of each line item: by Stripe Price ID, then by Stripe Product ID."""
        _ = self.env._
        Template = self.env["product.template"]
        company_domain = [("company_id", "in", [self.company_id.id, False])]
        products, missing, variants = [], [], []
        for item in lines:
            price = item.get("price") or {}
            stripe_product = price.get("product")
            if isinstance(stripe_product, dict):
                stripe_product = stripe_product.get("id")
            template = Template
            for stripe_id in filter(None, (price.get("id"), stripe_product)):
                template = Template.search([("stripe_id", "=", stripe_id)] + company_domain, limit=1)
                if template:
                    break
            if not template:
                missing.append(f"{item.get('description') or '?'} ({price.get('id')}, {stripe_product})")
            elif template.product_variant_count != 1:
                variants.append(template.display_name)
            else:
                products.append(template.product_variant_id)
        problems = []
        if missing:
            problems.append(_(
                "No product has these Stripe IDs: %s. Enter the Price ID or the Product ID in the "
                "field Stripe ID on the product (tab General Information) and process the event again.",
                "; ".join(missing)))
        if variants:
            problems.append(_(
                "Products with variants cannot be invoiced from Stripe: %s. Enter the Stripe ID on a "
                "product without variants and click Process again, or invoice the payment yourself "
                "and click Skip.", ", ".join(variants)))
        if problems:
            raise UserError("\n".join(problems))
        return products

    @api.model
    def _stripe_vat(self, details):
        for tax_id in details.get("tax_ids") or []:
            value = (tax_id.get("value") or "").replace(" ", "").upper()
            if value:
                prefix = TAX_ID_PREFIXES.get(tax_id.get("type"), "")
                return value if value.startswith(prefix) else prefix + value
        return ""

    def _stripe_partner(self, session, country):
        """Existing customer or a new one: a company when Stripe collected a tax ID,
        otherwise an individual (never the contact person of a company). A company found by its
        e-mail must have no tax ID yet: with another one it is another company. An existing
        customer gets only a missing tax ID or e-mail."""
        details = session.get("customer_details") or {}
        email = email_normalize(details.get("email") or session.get("customer_email") or "")
        vat = self._stripe_vat(details)
        Partner = self.env["res.partner"]
        domain = [("company_id", "in", [self.company_id.id, False])]
        partner = Partner
        if vat:
            partner = Partner.search(domain + [("is_company", "=", True), ("vat", "=ilike", vat)], limit=1)
            if not partner and email:
                partner = Partner.search(domain + [
                    ("is_company", "=", True), ("vat", "in", [False, "", "/"]), ("email_normalized", "=", email),
                ], limit=1)
        elif email:
            partner = Partner.search(domain + [
                ("is_company", "=", False), ("parent_id", "=", False), ("email_normalized", "=", email),
            ], limit=1)
        if partner:
            missing = {}
            if vat and partner.vat in (False, "", "/"):
                missing["vat"] = vat
            if email and not partner.email:
                missing["email"] = email
            if missing:
                partner.write(missing)
            return partner
        address = details.get("address") or {}
        name = (details.get("business_name") if vat else None) or details.get("name") or email
        vals = {
            "name": name or self.env._("Stripe customer"),
            "is_company": bool(vat),
            "vat": vat or False,
            "email": email or False,
            "phone": details.get("phone") or False,
            "street": address.get("line1") or False,
            "street2": address.get("line2") or False,
            "city": address.get("city") or False,
            "zip": address.get("postal_code") or False,
            "country_id": country.id,
        }
        lang = self._stripe_lang(session.get("locale"))
        if lang:
            vals["lang"] = lang
        return Partner.create(vals)

    @api.model
    def _stripe_lang(self, locale):
        """Installed language for the Checkout locale (hr, en, pt-BR, ...), if any."""
        if not locale or locale == "auto":
            return False
        locale = locale.replace("-", "_").lower()
        langs = self.env["res.lang"].search([])  # installed (active) languages
        # The ISO code first: "en" is en_US (not en_GB), "hr" is hr_HR, "pt_br" is pt_BR.
        for matches in (
            lambda lang: (lang.iso_code or "").lower() == locale,
            lambda lang: lang.code.lower() == locale,
            lambda lang: lang.code.split("_")[0].lower() == locale.split("_")[0],
        ):
            lang = langs.filtered(matches)[:1]
            if lang:
                return lang.code
        return False

    def _stripe_prepare_invoice_vals(self, session, lines, products, partner, currency):
        """Values of the invoice. A fiscalization module adds its own values here (inherit);
        they are set before the confirmation, as fiscalization happens there."""
        company = self.company_id
        code = session.get("currency")
        discount_digits = self.env["decimal.precision"].precision_get("Discount")
        invoice_lines = []
        for item, product in zip(lines, products):
            quantity = item.get("quantity") or 1
            subtotal = stripe.to_amount(item.get("amount_subtotal"), code)
            discount = stripe.to_amount(item.get("amount_discount"), code)
            invoice_lines.append(Command.create({
                "product_id": product.id,
                "quantity": quantity,
                "price_unit": subtotal / quantity,
                "discount": float_round(discount / subtotal * 100, precision_digits=discount_digits)
                if subtotal and discount else 0.0,
            }))
        vals = {
            "move_type": "out_invoice",
            "company_id": company.id,
            "partner_id": partner.id,
            "currency_id": currency.id,
            "invoice_user_id": self.env.user.id,
            "delivery_date": self._stripe_paid_date(session),
            "invoice_payment_term_id": False,  # already paid: the customer's payment term does not apply
            "invoice_line_ids": invoice_lines,
        }
        # Croatian Fiscalization 1.0 (l10n_hr_cis) is optional: without it the invoice is an ordinary one.
        if "l10n_hr_cis_payment_method" in self.env["account.move"]._fields:
            vals["l10n_hr_cis_payment_method"] = CIS_PAYMENT_METHODS.get(self._stripe_payment_method_type(session), "O")
        # Empty: the default sales journal of the company, as for any invoice.
        if company.stripe_checkout_sale_journal_id:
            vals["journal_id"] = company.stripe_checkout_sale_journal_id.id
        return vals

    def _stripe_check_invoice(self, invoice, session, lines, currency):
        """The invoice must have exactly the amounts paid in Stripe."""
        _ = self.env._
        code = session.get("currency")
        product_lines = invoice.invoice_line_ids.filtered(lambda l: l.display_type == "product")
        excluded = product_lines.tax_ids.flatten_taxes_hierarchy().filtered(lambda t: t.amount and not t.price_include)
        if excluded:
            raise UserError(_(
                "Stripe prices include taxes, but these taxes are not included in the price: %(taxes)s "
                "(products %(products)s). Set Included in Price to Tax Included on the tax "
                "(Accounting > Configuration > Taxes), or put a tax included in the price on the product.",
                taxes=", ".join(excluded.mapped("name")),
                products=", ".join(product_lines.filtered(lambda l: l.tax_ids & excluded).product_id.mapped("display_name")),
            ))
        # A discount in percent may miss the paid amount by a cent: then the line gets the
        # discounted price (the discount is included in the unit price).
        def discount_in_price(line, item):
            line.write({
                "price_unit": stripe.to_amount(item.get("amount_total"), code) / line.quantity,
                "discount": 0.0,
            })

        discounted = [(line, item) for line, item in zip(product_lines, lines) if line.discount]
        for line, item in discounted:
            if currency.compare_amounts(line.price_total, stripe.to_amount(item.get("amount_total"), code)):
                discount_in_price(line, item)
        paid_total = stripe.to_amount(session.get("amount_total"), code)
        if currency.compare_amounts(invoice.amount_total, paid_total):
            # Taxes rounded on the whole invoice: right lines may still miss the total by a cent.
            for line, item in discounted:
                discount_in_price(line, item)
        if currency.compare_amounts(invoice.amount_total, paid_total):
            raise UserError(_(
                "The invoice total %(invoice)s is not the amount paid in Stripe %(paid)s. Shipping "
                "costs and taxes calculated by Stripe are not supported. Check the prices and taxes, "
                "or invoice the payment yourself and skip the event.",
                invoice=formatLang(self.env, invoice.amount_total, currency_obj=currency),
                paid=formatLang(self.env, paid_total, currency_obj=currency),
            ))

    def _stripe_register_payment(self, invoice, session):
        """Payment in the journal of the Stripe payment provider, with its payment method
        (as the payments made online through the provider)."""
        provider = self.company_id._stripe_checkout_provider()
        journal = provider.journal_id
        if not journal:
            raise UserError(self.env._(
                "Set the Payment Journal on the Stripe payment provider (Accounting > Configuration > "
                "Payment Providers > Stripe) and process the event again."))
        method_lines = journal.inbound_payment_method_line_ids
        method_line = method_lines.filtered(lambda line: line.payment_provider_id == provider)[:1] or method_lines[:1]
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=invoice.ids,
        ).create({
            "journal_id": journal.id,
            "payment_method_line_id": method_line.id,
            "currency_id": invoice.currency_id.id,  # not the currency of the journal
            "payment_date": self._stripe_paid_date(session),
            "amount": invoice.amount_residual,
            "communication": self._stripe_payment_intent(session) or session["id"],
        })._create_payments()

    # ------------------------------------------------------------------
    # Step B: sending
    # ------------------------------------------------------------------
    def _stripe_send_invoice(self):
        """Send with the standard Send (the customer's sending method: e-mail, eInvoice)."""
        self.ensure_one()
        invoice = self.invoice_id
        sender = self.env["account.move.send"]
        settings = sender._get_default_sending_settings(invoice)
        # As in the Send wizard: the recipients as records.
        alert_data = dict(settings, mail_partner_ids=self.env["res.partner"].browse(settings.get("mail_partner_ids") or []))
        sender._raise_danger_alerts(sender._get_alerts(invoice, {invoice: alert_data}))
        if "email" in settings["sending_methods"] and not invoice.partner_id.email and not settings.get("mail_partner_ids"):
            # The standard Send would mark the invoice as sent without sending it to anyone.
            raise UserError(self.env._(
                "The invoice %(invoice)s was created and paid, but not sent: customer %(customer)s has no "
                "e-mail address. Enter it and process the event again to send the invoice.",
                invoice=invoice.name, customer=invoice.partner_id.display_name))
        try:
            sender._generate_and_send_invoices(invoice, allow_raising=True)
        except UserError as exc:
            raise UserError(self.env._(
                "The invoice %(invoice)s was created and paid, but not sent: %(error)s Correct the "
                "cause and process the event again to send it.",
                invoice=invoice.name, error=exc.args[0])) from exc
        # Sent from a cron the e-mail may wait for the hourly mail queue: process the queue now.
        mail_queue = self.env.ref("mail.ir_cron_mail_scheduler_action", raise_if_not_found=False)
        if mail_queue:
            mail_queue.sudo()._trigger()
        self._stripe_set_state("done")
        return True
