from datetime import datetime

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api import EPoslovanjeConnectionError

from .common import COMPANY_OIB, CUSTOMER_IR_OIB, CUSTOMER_OIB, EPoslovanjeCommon, local_now


@freeze_time("2026-10-22 08:30:05")
@tagged("post_install_l10n", "post_install", "-at_install")
class TestEPoslovanjePayments(EPoslovanjeCommon):
    """Payment reporting (eReporting > Paid) with internal bookkeeping."""

    def _sent_invoice(self, partner=None):
        invoice = self._invoice(partner=partner)
        self._send(invoice, sending_methods=["eposlovanje"])
        self.assertEqual(invoice.l10n_hr_fiscalization_status, "0")
        return invoice

    def _cron(self):
        self.env["account.move"]._cron_eposlovanje_report_payments()

    def test_cron_reports_partial_payments_and_correction(self):
        invoice = self._sent_invoice()
        self._cron()
        self.assertFalse(self.api.paid)  # nothing paid yet

        first = self._pay(invoice, 50.0)
        self.assertTrue(invoice.l10n_hr_payment_unreported)
        self._cron()
        self.assertEqual(self.api.paid, [{
            "id": invoice.eposlovanje_external_id, "paymentDate": "2026-10-22", "paidAmount": 50.0, "paymentType": 1,
        }])
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 50.0)
        self.assertFalse(invoice.l10n_hr_payment_unreported)
        self._cron()
        self.assertEqual(len(self.api.paid), 1)  # never twice

        self._pay(invoice, 75.0)
        self._cron()
        self.assertEqual(self.api.paid[-1]["paidAmount"], 75.0)
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)
        self.assertEqual(invoice.payment_state, "paid")

        # The first payment is removed later: a negative amount corrects the report, dated today.
        first.line_ids.remove_move_reconcile()
        with freeze_time("2026-10-24 06:00:00"):
            self._cron()
        self.assertEqual(self.api.paid[-1], {
            "id": invoice.eposlovanje_external_id, "paymentDate": "2026-10-24", "paidAmount": -50.0, "paymentType": 1,
        })
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 75.0)
        self.assertFalse(invoice.l10n_hr_payment_unreported)

    def test_manual_report_and_payment_method(self):
        invoice = self._sent_invoice()
        with self.assertUserError():
            invoice.action_eposlovanje_report_paid()  # nothing to report
        invoice.l10n_hr_payment_method_type = "O"
        self._pay(invoice, 125.0)
        action = invoice.action_eposlovanje_report_paid()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(self.api.paid[0]["paymentType"], 2)
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)

    def test_payment_of_invoice_without_einvoice(self):
        """IR: the invoice is not in ePoslovanje, reported by number and OIBs."""
        invoice = self._sent_invoice(partner=self.customer_ir)
        self.assertEqual(invoice.eposlovanje_state, "reported")
        invoice.l10n_hr_payment_method_type = "Z"
        self._pay(invoice, 125.0)
        self._cron()
        self.assertEqual(self.api.paid, [{
            "id": None,
            "documentId": invoice.l10n_hr_fiscalization_number,
            "issueDate": "2026-10-22",
            "supplierPartyId": COMPANY_OIB,
            "customerPartyId": CUSTOMER_IR_OIB,
            "paymentDate": "2026-10-22",
            "paidAmount": 125.0,
            "paymentType": 3,
        }])

    def test_only_fiscalized_invoices(self):
        self.api.fiscalization = None  # waiting for the fiscalization
        invoice = self._invoice()
        self._send(invoice)
        self.assertEqual(invoice.l10n_hr_fiscalization_status, "2")
        not_sent = self._invoice()
        self._pay(invoice, 125.0)
        self._pay(not_sent, 125.0)
        self._cron()
        self.assertFalse(self.api.paid)
        self.assertEqual(invoice._eposlovanje_report_payments(), 0)
        self.assertEqual(not_sent._eposlovanje_report_payments(), 0)

    def test_credit_note_is_not_a_payment(self):
        # Partly cancelled by a credit note: nothing paid, nothing reported.
        invoice = self._sent_invoice()
        refund = self._invoice(amount=20.0, move_type="out_refund", reversed_entry_id=invoice.id)
        receivable = (invoice + refund).line_ids.filtered(lambda line: line.account_id.account_type == "asset_receivable")
        receivable.reconcile()
        self.assertEqual(invoice.payment_state, "partial")
        self.assertFalse(invoice.l10n_hr_payment_unreported)
        self._cron()
        self.assertFalse(self.api.paid)
        # The rest is paid: only the payment is reported (Odoo calls such an invoice "reversed").
        self._pay(invoice, 100.0)
        self.assertEqual(invoice.payment_state, "reversed")
        self.assertTrue(invoice.l10n_hr_payment_unreported)
        self._cron()
        self.assertEqual([p["paidAmount"] for p in self.api.paid], [100.0])

        # Fully reversed (storno): never reported.
        reversed_invoice = self._sent_invoice()
        reversed_invoice._reverse_moves(cancel=True)
        self.assertEqual(reversed_invoice.payment_state, "reversed")
        self.assertFalse(reversed_invoice.l10n_hr_payment_unreported)
        self._cron()
        self.assertEqual(reversed_invoice._eposlovanje_report_payments(), 0)
        self.assertEqual(len(self.api.paid), 1)

    def test_external_bookkeeping(self):
        invoice = self._sent_invoice()
        self._pay(invoice, 125.0)
        self.company.sudo().eposlovanje_bookkeeping = "external"
        calls = len(self.api.calls)
        self._cron()
        self.assertEqual(len(self.api.calls), calls)
        with self.assertUserError():
            invoice.action_eposlovanje_report_paid()
        self.assertFalse(self.api.paid)

    def test_connection_lost_checked_before_reporting_again(self):
        invoice = self._sent_invoice()
        self._pay(invoice, 50.0)
        self.api.failures["ereporting/paid"] = EPoslovanjeConnectionError("ePoslovanje request failed: Read timed out.")
        self._cron()
        self.assertRecordValues(invoice, [{
            "eposlovanje_payment_unconfirmed_on": datetime(2026, 10, 22, 8, 30, 5),
            "eposlovanje_payment_unconfirmed_amount": 50.0,
            "l10n_hr_payment_reported_amount": 0.0,
        }])
        # Single invoice: the user is told that the answer is missing.
        self.api.failures["ereporting/requests"] = UserError("ePoslovanje (503): Service unavailable")
        action = invoice.action_eposlovanje_report_paid()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertTrue(invoice.eposlovanje_payment_unconfirmed_on)

        # It did arrive: found among the payment requests (type 4) of the invoice, not reported again.
        self.api.failures = {}
        document = self.api.document(invoice.eposlovanje_external_id)
        document["eReportingRequests"].append(
            {"type": 4, "success": True, "paidAmount": 50.0, "createdOn": local_now(), "referenceId": "P-1"})
        with freeze_time("2026-10-22 09:00:00"):
            self._cron()
        self.assertEqual(self.api.params("ereporting/requests")[-1], {
            "documentId": invoice.l10n_hr_fiscalization_number, "issueYear": 2026,
            "supplierPartyVATId": COMPANY_OIB, "customerPartyVATId": CUSTOMER_OIB, "type": 4,
        })
        self.assertFalse(self.api.paid)
        self.assertRecordValues(invoice, [{
            "eposlovanje_payment_unconfirmed_on": False,
            "eposlovanje_payment_unconfirmed_amount": 0.0,
            "l10n_hr_payment_reported_amount": 50.0,
        }])

    def test_connection_lost_report_did_not_arrive(self):
        invoice = self._sent_invoice()
        self._pay(invoice, 125.0)
        self.api.failures["ereporting/paid"] = EPoslovanjeConnectionError("Read timed out.")
        self._cron()
        self.api.failures = {}
        # An older payment request (before the attempt) does not count.
        self.api.document(invoice.eposlovanje_external_id)["eReportingRequests"].append(
            {"type": 4, "success": True, "paidAmount": 10.0, "createdOn": "2026-10-21T08:00:00"})
        self._cron()
        self.assertEqual([p["paidAmount"] for p in self.api.paid], [125.0])
        self.assertFalse(invoice.eposlovanje_payment_unconfirmed_on)
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)

    @mute_logger("odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_document")
    def test_refused_payment_report_is_unreported_again(self):
        """The Tax Authority refuses a queued payment report (answer arrives with the synchronization)."""
        invoice = self._sent_invoice()
        self._pay(invoice, 125.0)
        self._cron()
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)
        request = self.api.document(invoice.eposlovanje_external_id)["eReportingRequests"][-1]
        self.assertEqual((request["type"], request["success"]), (4, None))
        request.update(success=False, errorCode="S010", errorDescription="Neispravan iznos")
        messages = len(self._messages(invoice))
        Document = self.env["eposlovanje.document"]
        Document._sync_direction("outgoing")
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 0.0)
        self.assertTrue(invoice.l10n_hr_payment_unreported)
        self.assertIn("S010", self._messages(invoice)[0].body)
        self.assertEqual(len(self._messages(invoice)), messages + 1)
        # Known: not counted again at the next synchronization.
        Document._sync_direction("outgoing")
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 0.0)
        # Reported again.
        self._cron()
        self.assertEqual([p["paidAmount"] for p in self.api.paid], [125.0, 125.0])
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)
