from datetime import datetime

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api import EPoslovanjeConnectionError

from .common import COMPANY_OIB, CUSTOMER_IR_OIB, CUSTOMER_OIB, NS, EPoslovanjeCommon

ISSUED = datetime(2026, 10, 22, 8, 30, 5)  # 10:30:05 in Zagreb


@freeze_time("2026-10-22 08:30:05")
@tagged("post_install_l10n", "post_install", "-at_install")
class TestEPoslovanjeSending(EPoslovanjeCommon):

    # ------------------------------------------------------------------
    # Sending method: who gets what
    # ------------------------------------------------------------------
    def test_send_einvoice_to_ams_customer(self):
        invoice = self._invoice()
        number = self._fiscal_number(invoice)
        Send = self.env["account.move.send"]
        self.assertEqual(Send._get_default_sending_methods(invoice), {"eposlovanje"})
        wizard = self.env["account.move.send.wizard"].with_context(
            active_model="account.move", active_ids=invoice.ids).create({})
        self.assertTrue(wizard.sending_method_checkboxes["eposlovanje"]["checked"])
        wizard.action_send_and_print()

        self.assertEqual(self.api.count("document/validate"), 1)
        self.assertEqual(self.api.count("document/send"), 1)
        self.assertEqual(self.api.count("ereporting/reportdocument"), 0)
        self.assertEqual(self.api.payloads("document/send")[0]["softwareId"], "Odoo-l10n_hr_edi_eposlovanje")
        external_id = next(iter(self.api.outgoing))
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "sent",
            "eposlovanje_external_id": external_id,
            "l10n_hr_fiscalization_number": number,
            "l10n_hr_invoice_sending_time": ISSUED,
            "l10n_hr_fiscalization_status": "0",
            "l10n_hr_fiscalization_channel_type": "0",
            "eposlovanje_archived": True,
            "show_reset_to_draft_button": False,
        }])
        self.assertEqual(self.customer.eposlovanje_ams_status, "yes")
        # The document is on the invoice right away, with the signed XML and the PDF archived.
        document = self._document(invoice)
        self.assertRecordValues(document, [{
            "direction": "outgoing", "external_id": external_id, "document_id": number,
            "partner_id": self.customer.id, "fiscalized": "yes", "status": 3,
        }])
        self.assertEqual(invoice.eposlovanje_status, "Status 3")
        names = self.env["ir.attachment"].search([
            ("res_model", "=", "account.move"), ("res_id", "=", invoice.id), ("name", "=like", "eRacun_%"),
        ]).mapped("name")
        base = "eRacun_" + number.replace("/", "-")
        self.assertCountEqual(names, [f"{base}.xml", f"{base}.pdf"])
        # The XML sent: number and issue time as on the invoice (local time, HR-BR-2), parties by OIB.
        tree = self._sent_tree()
        self.assertEqual(tree.findtext("cbc:ID", namespaces=NS), number)
        self.assertEqual(tree.findtext("cbc:IssueDate", namespaces=NS), "2026-10-22")
        self.assertEqual(tree.findtext("cbc:IssueTime", namespaces=NS), "10:30:05")
        self.assertEqual(
            tree.findtext("cac:AccountingCustomerParty/cac:Party/cbc:EndpointID", namespaces=NS), CUSTOMER_OIB)
        # Sent once: a second Send does not send it again (and ePoslovanje is not offered any more).
        self.assertNotIn("eposlovanje", Send._get_default_sending_methods(invoice))
        self._send(invoice, sending_methods=["eposlovanje"])
        self.assertEqual(self.api.count("document/send"), 1)

    def test_not_in_ams_fiscalized_without_einvoice_and_emailed(self):
        invoice = self._invoice(partner=self.customer_ir)
        number = self._fiscal_number(invoice)
        self.assertEqual(self.env["account.move.send"]._get_default_sending_methods(invoice), {"eposlovanje", "email"})
        self._send(invoice)

        self.assertEqual(self.api.count("document/send"), 0)
        self.assertEqual(self.api.count("ereporting/reportdocument"), 1)
        self.assertEqual(self.api.payloads("ereporting/reportdocument")[0]["type"], "IR")
        # Not reported before: checked first (also an earlier IR report, type 3).
        self.assertEqual(self.api.params("ereporting/requests"), [{
            "documentId": number, "issueYear": 2026, "supplierPartyVATId": COMPANY_OIB,
            "customerPartyVATId": CUSTOMER_IR_OIB, "type": 3,
        }])
        reference = self.api.ereporting[0]["referenceId"]
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "reported",
            "eposlovanje_external_id": 0,
            "l10n_hr_fiscalization_status": "0",
            "l10n_hr_fiscalization_channel_type": "1",
            "l10n_hr_fiscalization_request": reference,
            "l10n_hr_fiscalization_number": number,
        }])
        self.assertEqual(self.customer_ir.eposlovanje_ams_status, "no")
        self.assertFalse(invoice.eposlovanje_document_ids)
        # Delivered by e-mail, with the PDF only (the XML is for ePoslovanje).
        mail = self._messages(invoice).filtered(lambda m: self.customer_ir in m.partner_ids)
        self.assertEqual(len(mail), 1)
        self.assertTrue(mail.attachment_ids)
        self.assertFalse([name for name in mail.attachment_ids.mapped("name") if name.endswith(".xml")])

    def test_person_and_foreign_customer_only_email(self):
        Send = self.env["account.move.send"]
        for partner in (self.person, self.foreign):
            with self.subTest(partner=partner.name):
                invoice = self._invoice(partner=partner)
                self.assertFalse(invoice._eposlovanje_is_applicable())
                self.assertEqual(Send._get_default_sending_methods(invoice), {"email"})
                wizard = self.env["account.move.send.wizard"].with_context(
                    active_model="account.move", active_ids=invoice.ids).create({})
                self.assertNotIn("eposlovanje", wizard.sending_method_checkboxes)
                self._send(invoice)
                # Even if ePoslovanje is chosen explicitly, it is skipped.
                self._send(invoice, sending_methods=["eposlovanje", "email"])
                self.assertFalse(invoice.eposlovanje_state)
                self.assertFalse(self.api.calls)
                self.assertEqual(len(self._messages(invoice).filtered(lambda m: partner in m.partner_ids)), 2)

    def test_not_applicable(self):
        invoice = self._invoice(post=False)
        self.assertFalse(invoice._eposlovanje_is_applicable())  # draft
        invoice.action_post()
        self.assertTrue(invoice._eposlovanje_is_applicable())
        self.company.sudo().eposlovanje_enabled = False
        self.assertFalse(invoice._eposlovanje_is_applicable())
        self.assertFalse(self.env["account.move.send"]._is_applicable_to_company("eposlovanje", self.company))
        self.company.sudo().eposlovanje_enabled = True
        self.customer.vat = "BE0477472701"  # a foreign VAT number is not an OIB
        self.assertFalse(invoice._eposlovanje_is_applicable())

    def test_ams_check_cached_on_partner(self):
        partner = self.customer
        published = partner._eposlovanje_ams_published(self.company)
        self.assertTrue(published)
        self.assertEqual(self.api.payloads("ams/check"), [{"schema": "9934", "identifier": CUSTOMER_OIB}])
        self.assertEqual(partner.eposlovanje_ams_checked_on, fields.Datetime.now())
        # Within 24 hours the answer on the partner is used (preselection in the Send dialog).
        self.assertTrue(partner._eposlovanje_ams_published(self.company))
        self.assertEqual(self.api.count("ams/check"), 1)
        # Sending always checks again.
        self.api.ams[CUSTOMER_OIB] = False
        self.assertFalse(partner._eposlovanje_ams_published(self.company, refresh=True))
        self.assertEqual(partner.eposlovanje_ams_status, "no")
        # After 24 hours it is checked again; without an answer the last known status is used.
        self.api.ams[CUSTOMER_OIB] = True
        with freeze_time("2026-10-23 09:00:00"):
            self.assertTrue(partner._eposlovanje_ams_published(self.company))
            self.assertEqual(self.api.count("ams/check"), 3)
        self.api.failures["ams/check"] = EPoslovanjeConnectionError("Read timed out.")
        with freeze_time("2026-10-25 09:00:00"):
            self.assertTrue(partner._eposlovanje_ams_published(self.company))
            with self.assertUserError("Read timed out"):
                partner._eposlovanje_ams_published(self.company, refresh=True, raise_errors=True)
        # A contact person of the company: the company is checked. A person is never in AMS.
        contact = self.env["res.partner"].create({"name": "Marko", "parent_id": partner.id})
        self.assertTrue(contact._eposlovanje_ams_published(self.company))
        self.assertFalse(self.person._eposlovanje_ams_published(self.company))
        self.assertEqual(self.api.count("ams/check"), 5)

    # ------------------------------------------------------------------
    # Never twice: duplicate protection and self-repair
    # ------------------------------------------------------------------
    def test_existing_einvoice_linked_not_sent_again(self):
        """An earlier attempt reached ePoslovanje although its answer was lost."""
        invoice = self._invoice()
        number = self._fiscal_number(invoice)
        existing = self.api.add_document("outgoing", number, f"HR{CUSTOMER_OIB}", issued_on="2026-10-22T10:00:00",
                                         requests=[{"type": 1, "success": True, "referenceId": "F-1",
                                                    "createdOn": "2026-10-22T10:00:01"}])
        self._send(invoice)
        self.assertEqual(self.api.count("document/send"), 0)
        self.assertEqual(self.api.count("document/validate"), 0)
        self.assertEqual(self.api.params("document/statuslookup"), [{
            "documentId": number, "supplierPartyVATId": COMPANY_OIB,
            "customerPartyVATId": CUSTOMER_OIB, "issueYear": 2026,
        }])
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "sent",
            "eposlovanje_external_id": existing["id"],
            # The issue time the Tax Authority received, not the one of this attempt.
            "l10n_hr_invoice_sending_time": datetime(2026, 10, 22, 8, 0, 0),
            "l10n_hr_fiscalization_number": number,
            "l10n_hr_fiscalization_status": "0",
            "eposlovanje_archived": True,
        }])
        self.assertEqual(self._document(invoice).external_id, existing["id"])

    def test_existing_ir_report_linked_not_reported_again(self):
        invoice = self._invoice(partner=self.customer_ir)
        number = self._fiscal_number(invoice)
        # A report refused by the Tax Authority does not count, an accepted one does.
        self.api.ereporting += [
            {"type": 3, "documentId": number, "issueYear": 2026, "success": False, "referenceId": "IR-refused",
             "createdOn": "2026-10-22T09:00:00"},
            {"type": 3, "documentId": number, "issueYear": 2026, "success": True, "referenceId": "IR-earlier",
             "createdOn": "2026-10-22T10:00:00"},
        ]
        self._send(invoice)
        self.assertEqual(self.api.count("ereporting/reportdocument"), 0)
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "reported",
            "l10n_hr_fiscalization_status": "0",
            "l10n_hr_fiscalization_request": "IR-earlier",
        }])

    def test_refused_ir_report_is_reported_again(self):
        invoice = self._invoice(partner=self.customer_ir)
        self.api.ereporting.append({
            "type": 3, "documentId": self._fiscal_number(invoice), "issueYear": 2026, "success": False,
            "referenceId": "IR-refused", "createdOn": "2026-10-22T09:00:00",
        })
        self._send(invoice)
        self.assertEqual(self.api.count("ereporting/reportdocument"), 1)
        self.assertEqual(invoice.eposlovanje_state, "reported")
        self.assertNotEqual(invoice.l10n_hr_fiscalization_request, "IR-refused")

    def test_number_used_by_another_einvoice(self):
        """The number was used by an invoice issued in ePoslovanje itself before Odoo: nothing is
        sent or linked, and after the number is corrected the invoice is sent."""
        invoice = self._invoice()
        name, number = invoice.name, self._fiscal_number(invoice)
        self.api.add_document("outgoing", number, f"HR{CUSTOMER_OIB}", issued_on="2026-09-29T14:02:01", amount=700.0)
        with self.assertUserError("700.0 EUR"):
            self._send(invoice)
        self.assertEqual(self.api.count("document/send"), 0)
        self.assertFalse(invoice.eposlovanje_state)
        # The synchronization does not link it either.
        self.env["eposlovanje.document"]._sync_direction("outgoing")
        self.env["eposlovanje.document"]._sync_direction("outgoing")
        self.assertFalse(invoice.eposlovanje_state)
        self.assertFalse(self._document(invoice))

        invoice.button_draft()
        sequence, suffix = number.split("/", 1)
        invoice.name = name.replace(f"{sequence}/{suffix}", f"{int(sequence) + 1}/{suffix}")
        invoice.action_post()
        self._send(invoice)
        self.assertEqual(self.api.count("document/send"), 1)
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "sent",
            "l10n_hr_fiscalization_number": f"{int(sequence) + 1}/{suffix}",
        }])

    def test_number_used_by_another_einvoice_same_amount(self):
        """The same amount (e.g. a subscription), but issued before this invoice."""
        invoice = self._invoice()
        self.api.add_document("outgoing", self._fiscal_number(invoice), f"HR{CUSTOMER_OIB}",
                              issued_on="2026-09-29T14:02:01")
        with self.assertUserError("29.09.2026 14:02:01"):
            self._send(invoice)
        self.env["eposlovanje.document"]._sync_direction("outgoing")
        self.assertEqual(self.api.count("document/send"), 0)
        self.assertFalse(invoice.eposlovanje_state)

    def test_number_used_by_another_ir_report(self):
        invoice = self._invoice(partner=self.customer_ir)
        self.api.ereporting.append({
            "type": 3, "documentId": self._fiscal_number(invoice), "issueYear": 2026, "success": True,
            "referenceId": "IR-other", "createdOn": "2026-09-29T14:02:01",
        })
        with self.assertUserError("29.09.2026 14:02:01"):
            self._send(invoice)
        self.assertEqual(self.api.count("ereporting/reportdocument"), 0)
        self.assertFalse(invoice.eposlovanje_state)

    def test_synchronization_marks_unsent_invoice_as_sent(self):
        """Sent, but the answer was lost and the transaction rolled back (no fiscal data in Odoo):
        the synchronization finds the eInvoice by the number derived from the invoice name."""
        invoice = self._invoice()
        number = self._fiscal_number(invoice)
        self.assertFalse(invoice.l10n_hr_edi_addendum_id)
        document = self.api.add_document("outgoing", number, f"HR{CUSTOMER_OIB}", issued_on="2026-10-22T10:20:00")
        self.env["eposlovanje.document"]._sync_direction("outgoing")
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "sent",
            "eposlovanje_external_id": document["id"],
            "l10n_hr_fiscalization_number": number,
            "l10n_hr_invoice_sending_time": datetime(2026, 10, 22, 8, 20, 0),
        }])
        self.assertEqual(self._document(invoice).external_id, document["id"])
        # Send does not send it again.
        self.assertFalse(invoice._eposlovanje_is_applicable())

    # ------------------------------------------------------------------
    # Errors
    # ------------------------------------------------------------------
    def test_validation_error_nothing_sent_then_retry(self):
        invoice = self._invoice()
        self.api.validation_errors = ["HR-BR-25: KPD nedostaje"]
        self._send(invoice, allow_raising=False)
        self.assertEqual(self.api.count("document/send"), 0)
        self.assertFalse(invoice.eposlovanje_state)
        self.assertFalse(invoice.eposlovanje_external_id)
        self.assertFalse(invoice.ubl_cii_xml_id)
        self.assertIn("HR-BR-25: KPD nedostaje", self._messages(invoice)[0].body)
        with self.assertUserError("HR-BR-25: KPD nedostaje"):
            self._send(invoice)

        self.api.validation_errors = []
        self._send(invoice)
        self.assertEqual(invoice.eposlovanje_state, "sent")
        self.assertEqual(self.api.count("document/send"), 1)

    def test_api_error_nothing_sent(self):
        invoice = self._invoice()
        self.api.failures["document/send"] = UserError("ePoslovanje (400): Neispravan dokument")
        self._send(invoice, allow_raising=False)
        self.assertFalse(invoice.eposlovanje_state)
        self.assertIn("Neispravan dokument", self._messages(invoice)[0].body)

        invoice_ir = self._invoice(partner=self.customer_ir)
        self.api.failures = {"ereporting/reportdocument": UserError("ePoslovanje (500): Greska")}
        self._send(invoice_ir, sending_methods=["eposlovanje"], allow_raising=False)
        self.assertFalse(invoice_ir.eposlovanje_state)
        self.assertNotEqual(invoice_ir.l10n_hr_fiscalization_status, "0")

        self.api.failures = {}
        self._send(invoice + invoice_ir, sending_methods=["eposlovanje"])
        self.assertEqual(invoice.eposlovanje_state, "sent")
        self.assertEqual(invoice_ir.eposlovanje_state, "reported")

    def test_connection_lost_then_retry_links(self):
        """No answer to /document/send: the invoice may have arrived. The retry links it."""
        invoice = self._invoice()
        number = self._fiscal_number(invoice)
        self.api.failures["document/send"] = EPoslovanjeConnectionError("ePoslovanje request failed: Read timed out.")
        with self.assertUserError("Read timed out"):
            self._send(invoice)
        self._send(invoice, allow_raising=False)
        self.assertFalse(invoice.eposlovanje_state)
        self.assertEqual(self.api.count("document/send"), 2)
        sent_xml = self.api.payloads("document/send")[-1]["document"]

        # It did arrive: ePoslovanje has it with the number and time of the lost attempt.
        self.api.failures = {}
        arrived = self.api.add_document("outgoing", number, f"HR{CUSTOMER_OIB}",
                                        issued_on="2026-10-22T10:30:05", xml=sent_xml)
        with freeze_time("2026-10-22 09:15:00"):
            self._send(invoice)
        self.assertEqual(self.api.count("document/send"), 2)
        self.assertRecordValues(invoice, [{
            "eposlovanje_state": "sent",
            "eposlovanje_external_id": arrived["id"],
            "l10n_hr_fiscalization_number": number,
            "l10n_hr_invoice_sending_time": ISSUED,
        }])

    def test_fiscalization_error_and_retry(self):
        self.api.fiscalization = "error"
        invoice = self._invoice()
        self._send(invoice)
        self.assertEqual(invoice.eposlovanje_state, "sent")
        self.assertEqual(invoice.l10n_hr_fiscalization_status, "1")
        self.assertIn("S004", invoice.l10n_hr_fiscalization_error)
        invoice.action_eposlovanje_fiscalize()
        self.assertEqual(self.api.payloads("ereporting/fiscalize"), [{}])
        self.assertEqual(invoice.l10n_hr_fiscalization_status, "0")

    # ------------------------------------------------------------------
    # Credit note, embedded PDF, files
    # ------------------------------------------------------------------
    def test_credit_note(self):
        invoice = self._invoice()
        self._send(invoice)
        refund = invoice._reverse_moves()
        refund.action_post()
        self.assertTrue(refund._eposlovanje_is_applicable())
        self._send(refund)
        tree = self._sent_tree()
        self.assertEqual(tree.tag, "{urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2}CreditNote")
        self.assertEqual(tree.findtext("cbc:CreditNoteTypeCode", namespaces=NS), "381")
        self.assertEqual(tree.findtext("cbc:ID", namespaces=NS), refund.l10n_hr_fiscalization_number)
        # HR-BR-6: the fiscal number and date of the original invoice.
        self.assertEqual(
            tree.findtext("cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID", namespaces=NS),
            invoice.l10n_hr_fiscalization_number)
        self.assertEqual(
            tree.findtext("cac:BillingReference/cac:InvoiceDocumentReference/cbc:IssueDate", namespaces=NS),
            "2026-10-22")
        self.assertEqual(refund.eposlovanje_state, "sent")
        # Linked to the credit note (type CreditNote), not to the invoice with the same partner.
        self.assertRecordValues(self._document(refund), [{"document_type": "CreditNote", "account_move_id": refund.id}])
        self.assertEqual(len(self._document(invoice)), 1)

    def test_embedded_pdf(self):
        invoice = self._invoice()
        self._send(invoice)
        references = self._sent_tree().findall("cac:AdditionalDocumentReference", namespaces=NS)
        self.assertEqual(len(references), 1)
        binary = references[0].find("cac:Attachment/cbc:EmbeddedDocumentBinaryObject", namespaces=NS)
        self.assertEqual(binary.get("mimeCode"), "application/pdf")
        self.assertTrue(binary.text)

        self.company.sudo().eposlovanje_embed_pdf = False
        invoice = self._invoice()
        self._send(invoice)
        self.assertEqual(invoice.eposlovanje_state, "sent")
        self.assertFalse(self._sent_tree().findall("cac:AdditionalDocumentReference", namespaces=NS))

    def test_old_files_rebuilt_at_first_sending(self):
        """A PDF made before sending (print, e-mail) has no fiscal number: it is made again."""
        invoice = self._invoice()
        old_pdf = self.env["ir.attachment"].create({
            "name": "old.pdf", "raw": b"old", "res_model": "account.move", "res_id": invoice.id,
            "res_field": "invoice_pdf_report_file",
        })
        invoice.invalidate_recordset(["invoice_pdf_report_id", "invoice_pdf_report_file"])
        self.assertEqual(invoice.invoice_pdf_report_id, old_pdf)
        self._send(invoice)
        self.assertFalse(old_pdf.exists())
        self.assertTrue(invoice.invoice_pdf_report_id)
        self.assertNotEqual(invoice.invoice_pdf_report_id.raw, b"old")

    # ------------------------------------------------------------------
    # Locked fiscal data
    # ------------------------------------------------------------------
    def test_fiscal_data_locked_after_sending(self):
        invoice = self._invoice()
        self._send(invoice)
        number = invoice.l10n_hr_fiscalization_number
        # A copy by e-mail later: l10n_hr_edi sets number and time again on every Send.
        with freeze_time("2026-10-23 12:00:00"):
            self._send(invoice, sending_methods=["email"])
        self.assertEqual(invoice.l10n_hr_fiscalization_number, number)
        self.assertEqual(invoice.l10n_hr_invoice_sending_time, ISSUED)
        self.assertEqual(self.api.count("document/send"), 1)
        invoice.l10n_hr_edi_addendum_id.write({"fiscalization_number": "9/PP1/1", "fiscalization_status": "2"})
        self.assertEqual(invoice.l10n_hr_fiscalization_number, number)
        self.assertEqual(invoice.l10n_hr_fiscalization_status, "2")  # other values are not locked
        # Only the module sets them, with the values from ePoslovanje.
        invoice._eposlovanje_set_fiscal_data("7/PP1/1", "2026-10-22 08:00:00")
        self.assertEqual(invoice.l10n_hr_fiscalization_number, "7/PP1/1")
        # An invoice not sent yet is not locked.
        other = self._invoice()
        self._send(other, sending_methods=["email"])
        with freeze_time("2026-10-22 09:00:00"):
            self._send(other, sending_methods=["email"])
        self.assertEqual(other.l10n_hr_invoice_sending_time, datetime(2026, 10, 22, 9, 0, 0))

    def test_reset_to_draft_blocked(self):
        invoice = self._invoice()
        self.assertTrue(invoice.show_reset_to_draft_button)
        self._send(invoice)
        self.assertFalse(invoice.show_reset_to_draft_button)
        with self.assertUserError(invoice.name):
            invoice.button_draft()
        self.assertEqual(invoice.state, "posted")
        reported = self._invoice(partner=self.customer_ir)
        self._send(reported)
        with self.assertUserError(reported.name):
            reported.button_draft()
        # Not sent through ePoslovanje: the standard behaviour.
        person_invoice = self._invoice(partner=self.person)
        person_invoice.button_draft()
        self.assertEqual(person_invoice.state, "draft")

    # ------------------------------------------------------------------
    # Batch sending
    # ------------------------------------------------------------------
    def test_batch_send_issue_time_in_croatia(self):
        """Batch sending renders the PDF without the time zone of a user (OdooBot): the issue time
        must still be the Croatian time, as in the XML."""
        self.env.user.tz = False
        invoices = self._invoice() + self._invoice(amount=200.0) + self._invoice(partner=self.customer_ir)
        self._send_batch(invoices)
        self.assertEqual(invoices.mapped("eposlovanje_state"), ["sent", "sent", "reported"])
        self.assertEqual(len(set(invoices[:2].mapped("eposlovanje_external_id"))), 2)
        self.assertEqual(invoices.mapped("l10n_hr_invoice_sending_time"), [ISSUED] * 3)
        self.assertEqual(len(self.api.sent), 3)
        for index in range(3):
            self.assertEqual(self._sent_tree(index).findtext("cbc:IssueTime", namespaces=NS), "10:30:05")
        for invoice in invoices:
            pdf = invoice.invoice_pdf_report_id.raw
            self.assertIn(b"10:30:05", pdf)
            self.assertNotIn(b"08:30:05", pdf)
        # The template for custom reports.
        html = str(self.env["ir.qweb"]._render("l10n_hr_edi_eposlovanje.report_invoice_fiscal_data", {"o": invoices[0]}))
        self.assertIn("22.10.2026. 10:30:05", html)
        self.assertIn(invoices[0].l10n_hr_fiscalization_number, html)

    def test_batch_send_one_error(self):
        """One invoice failing does not stop the others."""
        invoices = self._invoice() + self._invoice(partner=self.customer_ir)
        self.api.failures["ereporting/reportdocument"] = EPoslovanjeConnectionError("Read timed out.")
        self._send_batch(invoices)
        self.assertEqual(invoices.mapped("eposlovanje_state"), ["sent", False])
        self.api.failures = {}
        self._send_batch(invoices[1])
        self.assertEqual(invoices[1].eposlovanje_state, "reported")
