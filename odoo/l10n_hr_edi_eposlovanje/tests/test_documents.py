from contextlib import contextmanager
from unittest.mock import patch

from freezegun import freeze_time

from odoo.tests import tagged
from odoo.tools import file_open, mute_logger

from .common import CUSTOMER_OIB, SUPPLIER_OIB, UNKNOWN_OIB, EPoslovanjeCommon


@freeze_time("2026-10-22 08:30:05")
@tagged("post_install_l10n", "post_install", "-at_install")
class TestEPoslovanjeDocuments(EPoslovanjeCommon):
    """Synchronization of documents, incoming eInvoices, rejections."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with file_open("l10n_hr_edi/tests/flows/in_invoice.xml", "r") as file:
            cls.incoming_xml = file.read()

    def _sync(self, direction="incoming"):
        return self.env["eposlovanje.document"]._sync_direction(direction)

    def _incoming(self, number="2/1/1", vat=f"HR{SUPPLIER_OIB}", **kwargs):
        return self.api.add_document("incoming", number, vat, xml=self.incoming_xml, **kwargs)

    def _bills(self):
        return self.env["account.move"].search([("move_type", "=", "in_invoice"), ("company_id", "=", self.company.id)])

    # ------------------------------------------------------------------
    # Incoming eInvoices
    # ------------------------------------------------------------------
    def test_first_synchronization_no_vendor_bills(self):
        """The eInvoices received before the first synchronization are usually booked already."""
        self.assertFalse(self.company.eposlovanje_last_incoming_sync)
        self._incoming()
        self.assertEqual(self._sync(), (1, 0, 0))
        document = self.env["eposlovanje.document"].search([("direction", "=", "incoming")])
        self.assertRecordValues(document, [{
            "document_id": "2/1/1", "partner_id": self.supplier.id, "account_move_id": False, "archived": True,
        }])
        self.assertFalse(self._bills())
        self.assertTrue(self.company.eposlovanje_last_incoming_sync)
        # On request (Create vendor bill).
        action = document.action_create_vendor_bill()
        bill = document.account_move_id
        self.assertEqual(action["res_id"], bill.id)
        self.assertRecordValues(bill, [{
            "move_type": "in_invoice", "state": "draft", "eposlovanje_state": "received",
            "eposlovanje_external_id": document.external_id, "eposlovanje_archived": True,
        }])

    def test_new_incoming_einvoice_becomes_draft_vendor_bill(self):
        self._sync()  # first synchronization (nothing yet)
        document_data = self._incoming()
        self.assertEqual(self._sync(), (1, 0, 0))
        document = self.env["eposlovanje.document"].search([("external_id", "=", document_data["id"])])
        bill = document.account_move_id
        self.assertRecordValues(bill, [{
            "move_type": "in_invoice", "state": "draft", "eposlovanje_state": "received",
            "eposlovanje_external_id": document_data["id"], "eposlovanje_archived": True, "ref": "2/1/1",
        }])
        self.assertIn(f"eRacun_{bill.ref.replace('/', '-')}.pdf",
                      self.env["ir.attachment"].search([("res_model", "=", "account.move"), ("res_id", "=", bill.id)])
                      .mapped("name"))
        # The next synchronization updates, it does not create a second bill.
        self.assertEqual(self._sync(), (0, 1, 0))
        self.assertEqual(len(self._bills()), 1)

    def test_vendor_bills_imported_outside_savepoints(self):
        """The standard import commits (not in tests), which destroys open savepoints: the vendor bill
        failed and the synchronization stopped. Checked through the cron, the outermost caller."""
        self._sync()
        self._incoming()
        self._incoming(number="3/1/1")
        savepoint = type(self.env.cr).savepoint
        import_bill = type(self.env["account.journal"])._create_document_from_attachment
        open_savepoints, at_import = [], []

        @contextmanager
        def counted_savepoint(cr, *args, **kwargs):
            with savepoint(cr, *args, **kwargs) as result:
                open_savepoints.append(True)
                try:
                    yield result
                finally:
                    open_savepoints.pop()

        def checked_import(journal, attachment_ids):
            at_import.append(len(open_savepoints))
            return import_bill(journal, attachment_ids)

        with patch.object(type(self.env.cr), "savepoint", counted_savepoint), \
             patch.object(type(self.env["account.journal"]), "_create_document_from_attachment", checked_import):
            self.env["eposlovanje.document"]._cron_sync()
        self.assertEqual(at_import, [0, 0])
        self.assertEqual(len(self._bills()), 2)

    def test_partner_searched_by_oib_never_created(self):
        Partner = self.env["res.partner"].with_context(active_test=False)
        partners = Partner.search_count([])
        self._incoming(number="1/1/1", vat=f"HR{UNKNOWN_OIB}")
        self._incoming(number="3/1/1", vat=SUPPLIER_OIB)  # without HR
        registry_supplier = Partner.create({"name": "Bez PDV-a", "is_company": True, "company_registry": "44444444446"})
        self._incoming(number="4/1/1", vat="44444444446")
        self._sync()
        self.assertEqual(Partner.search_count([]), partners + 1)  # only the one created above
        documents = self.env["eposlovanje.document"].search([("direction", "=", "incoming")], order="document_id")
        self.assertEqual(documents.mapped("partner_id"), self.supplier + registry_supplier)
        self.assertFalse(documents.filtered(lambda d: d.document_id == "1/1/1").partner_id)

    def test_external_bookkeeping_hides_buttons(self):
        """Create vendor bill(s) and Reject eInvoice only with internal bookkeeping."""
        Document = self.env["eposlovanje.document"]

        def list_arch():
            return Document.get_views([(False, "list")])["views"]["list"]["arch"]

        self.assertIn('name="action_create_vendor_bill"', list_arch())
        self.company.sudo().eposlovanje_bookkeeping = "external"
        self.assertNotIn('name="action_create_vendor_bill"', list_arch())
        form_arch = Document.get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertIn("eposlovanje_bookkeeping == 'external'", form_arch)
        self._incoming()
        self._sync()
        self.assertEqual(Document.search([("direction", "=", "incoming")]).eposlovanje_bookkeeping, "external")

    def test_external_bookkeeping_no_vendor_bills(self):
        self._sync()
        self.company.sudo().eposlovanje_bookkeeping = "external"
        self._incoming()
        self._sync()
        document = self.env["eposlovanje.document"].search([("direction", "=", "incoming")])
        self.assertFalse(document.account_move_id)
        self.assertFalse(self._bills())
        with self.assertUserError():
            document.action_create_vendor_bill()
        with self.assertUserError():
            document.action_reject_open()
        wizard = self.env["eposlovanje.reject.wizard"].create({"document_id": document.id, "reason": "Kriva cijena"})
        with self.assertUserError():
            wizard.action_reject()
        self.assertFalse(self.api.count("document/changestatus"))
        self.assertFalse(self.api.count("ereporting/rejected"))
        # Incoming documents are not fiscalized by Odoo either.
        self.api.f2settings["AutomaticFiscalizeIncomingInvoices"] = False
        self._sync()
        self.assertFalse(self.api.count("ereporting/fiscalize"))

    # ------------------------------------------------------------------
    # Rejection
    # ------------------------------------------------------------------
    def test_reject_incoming_einvoice(self):
        self._sync()
        data = self._incoming()
        self._sync()
        document = self.env["eposlovanje.document"].search([("external_id", "=", data["id"])])
        bill = document.account_move_id
        self.assertEqual(bill.state, "draft")
        action = bill.action_eposlovanje_reject_open()
        self.assertEqual(action["context"], {"default_document_id": document.id})
        wizard = self.env["eposlovanje.reject.wizard"].with_context(action["context"]).create({
            "rejection_type": "U", "reason": "Kriva cijena",
        })
        wizard.action_reject()
        changestatus = self.api.payloads("document/changestatus")
        self.assertEqual(len(changestatus), 1)
        self.assertEqual((changestatus[0]["status"], changestatus[0]["note"]), (6, "Kriva cijena"))
        self.assertEqual(changestatus[0]["changedOn"][:16], "2026-10-22T10:30")  # Croatian time
        self.assertEqual(self.api.payloads("ereporting/rejected"), [{
            "rejectionDate": "2026-10-22", "rejectionType": 2, "rejectionReason": "Kriva cijena",
        }])
        self.assertRecordValues(document, [{
            "rejected": True, "rejection_type": "U", "rejection_reason": "Kriva cijena", "status": 6,
        }])
        self.assertRecordValues(bill, [{"state": "cancel", "eposlovanje_state": "rejected"}])
        with self.assertUserError():
            document.action_reject_open()  # only once

    def test_reject_again_after_failed_report(self):
        """The process status 6 was set by an earlier attempt: it is not sent again."""
        data = self._incoming()
        self._sync()
        self.api.set_status(data, 6, "Kriva cijena")
        document = self.env["eposlovanje.document"].search([("external_id", "=", data["id"])])
        wizard = self.env["eposlovanje.reject.wizard"].create({
            "document_id": document.id, "rejection_type": "N", "reason": "Kriva cijena"})
        wizard.action_reject()
        self.assertFalse(self.api.count("document/changestatus"))
        self.assertEqual(self.api.payloads("ereporting/rejected")[0]["rejectionType"], 1)
        self.assertTrue(document.rejected)

    @mute_logger("odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_document")
    def test_refused_rejection_report_and_retry(self):
        data = self._incoming()
        self._sync()
        document = self.env["eposlovanje.document"].search([("external_id", "=", data["id"])])
        self.env["eposlovanje.reject.wizard"].create({
            "document_id": document.id, "rejection_type": "O", "reason": "Ne priznajemo"}).action_reject()
        # The Tax Authority refuses it (answer with the synchronization).
        data["eReportingRequests"][-1].update(success=False, errorCode="S020", errorDescription="Odbijeno")
        messages = len(self._messages(document))
        self._sync()
        self.assertEqual(document.ereporting_status, "error")
        self.assertEqual(len(self._messages(document)), messages + 1)
        self.assertIn("S020", self._messages(document)[0].body)
        self._sync()
        self.assertEqual(len(self._messages(document)), messages + 1)  # told once
        # Retry rejection report (the button is shown for a rejected document with an error).
        document.action_retry_rejection_report()
        self.assertEqual(self.api.payloads("ereporting/rejected")[-1], {
            "rejectionDate": "2026-10-22", "rejectionType": 3, "rejectionReason": "Ne priznajemo",
        })
        self.assertEqual(self.api.count("ereporting/rejected"), 2)
        self.assertNotEqual(document.ereporting_status, "error")
        # Not for a document that was not rejected.
        self._incoming(number="5/1/1")
        self._sync()
        other = self.env["eposlovanje.document"].search([("document_id", "=", "5/1/1")])
        with self.assertUserError():
            other.action_retry_rejection_report()

    def test_customer_rejected_our_einvoice(self):
        salesperson = self.env["res.users"].create({
            "name": "Prodavac", "login": "prodavac", "email": "prodavac@example.com",
            "group_ids": [(6, 0, self.env.ref("account.group_account_invoice").ids)],
            "company_id": self.company.id, "company_ids": [(6, 0, self.company.ids)],
        })
        invoice = self._invoice(invoice_user_id=salesperson.id)
        self._send(invoice)
        data = self.api.document(invoice.eposlovanje_external_id)
        self.api.set_status(data, 6, "Pogresna kolicina")
        self._sync("outgoing")
        activity = invoice.activity_ids
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.user_id, salesperson)
        self.assertIn("Pogresna kolicina", activity.note)
        self.assertTrue(self._messages(invoice).filtered(lambda m: "Pogresna kolicina" in m.body))
        self.assertEqual(self._document(invoice).status, 6)
        self._sync("outgoing")
        self.assertEqual(len(invoice.activity_ids), 1)

    # ------------------------------------------------------------------
    # Fiscalization requested by Odoo, archive, synchronization
    # ------------------------------------------------------------------
    def test_fiscalize_missing_when_automatic_fiscalization_off(self):
        self.api.f2settings = {"AutomaticFiscalizeOutgoingInvoices": False, "AutomaticFiscalizeIncomingInvoices": False}
        delivered = self.api.add_document("outgoing", "7/PP1/1", f"HR{CUSTOMER_OIB}", status=3)
        not_delivered = self.api.add_document("outgoing", "8/PP1/1", f"HR{CUSTOMER_OIB}", status=2)
        requested = self.api.add_document("outgoing", "9/PP1/1", f"HR{CUSTOMER_OIB}", status=4, requests=[
            {"type": 1, "success": None, "createdOn": "2026-10-22T10:00:00"}])
        incoming = self._incoming()
        self._sync("outgoing")
        self._sync("incoming")
        fiscalized = [call[1].rsplit("/", 1)[1] for call in self.api.calls if call[1].startswith("ereporting/fiscalize")]
        self.assertEqual(fiscalized, [str(delivered["id"]), str(incoming["id"])])
        Document = self.env["eposlovanje.document"]
        self.assertEqual(Document.search([("external_id", "=", delivered["id"])]).fiscalized, "yes")
        self.assertEqual(Document.search([("external_id", "=", incoming["id"])]).fiscalized, "yes")
        self.assertEqual(Document.search([("external_id", "=", not_delivered["id"])]).fiscalized, "no")
        self.assertTrue(requested)
        # Not requested twice.
        self._sync("outgoing")
        self._sync("incoming")
        self.assertEqual(self.api.count("ereporting/fiscalize"), 2)

    @mute_logger("odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_document", "odoo.sql_db")
    def test_failed_document_retried(self):
        """A document that cannot be synchronized does not stop the others and is fetched again."""
        self._incoming(number="1/1/1")
        broken = self._incoming(number="2/1/1")
        broken["documentId"] = None  # required in Odoo
        self.assertEqual(self._sync(), (1, 0, 1))
        self.assertFalse(self.company.eposlovanje_last_incoming_sync)
        broken["documentId"] = "2/1/1"
        self.assertEqual(self._sync(), (1, 1, 0))
        self.assertTrue(self.company.eposlovanje_last_incoming_sync)
        self.assertNotIn("modifiedFrom", self.api.params("document/incoming")[-1])

    @mute_logger("odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_document")
    def test_archive_of_documents(self):
        self.api.add_document("outgoing", "7/PP1/1", f"HR{CUSTOMER_OIB}")
        self.api.failures["document/visualization"] = Exception("not ready")
        self._sync("outgoing")
        document = self.env["eposlovanje.document"].search([("document_id", "=", "7/PP1/1")])
        self.assertFalse(document.archived)
        self.assertTrue(document.archive_attempt)
        # Tried again after a day.
        self.api.failures = {}
        self._sync("outgoing")
        self.assertFalse(document.archived)
        with freeze_time("2026-10-23 09:00:00"):
            self._sync("outgoing")
        self.assertTrue(document.archived)
        names = self.env["ir.attachment"].search([
            ("res_model", "=", "eposlovanje.document"), ("res_id", "=", document.id)]).mapped("name")
        self.assertCountEqual(names, ["eRacun_7-PP1-1.xml", "eRacun_7-PP1-1.pdf"])
        # The archive of an invoice is copied to its document, not downloaded again.
        invoice = self._invoice()
        self._send(invoice)
        self.assertTrue(invoice.eposlovanje_archived)
        downloads = self.api.count("document/get")
        self._sync("outgoing")
        self.assertTrue(self._document(invoice).archived)
        self.assertEqual(self.api.count("document/get"), downloads)

    def test_sync_needs_enabled_company(self):
        self.company.sudo().eposlovanje_enabled = False
        with self.assertUserError():
            self._sync()
        self.assertFalse(self.api.calls)
        # The cron skips such companies.
        self.env["eposlovanje.document"]._cron_sync()
        self.assertFalse(self.api.calls)
