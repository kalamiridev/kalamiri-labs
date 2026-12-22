import base64
import logging
import re
from datetime import timedelta

import pytz

from odoo import api, fields, models
from odoo.exceptions import UserError

from .account_edi_xml_ubl_hr import oib_from_vat
from .eposlovanje_api import EPoslovanjeAPI, EPoslovanjeConnectionError

_logger = logging.getLogger(__name__)

# Official eReporting codes -> ePoslovanje API integers
PAYMENT_TYPES = {"T": 1, "O": 2, "Z": 3}


class AccountMove(models.Model):
    _inherit = "account.move"

    eposlovanje_external_id = fields.Integer(
        string="ePoslovanje ID", copy=False, readonly=True, index=True
    )
    eposlovanje_state = fields.Selection(
        selection=[
            ("sent", "Sent as eInvoice"),
            ("reported", "Fiscalized without eInvoice (IR)"),
            ("received", "Received eInvoice"),
            ("rejected", "Rejected"),
        ],
        string="ePoslovanje State",
        copy=False,
        readonly=True,
    )
    eposlovanje_status = fields.Char(
        string="ePoslovanje Document Status", compute="_compute_eposlovanje_status"
    )
    eposlovanje_archived = fields.Boolean(
        string="Signed eInvoice Archived",
        copy=False,
        readonly=True,
        help="The signed XML and the PDF visualization from ePoslovanje are attached to this document.",
    )
    eposlovanje_payment_unconfirmed_on = fields.Datetime(
        string="Payment Report Without Answer",
        copy=False,
        readonly=True,
        help="A payment report got no answer from ePoslovanje (connection lost). Before the next "
             "report Odoo checks in ePoslovanje whether it was received, so it is never reported twice.",
    )
    eposlovanje_payment_unconfirmed_amount = fields.Monetary(
        string="Amount Without Answer", copy=False, readonly=True,
    )
    eposlovanje_document_ids = fields.One2many(
        "eposlovanje.document", "account_move_id", string="ePoslovanje Documents", readonly=True
    )
    eposlovanje_bookkeeping = fields.Selection(related="company_id.eposlovanje_bookkeeping")

    @api.depends("eposlovanje_document_ids.status", "eposlovanje_document_ids.status_text")
    def _compute_eposlovanje_status(self):
        """Status of the linked ePoslovanje document (one source: the document)."""
        for move in self:
            document = move.eposlovanje_document_ids[:1]
            move.eposlovanje_status = document.status_text or (
                f"Status {document.status}" if document.status else False
            )

    @api.depends("l10n_hr_edi_addendum_id.payment_reported_amount", "amount_residual", "amount_total",
                 "eposlovanje_state", "line_ids.matched_credit_ids")
    def _compute_l10n_hr_payment_unreported(self):
        """For invoices sent through ePoslovanje only real payments count: reconciliation with
        a credit note is not reported (see _eposlovanje_payment_partials)."""
        moves = self.filtered(lambda m: m.move_type == "out_invoice" and m.eposlovanje_state in ("sent", "reported"))
        for move in moves:
            move.l10n_hr_payment_unreported = not move.currency_id.is_zero(
                move._eposlovanje_paid_amount() - move.l10n_hr_payment_reported_amount)
        super(AccountMove, self - moves)._compute_l10n_hr_payment_unreported()

    @api.depends("eposlovanje_state")
    def _compute_show_reset_to_draft_button(self):
        super()._compute_show_reset_to_draft_button()
        for move in self:
            if move.eposlovanje_state in ("sent", "reported"):
                move.show_reset_to_draft_button = False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _eposlovanje_notify(self, message, notif_type="success"):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "ePoslovanje",
                "message": message,
                "type": notif_type,
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    @api.model
    def _eposlovanje_oib(self, partner):
        return oib_from_vat(partner.commercial_partner_id.vat)

    def _eposlovanje_fiscal_number(self):
        """Fiscal number (e.g. 2/PP1/1). l10n_hr_edi sets it when sending and derives it
        from the name, so it is the same on every attempt even if the first one was rolled back."""
        self.ensure_one()
        return self.l10n_hr_fiscalization_number or self._get_l10n_hr_fiscalization_number(self.name)

    def _eposlovanje_partner_oib(self):
        self.ensure_one()
        oib = self._eposlovanje_oib(self.partner_id)
        if not oib:
            partner = self.partner_id.commercial_partner_id
            raise UserError(self.env._(
                "Customer %(partner)s has no valid Croatian OIB (Tax ID: %(vat)s). On the customer, "
                "enter the OIB in Tax ID as HR followed by 11 digits (e.g. HR12345678903) and set the "
                "contact type to Company, then send the invoice again.",
                partner=partner.display_name, vat=partner.vat or "-",
            ))
        return oib

    def _eposlovanje_is_applicable(self):
        """Can this invoice be sent (or fiscalized) through ePoslovanje now?

        Only B2B (Fiscalization 2.0): the customer must be a company (contact
        type *Company*, sole traders included) with a Croatian OIB. Invoices
        to private persons belong to Fiscalization 1.0 (B2C) even if the
        person's OIB is on the contact.
        """
        self.ensure_one()
        company = self.company_id
        return bool(
            company.eposlovanje_enabled
            and company.country_code == "HR"
            and self.move_type in ("out_invoice", "out_refund")
            and self.commercial_partner_id.is_company
            and self.state == "posted"
            and not self.eposlovanje_state
            and self._eposlovanje_oib(self.partner_id)
        )

    def _eposlovanje_check_internal(self):
        external = self.filtered(lambda m: m.company_id._eposlovanje_is_external())
        if external:
            raise UserError(self.env._(
                "This is handled by the external bookkeeping service "
                "(Settings > Accounting > ePoslovanje > Bookkeeping). "
                "It is disabled in Odoo so nothing is reported twice."
            ))

    def _eposlovanje_attach(self, name, raw, mimetype):
        self.ensure_one()
        self.env["ir.attachment"].search([
            ("res_model", "=", self._name), ("res_id", "=", self.id), ("name", "=", name),
        ]).unlink()
        return self.env["ir.attachment"].create({
            "name": name,
            "res_model": self._name,
            "res_id": self.id,
            "raw": raw,
            "mimetype": mimetype,
        })

    def _eposlovanje_file_base(self):
        number = self.l10n_hr_fiscalization_number or self.ref or self.name or str(self.id)
        return "eRacun_" + re.sub(r"[^\w\-]+", "-", number)

    # ------------------------------------------------------------------
    # Sending (called from the standard "Send" wizard, see account_move_send.py)
    # ------------------------------------------------------------------
    def _eposlovanje_submit(self, xml, deliver_by_email=False):
        """Send the CIUS HR XML through ePoslovanje.

        Customer registered for eInvoices (AMS): the XML is sent as an eInvoice.
        Otherwise the invoice is fiscalized without an eInvoice (eReporting IR)
        and must be delivered to the customer another way (e-mail).
        """
        self.ensure_one()
        _ = self.env._
        if isinstance(xml, bytes):
            xml = xml.decode("utf-8")
        oib = self._eposlovanje_partner_oib()
        api_client = EPoslovanjeAPI(self.company_id)
        try:
            published = self.commercial_partner_id._eposlovanje_ams_published(
                self.company_id, refresh=True, raise_errors=True
            )
            # An earlier attempt may have reached ePoslovanje although its answer was lost.
            if self._eposlovanje_link_existing(api_client, oib, check_ir=not published):
                return self.eposlovanje_state
            if published:
                return self._eposlovanje_send_einvoice(api_client, xml)
            return self._eposlovanje_report_ir(api_client, xml, oib, deliver_by_email)
        except EPoslovanjeConnectionError as exc:
            raise UserError(_(
                "%s\nePoslovanje may have received the invoice anyway. Send it again later: Odoo "
                "first checks ePoslovanje and links the invoice found there instead of sending it twice.",
                exc.args[0],
            )) from exc

    def _eposlovanje_is_same_invoice(self, issued_on, amount=None, currency=None):
        """Is the eInvoice (or IR report) with the fiscal number of this invoice really this invoice?
        Invoices issued before in ePoslovanje itself or in another program may have used the number.
        This one cannot have been issued before it was made, and its amount must be the same.
        issued_on: UTC, as returned by _parse_datetime."""
        self.ensure_one()
        if currency and currency != self.currency_id.name:
            return False
        if amount is not None and self.currency_id.compare_amounts(abs(amount), abs(self.amount_total)):
            return False
        if not issued_on:
            return True
        zagreb = pytz.timezone("Europe/Zagreb")
        issued, created = (
            pytz.utc.localize(fields.Datetime.to_datetime(value)).astimezone(zagreb).date()
            for value in (issued_on, self.create_date)
        )
        # An invoice entered in Odoo later has the date on which it was issued.
        return issued >= min(created, self.invoice_date or created)

    def _eposlovanje_link_existing(self, api_client, customer_oib, check_ir=False):
        """Link the invoice to the eInvoice (or IR report) with the same fiscal number that is
        already in ePoslovanje, so it is never sent twice. True if one was found. If the number
        belongs to another invoice, nothing is sent and the user has to correct the number."""
        self.ensure_one()
        _ = self.env._
        Document = self.env["eposlovanje.document"]
        number = self._eposlovanje_fiscal_number()
        supplier_oib = self._eposlovanje_oib(self.company_id.partner_id)
        if not number or not supplier_oib:
            return False
        # The issue year is the year of sending; a retry may fall into the next year.
        years = sorted({self.invoice_date.year, fields.Date.context_today(self).year})
        for year in years:
            payload = api_client.lookup_document(number, supplier_oib, customer_oib, year)
            if payload:
                if not self._eposlovanje_is_same_invoice(
                    Document._parse_datetime(payload.get("issuedOn")), payload.get("amount"), payload.get("currency"),
                ):
                    raise UserError(_(
                        "Number %(number)s is already used in ePoslovanje by another eInvoice to this customer: "
                        "ID %(id)s, issued %(issued)s, %(amount)s %(currency)s. This invoice was not sent. "
                        "Continue the numbering after the last invoice issued outside Odoo: reset the invoice "
                        "to draft, enter the next free number in the full format of the journal "
                        "(e.g. %(example)s), confirm it and send it again.",
                        number=number, id=payload["id"],
                        issued=Document._format_api_time(payload.get("issuedOn")),
                        amount=payload.get("amount"), currency=payload.get("currency") or "",
                        example=self.name,
                    ))
                self._eposlovanje_link_document(payload, _(
                    "eInvoice %(number)s was already in ePoslovanje (ID %(id)s), probably from an "
                    "earlier attempt whose answer was lost. It was linked instead of sent again.",
                    number=number, id=payload["id"],
                ))
                return True
        if not check_ir:
            return False
        for year in years:
            requests = api_client.get_ereporting_requests(number, year, supplier_oib, customer_oib, 3)
            # success False = rejected by the Tax Authority: then it must be reported again.
            reported = [r for r in requests if r.get("success") is not False]
            if reported:
                created_on = reported[-1].get("createdOn")
                if not self._eposlovanje_is_same_invoice(Document._parse_datetime(created_on)):
                    raise UserError(_(
                        "Number %(number)s is already used in ePoslovanje by another invoice to this customer, "
                        "fiscalized without an eInvoice (IR) on %(issued)s. This invoice was not sent. "
                        "Continue the numbering after the last invoice issued outside Odoo: reset the invoice "
                        "to draft, enter the next free number in the full format of the journal "
                        "(e.g. %(example)s), confirm it and send it again.",
                        number=number, issued=Document._format_api_time(created_on), example=self.name,
                    ))
                note = _(
                    "Invoice %s was already fiscalized without an eInvoice (IR) through ePoslovanje, "
                    "probably in an earlier attempt whose answer was lost. It was not reported again.",
                    number,
                )
                self._eposlovanje_mark_reported(reported[-1].get("referenceId"))
                self.message_post(body=note)
                return True
        return False

    def _eposlovanje_link_document(self, payload, note):
        """Mark the invoice as sent with an outgoing eInvoice found in ePoslovanje."""
        self.ensure_one()
        Document = self.env["eposlovanje.document"]
        self.write({
            "eposlovanje_external_id": int(payload["id"]),
            "eposlovanje_state": "sent",
        })
        # Keep the number and issue time the Tax Authority received, not those of the retry.
        self._eposlovanje_set_fiscal_data(
            payload.get("documentId"), Document._parse_datetime(payload.get("issuedOn"))
        )
        self.message_post(body=note)
        Document._sync_document(payload, "outgoing", self.company_id)
        self._eposlovanje_try_archive()

    def _eposlovanje_set_fiscal_data(self, number, issued_on):
        """Fiscal number and issue time as in ePoslovanje (the standard HR tab, the report
        and the BillingReference of credit notes use them). l10n_hr_edi stores them only
        when sending succeeds, so they are missing after a lost answer."""
        self.ensure_one()
        vals = {k: v for k, v in (("fiscalization_number", number), ("invoice_sending_time", issued_on)) if v}
        if not vals:
            return
        if not self.l10n_hr_edi_addendum_id:
            self.l10n_hr_edi_addendum_id = self.env["l10n_hr_edi.addendum"].create({"move_id": self.id})
        self.l10n_hr_edi_addendum_id.with_context(eposlovanje_fiscal_data=True).write(vals)

    def _eposlovanje_send_einvoice(self, api_client, xml):
        _ = self.env._
        validation = api_client.validate_document(xml)
        errors = []
        if isinstance(validation, dict):
            errors = validation.get("errors") or validation.get("Errors") or []
        if errors:
            raise UserError(
                _("ePoslovanje validation failed:") + "\n- " + "\n- ".join(str(e) for e in errors)
            )
        result = api_client.send_document(xml, send_as_email=False)
        external_id = result.get("id") if isinstance(result, dict) else None
        if not external_id:
            raise UserError(_("ePoslovanje did not return a document ID: %s", result))
        message = result.get("message") or ""
        self.write({
            "eposlovanje_external_id": int(external_id),
            "eposlovanje_state": "sent",
        })
        self.message_post(body=_(
            "eInvoice sent through ePoslovanje (%(env)s), ID %(id)s. %(msg)s",
            env=self.company_id.eposlovanje_environment, id=external_id, msg=message,
        ))
        # Show the status and the document on the invoice right away (also archives it).
        try:
            with self.env.cr.savepoint():
                self._eposlovanje_refresh_status()
        except Exception as exc:  # noqa: BLE001 - the synchronization catches up later
            _logger.info("ePoslovanje: status of %s not available yet: %s", self.name, exc)
        if not self.eposlovanje_archived:
            self._eposlovanje_try_archive()
        return "sent"

    def _eposlovanje_mark_reported(self, response_id):
        """Fiscalized without an eInvoice (IR): the Tax Authority accepted the report."""
        self.eposlovanje_state = "reported"
        self.l10n_hr_edi_addendum_id.write({
            "fiscalization_status": "0",
            "fiscalization_error": "None",
            "fiscalization_request": response_id or False,
            "fiscalization_channel_type": "1",
        })

    def _eposlovanje_report_ir(self, api_client, xml, oib, deliver_by_email):
        _ = self.env._
        result = api_client.report_document(xml, "IR")
        response_id = result.get("responseId") if isinstance(result, dict) else False
        message = (result.get("message") if isinstance(result, dict) else "") or ""
        self._eposlovanje_mark_reported(response_id)
        body = _(
            "Customer (OIB %(oib)s) is not registered for eInvoices: the invoice was fiscalized "
            "without an eInvoice (IR). Tax Authority request ID: %(rid)s. %(msg)s",
            oib=oib, rid=response_id or "-", msg=message,
        )
        if not deliver_by_email:
            body += " " + _("Deliver the invoice to the customer yourself (e.g. by e-mail).")
        self.message_post(body=body)
        return "reported"

    def action_eposlovanje_fiscalize(self):
        """Retry fiscalization of an eInvoice already in ePoslovanje (after an error)."""
        for move in self.filtered("eposlovanje_external_id"):
            EPoslovanjeAPI(move.company_id).fiscalize_document(move.eposlovanje_external_id)
            move.message_post(body=self.env._("Fiscalization requested again in ePoslovanje."))
        self._eposlovanje_refresh_status()
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    # ------------------------------------------------------------------
    # Status, archive
    # ------------------------------------------------------------------
    def _eposlovanje_refresh_status(self):
        """Status of the document from ePoslovanje (after sending; otherwise the cron does it)."""
        Document = self.env["eposlovanje.document"]
        for move in self.filtered("eposlovanje_external_id"):
            data = EPoslovanjeAPI(move.company_id).get_document_status(move.eposlovanje_external_id)
            if not isinstance(data, dict) or not data.get("id"):
                raise UserError(self.env._("ePoslovanje returned an unexpected response: %s", data))
            direction = "incoming" if move.is_purchase_document() else "outgoing"
            Document.with_company(move.company_id)._sync_document(data, direction, move.company_id)
            if not move.eposlovanje_archived:
                move._eposlovanje_try_archive()

    def _eposlovanje_try_archive(self):
        for move in self:
            try:
                with self.env.cr.savepoint():
                    move.action_eposlovanje_fetch_archive()
            except Exception as exc:  # noqa: BLE001 - archive must never block sending
                _logger.info("ePoslovanje: archive for %s not available yet: %s", move.name, exc)

    def action_eposlovanje_fetch_archive(self):
        """Attach the signed XML and the PDF visualization from ePoslovanje."""
        for move in self.filtered("eposlovanje_external_id"):
            api_client = EPoslovanjeAPI(move.company_id)
            base = move._eposlovanje_file_base()

            signed = api_client.get_document(move.eposlovanje_external_id).get("document")
            if signed:
                move._eposlovanje_attach(f"{base}.xml", signed.encode("utf-8"), "application/xml")

            pdf = api_client.get_visualization(move.eposlovanje_external_id).get("pdf")
            if pdf:
                move._eposlovanje_attach(f"{base}.pdf", base64.b64decode(pdf), "application/pdf")

            if signed:
                move.eposlovanje_archived = True
        return True

    def _eposlovanje_apply_document(self, document):
        """Status and fiscalization from ePoslovanje -> invoice and the standard HR tab."""
        self.ensure_one()
        if (
            document.direction == "outgoing"
            and not self.eposlovanje_state
            and self.is_sale_document()
            and self.state == "posted"
        ):
            # Sent, but the answer was lost (or sent from the ePoslovanje web): never send it again.
            note = self.env._(
                "eInvoice %(number)s found in ePoslovanje (ID %(id)s) during synchronization: "
                "the invoice is marked as sent.",
                number=document.document_id, id=document.external_id,
            )
            self.write({
                "eposlovanje_external_id": document.external_id,
                "eposlovanje_state": "sent",
            })
            self._eposlovanje_set_fiscal_data(document.document_id, document.issued_on)
            self.message_post(body=note)
            self._eposlovanje_try_archive()
        if (
            self.is_purchase_document()
            or not self.l10n_hr_edi_addendum_id
            or self.eposlovanje_state == "reported"
        ):
            return
        vals = {"fiscalization_channel_type": "0"}
        if document.fiscalized == "yes":
            vals.update({
                "fiscalization_status": "0",
                "fiscalization_error": "None",
                "fiscalization_request": document.fiscalization_reference or False,
            })
        elif document.fiscalized == "error":
            vals.update({
                "fiscalization_status": "1",
                "fiscalization_error": (document.ereporting_description or "")[:255] or "Error",
                "fiscalization_request": document.fiscalization_reference or False,
            })
        else:
            vals["fiscalization_status"] = "2"
        self.l10n_hr_edi_addendum_id.write(vals)

    # ------------------------------------------------------------------
    # Payment reporting (eReporting > Paid)
    # ------------------------------------------------------------------
    def _eposlovanje_payment_partials(self):
        """Reconciliations of the invoice with real payments (bank statements, payments).
        Reconciliation with a credit note is not a payment: the invoice is cancelled
        (fully or partly), nothing is paid."""
        self.ensure_one()
        lines = self.line_ids.filtered(lambda l: l.account_id.account_type == "asset_receivable")
        return lines.matched_credit_ids.filtered(
            lambda p: p.credit_move_id.move_id.move_type not in ("out_refund", "in_refund")
        )

    def _eposlovanje_paid_amount(self):
        return sum(self._eposlovanje_payment_partials().mapped("debit_amount_currency"))

    def _eposlovanje_last_payment_date(self):
        dates = [d for d in self._eposlovanje_payment_partials().mapped("max_date") if d]
        return max(dates) if dates else fields.Date.context_today(self)

    def _eposlovanje_report_payments(self, raise_errors=True, commit=False):
        """Report unreported payments of fiscalized invoices. Returns the number reported.

        A payment removed or reduced after reporting gives a negative amount: the API
        accepts it as a correction of the report. commit: keep each report even if a
        later invoice fails (the Tax Authority has it, it must not be reported twice).
        """
        self._eposlovanje_check_internal()
        reported = 0
        for move in self:
            if not raise_errors:  # cron (OdooBot): messages for the people working on the invoice
                move = move.with_context(lang=move.invoice_user_id.lang or self.env.user.lang)
            _ = move.env._
            if (
                move.move_type != "out_invoice"
                or move.eposlovanje_state not in ("sent", "reported")
                or move.l10n_hr_fiscalization_status != "0"
            ):
                continue
            api_client = EPoslovanjeAPI(move.company_id)
            if move.eposlovanje_payment_unconfirmed_on and not move._eposlovanje_check_unconfirmed_payment(api_client):
                continue  # not known yet whether the earlier report arrived: try again later
            amount = move.currency_id.round(move._eposlovanje_paid_amount() - move.l10n_hr_payment_reported_amount)
            if move.currency_id.is_zero(amount):
                continue

            method = move.l10n_hr_payment_method_type or "T"
            correction = amount < 0
            payment_date = fields.Date.to_string(
                fields.Date.context_today(move) if correction else move._eposlovanje_last_payment_date()
            )
            started = fields.Datetime.now()
            try:
                if move.eposlovanje_state == "sent":
                    api_client.report_paid(
                        move.eposlovanje_external_id, payment_date, amount, PAYMENT_TYPES.get(method, 1)
                    )
                else:  # IR: invoice is not in ePoslovanje
                    api_client.report_paid_without_id(
                        move.l10n_hr_fiscalization_number,
                        fields.Date.to_string(move.invoice_date),
                        self._eposlovanje_oib(move.company_id.partner_id),
                        self._eposlovanje_oib(move.partner_id),
                        payment_date, amount, PAYMENT_TYPES.get(method, 1),
                    )
            except EPoslovanjeConnectionError as exc:
                # The report may have arrived: never report it again before checking.
                move.write({
                    "eposlovanje_payment_unconfirmed_on": started,
                    "eposlovanje_payment_unconfirmed_amount": amount,
                })
                move.message_post(body=_(
                    "No answer from ePoslovanje to the payment report of %(amount).2f %(cur)s (%(error)s). "
                    "Before the next report Odoo checks in ePoslovanje whether it was received.",
                    amount=amount, cur=move.currency_id.name, error=exc.args[0],
                ))
                if commit:
                    self.env.cr.commit()
                continue
            except UserError as exc:
                if raise_errors:
                    raise
                move.message_post(body=_("Payment report failed: %s", exc.args[0]))
                continue

            move.l10n_hr_edi_addendum_id.payment_reported_amount += amount
            if correction:
                body = _(
                    "Payment report corrected at the Tax Authority (ePoslovanje), the payment was "
                    "removed or reduced: %(amount).2f %(cur)s, date %(date)s, payment method %(method)s.",
                    amount=amount, cur=move.currency_id.name, date=payment_date, method=method,
                )
            else:
                body = _(
                    "Payment reported to the Tax Authority (ePoslovanje): %(amount).2f %(cur)s, "
                    "payment date %(date)s, payment method %(method)s.",
                    amount=amount, cur=move.currency_id.name, date=payment_date, method=method,
                )
            move.message_post(body=body)
            reported += 1
            if commit:
                self.env.cr.commit()
        return reported

    def _eposlovanje_check_unconfirmed_payment(self, api_client):
        """A payment report got no answer: look in ePoslovanje whether it arrived (payment
        requests of the invoice created since then). False when this cannot be checked now."""
        self.ensure_one()
        _ = self.env._
        since = self.eposlovanje_payment_unconfirmed_on - timedelta(minutes=5)
        issued = self.l10n_hr_invoice_sending_time or self.invoice_date
        try:
            requests_ = api_client.get_ereporting_requests(
                self._eposlovanje_fiscal_number(), issued.year,
                self._eposlovanje_oib(self.company_id.partner_id), self._eposlovanje_partner_oib(),
                request_type=4,
            )
        except UserError as exc:
            _logger.info("ePoslovanje: payment requests of %s not checked: %s", self.name, exc)
            return False
        Document = self.env["eposlovanje.document"]
        received = any(
            (created := Document._parse_datetime(request.get("createdOn")))
            and fields.Datetime.to_datetime(created) >= since
            for request in requests_
        )
        amount = self.eposlovanje_payment_unconfirmed_amount
        if received:
            self.l10n_hr_edi_addendum_id.payment_reported_amount += amount
            body = _("The payment report of %(amount).2f %(cur)s without answer was received by ePoslovanje: "
                     "it is not reported again.", amount=amount, cur=self.currency_id.name)
        else:
            body = _("The payment report of %(amount).2f %(cur)s without answer did not reach ePoslovanje: "
                     "it is reported again.", amount=amount, cur=self.currency_id.name)
        self.write({"eposlovanje_payment_unconfirmed_on": False, "eposlovanje_payment_unconfirmed_amount": 0.0})
        self.message_post(body=body)
        return True

    def action_eposlovanje_report_paid(self):
        _ = self.env._
        reported = self._eposlovanje_report_payments(raise_errors=len(self) == 1)
        if not reported and len(self) == 1:
            if self.eposlovanje_payment_unconfirmed_on:
                return self._eposlovanje_notify(_(
                    "No answer from ePoslovanje. Whether the payment report arrived is checked before "
                    "the next report (see the chatter)."), "warning")
            raise UserError(_("There are no unreported payments for this invoice."))
        return self._eposlovanje_notify(
            _("Payments reported: %s", reported), "success" if reported else "warning"
        )

    @api.model
    def _cron_eposlovanje_report_payments(self):
        companies = self.env["res.company"].sudo().search([
            ("eposlovanje_enabled", "=", True),
            ("eposlovanje_api_key", "!=", False),
            ("eposlovanje_bookkeeping", "=", "internal"),
        ])
        for company in companies:
            moves = self.sudo().with_company(company).search([
                ("company_id", "=", company.id),
                ("move_type", "=", "out_invoice"),
                ("eposlovanje_state", "in", ("sent", "reported")),
                ("l10n_hr_edi_addendum_id.fiscalization_status", "=", "0"),
                # Not filtered by payment_state: Odoo marks an invoice paid with a credit note and a
                # payment as "reversed". Credit notes are left out by _eposlovanje_payment_partials.
                ("l10n_hr_payment_unreported", "!=", False),
            ])
            can_commit = self.env["account.move.send"]._can_commit()
            try:
                moves._eposlovanje_report_payments(raise_errors=False, commit=can_commit)
            except Exception:
                _logger.exception("ePoslovanje: automatic payment reporting failed for %s", company.display_name)
                if can_commit:
                    self.env.cr.rollback()  # reports made so far are committed

    # ------------------------------------------------------------------
    # Incoming eInvoices: rejection
    # ------------------------------------------------------------------
    def action_eposlovanje_reject_open(self):
        self.ensure_one()
        document = self.eposlovanje_document_ids.filtered(lambda d: d.direction == "incoming")[:1]
        if not document:
            raise UserError(self.env._("This vendor bill is not linked to an incoming eInvoice."))
        return document.action_reject_open()

    # ------------------------------------------------------------------
    # Protection of sent documents
    # ------------------------------------------------------------------
    def button_draft(self):
        locked = self.filtered(lambda m: m.eposlovanje_state in ("sent", "reported"))
        if locked:
            raise UserError(self.env._(
                "These invoices were sent or fiscalized and cannot be reset to draft: %s. "
                "Issue a credit note instead.",
                ", ".join(locked.mapped("name")),
            ))
        return super().button_draft()

