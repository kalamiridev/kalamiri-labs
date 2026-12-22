import base64
import copy
from contextlib import contextmanager
from unittest.mock import patch

import pytz
from lxml import etree

from odoo import Command, fields
from odoo.exceptions import UserError

from odoo.addons.l10n_hr_edi.tests.test_hr_edi_common import TestL10nHrEdiCommon
from odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api import EPoslovanjeAPI

# Test OIBs with a valid check digit (no real companies).
COMPANY_OIB = "11111111119"
CUSTOMER_OIB = "12345678903"      # registered in AMS (eInvoices)
CUSTOMER_IR_OIB = "22222222226"   # not registered in AMS (fiscalized without eInvoice)
PERSON_OIB = "68139364755"
SUPPLIER_OIB = "18724543544"      # supplier of l10n_hr_edi/tests/flows/in_invoice.xml
UNKNOWN_OIB = "55555555551"
OPERATOR_OIB = "01234567896"      # set on the test user by TestL10nHrEdiCommon

NS = {
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}


def local_now():
    """Now (frozen in the tests) as the local time the API uses."""
    return pytz.utc.localize(fields.Datetime.now()).astimezone(pytz.timezone("Europe/Zagreb")).strftime(
        "%Y-%m-%dT%H:%M:%S")


class FakeEPoslovanje:
    """ePoslovanje API v2 of the tests: answers by endpoint instead of EPoslovanjeAPI._request.
    Nothing reaches ePoslovanje or the Tax Authority."""

    def __init__(self):
        self.calls = []            # (method, endpoint, payload, params)
        self.ams = {}              # OIB -> registered for eInvoices
        self.outgoing = {}         # ID -> document (as /document/status answers)
        self.incoming = {}
        self.xml = {}              # ID -> signed XML (/document/get)
        self.ereporting = []       # requests without a document ID (IR, payments of IR)
        self.sent = []             # XML of /document/send and /ereporting/reportdocument
        self.paid = []             # payloads of /ereporting/paid
        self.validation_errors = []
        self.fiscalization = "yes"  # result of the fiscalization at sending: "yes", "error" or None
        self.f2settings = {"AutomaticFiscalizeOutgoingInvoices": True, "AutomaticFiscalizeIncomingInvoices": True}
        self.failures = {}         # endpoint prefix -> exception raised (connection lost, API error)
        self.next_id = 1001

    # ------------------------------------------------------------------
    # Helpers for the tests
    # ------------------------------------------------------------------
    def count(self, endpoint):
        return len([c for c in self.calls if c[1].startswith(endpoint)])

    def payloads(self, endpoint):
        return [c[2] for c in self.calls if c[1].startswith(endpoint)]

    def params(self, endpoint):
        return [c[3] for c in self.calls if c[1].startswith(endpoint)]

    def document(self, document_id):
        return self.outgoing.get(document_id) or self.incoming[document_id]

    def add_document(self, direction, number, partner_vat, status=3, document_type="Invoice", issued_on=None,
                     requests=None, xml=None, amount=125.0):
        document_id = self.next_id
        self.next_id += 1
        own, other = f"HR{COMPANY_OIB}", partner_vat
        supplier, customer = (other, own) if direction == "incoming" else (own, other)
        now = local_now()
        document = {
            "id": document_id,
            "documentId": number,
            "documentType": document_type,
            "issuedOn": issued_on or now,
            "amount": amount,
            "currency": "EUR",
            "supplierPartyName": "Dobavljac d.o.o." if direction == "incoming" else "Izdavatelj d.o.o.",
            "supplierPartyVATId": supplier,
            "customerPartyName": "Kupac d.o.o.",
            "customerPartyVATId": customer,
            "status": status,
            "statusHistory": [{"status": status, "statusText": f"Status {status}", "createdOn": now, "note": None}],
            "insertedOn": now,
            "modifiedOn": now,
            "eReportingRequests": list(requests or []),
        }
        (self.incoming if direction == "incoming" else self.outgoing)[document_id] = document
        self.xml[document_id] = xml or f"<Invoice><ID>{number}</ID></Invoice>"
        return document

    def set_status(self, document, status, note=None):
        document["status"] = status
        document["statusHistory"].append(
            {"status": status, "statusText": f"Status {status}", "createdOn": local_now(), "note": note})
        document["modifiedOn"] = local_now()

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def request(self, client, method, path, payload=None, params=None, timeout=60, missing_ok=False):
        endpoint = path.removeprefix("/api/v2/")
        self.calls.append((method, endpoint, copy.deepcopy(payload), dict(params or {})))
        for prefix, error in self.failures.items():
            if endpoint.startswith(prefix):
                raise error
        parts = endpoint.split("/")
        result = self._answer(endpoint, parts, payload or {}, params or {}, missing_ok)
        return copy.deepcopy(result)

    def _answer(self, endpoint, parts, payload, params, missing_ok):
        if endpoint == "ping":
            return {"status": "OK", "message": "pong"}
        if endpoint == "account/f2settings":
            return self.f2settings
        if endpoint == "ams/check":
            return {"publishedOnAms": self.ams.get(payload["identifier"], False)}
        if parts[0] == "businessunits":
            return [[{"code": "PJ1", "name": "Poslovnica Split"}]]
        if endpoint in ("document/incoming", "document/outgoing"):
            documents = list((self.incoming if parts[1] == "incoming" else self.outgoing).values())
            return documents[params["offset"]:params["offset"] + params["limit"]]
        if endpoint == "document/validate":
            return {"errors": self.validation_errors}
        if endpoint == "document/send":
            return self._send(payload["document"])
        if parts[:2] == ["document", "get"]:
            return {"document": self.xml[int(parts[2])]}
        if parts[:2] == ["document", "visualization"]:
            return {"pdf": base64.b64encode(b"%PDF-1.4 visualization").decode()}
        if parts[:2] == ["document", "status"]:
            return self.document(int(parts[2]))
        if endpoint == "document/statuslookup":
            found = [
                d for d in self.outgoing.values()
                if d["documentId"] == params["documentId"] and d["issuedOn"][:4] == str(params["issueYear"])
            ]
            if found:
                return found[0]
            if missing_ok:
                return None
            raise UserError("ePoslovanje (400): Dokument nije pronađen")
        if parts[:2] == ["document", "changestatus"]:
            self.set_status(self.document(int(parts[2])), payload["status"], payload.get("note"))
            return {}
        if parts[:2] == ["ereporting", "fiscalize"]:
            document = self.document(int(parts[2]))
            request_type = 1 if int(parts[2]) in self.outgoing else 2
            document["eReportingRequests"].append(self._request_values(request_type, True))
            return {}
        if endpoint == "ereporting/reportdocument":
            tree = etree.fromstring(payload["document"].encode())
            request = dict(
                self._request_values(3, True),
                documentId=tree.findtext("cbc:ID", namespaces=NS),
                issueYear=int(tree.findtext("cbc:IssueDate", namespaces=NS)[:4]),
            )
            self.ereporting.append(request)
            self.sent.append(payload["document"])
            return {"responseId": request["referenceId"], "message": "Zaprimljeno"}
        if endpoint == "ereporting/requests":
            found = [
                dict(r, documentId=d["documentId"]) for d in self.outgoing.values()
                if d["documentId"] == params["documentId"] and d["issuedOn"][:4] == str(params["issueYear"])
                for r in d["eReportingRequests"]
            ] + [
                r for r in self.ereporting
                if r["documentId"] == params["documentId"] and r["issueYear"] == params["issueYear"]
            ]
            if params.get("type"):
                found = [r for r in found if r["type"] == params["type"]]
            return {"requests": found}
        if parts[:2] == ["ereporting", "paid"]:
            self.paid.append(dict(payload, id=int(parts[2]) if len(parts) > 2 else None))
            request = dict(self._request_values(4, None), paidAmount=payload["paidAmount"])
            if len(parts) > 2:
                self.document(int(parts[2]))["eReportingRequests"].append(request)
            else:
                self.ereporting.append(dict(
                    request, documentId=payload["documentId"], issueYear=int(payload["issueDate"][:4])))
            return {}
        if parts[:2] == ["ereporting", "rejected"]:
            self.document(int(parts[2]))["eReportingRequests"].append(
                dict(self._request_values(5, None), rejectionReason=payload["rejectionReason"]))
            return {}
        raise AssertionError(f"Unexpected ePoslovanje call: {endpoint}")

    def _request_values(self, request_type, success):
        reference = f"REF-{request_type}-{self.next_id}"
        self.next_id += 1
        return {"type": request_type, "success": success, "referenceId": reference, "createdOn": local_now(),
                "description": f"Request {request_type}"}

    def _send(self, xml):
        tree = etree.fromstring(xml.encode())
        document = self.add_document(
            "outgoing",
            tree.findtext("cbc:ID", namespaces=NS),
            tree.findtext("cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID", namespaces=NS),
            document_type=etree.QName(tree).localname,
            issued_on=f"{tree.findtext('cbc:IssueDate', namespaces=NS)}T{tree.findtext('cbc:IssueTime', namespaces=NS)}",
            xml=xml,
        )
        if self.fiscalization:
            request = self._request_values(1, self.fiscalization == "yes")
            if self.fiscalization == "error":
                request.update(errorCode="S004", errorDescription="Neispravan OIB")
            document["eReportingRequests"].append(request)
        self.sent.append(xml)
        return {"id": document["id"], "message": "Dokument je poslan"}


class EPoslovanjeCommon(TestL10nHrEdiCommon):
    """A Croatian company with ePoslovanje (test environment) and a fake API."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        hr = cls.env.ref("base.hr")
        cls.company.partner_id.write({
            "street": "Ulica 1", "city": "Zagreb", "zip": "10000", "country_id": hr.id,
            "vat": f"HR{COMPANY_OIB}", "email": "racuni@izdavatelj.example.com",
        })
        cls.company.sudo().write({
            "eposlovanje_enabled": True,
            "eposlovanje_api_key": "test-key-not-real",
            "eposlovanje_environment": "test",
            "eposlovanje_bookkeeping": "internal",
            "eposlovanje_embed_pdf": True,
        })
        cls.journal = cls.company_data["default_journal_sale"]
        cls.journal.write({
            "l10n_hr_business_premises_label": "PP1",
            "l10n_hr_issuing_device_label": "1",
            "l10n_hr_business_premises_label_refund": "PP1",
            "l10n_hr_issuing_device_label_refund": "2",
        })
        cls.tax_25 = cls.env["account.chart.template"].with_company(cls.company).ref("VAT_S_IN_ROC_25")

        Partner = cls.env["res.partner"]
        address = {"street": "Ilica 1", "city": "Zagreb", "zip": "10000", "country_id": hr.id}
        cls.customer = Partner.create(dict(
            address, name="Kupac d.o.o.", is_company=True, vat=f"HR{CUSTOMER_OIB}", email="kupac@example.com"))
        cls.customer_ir = Partner.create(dict(
            address, name="Obrt Ivo", is_company=True, vat=f"HR{CUSTOMER_IR_OIB}", email="obrt@example.com"))
        cls.person = Partner.create(dict(
            address, name="Ana Horvat", is_company=False, vat=f"HR{PERSON_OIB}", email="ana@example.com"))
        cls.foreign = Partner.create({
            "name": "Client SA", "is_company": True, "vat": "BE0477472701", "email": "client@example.com",
            "street": "Rue 1", "city": "Bruxelles", "zip": "1000", "country_id": cls.env.ref("base.be").id,
        })
        cls.supplier = Partner.create(dict(
            address, name="Dobavljac d.o.o.", is_company=True, vat=f"HR{SUPPLIER_OIB}", email="dobavljac@example.com"))

    def setUp(self):
        super().setUp()
        self.api = FakeEPoslovanje()
        self.api.ams[CUSTOMER_OIB] = True
        patcher = patch.object(EPoslovanjeAPI, "_request", autospec=True, side_effect=self.api.request)
        patcher.start()
        self.addCleanup(patcher.stop)
        # account_peppol (installed automatically) looks partners up on the Peppol network.
        if hasattr(self.env.registry["res.partner"], "_peppol_lookup_participant"):
            patcher = patch.object(self.env.registry["res.partner"], "_peppol_lookup_participant", return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _invoice(self, partner=None, amount=100.0, move_type="out_invoice", post=True, **values):
        invoice = self.env["account.move"].create({
            "move_type": move_type,
            "partner_id": (partner or self.customer).id,
            "journal_id": self.journal.id,
            "invoice_date": "2026-10-22",
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": amount,
                "tax_ids": [Command.set(self.tax_25.ids)],
            })],
            **values,
        })
        if post:
            invoice.action_post()
        return invoice

    def _send(self, invoices, **settings):
        """The standard Send (account.move.send), with the default sending methods unless given."""
        return self.env["account.move.send"]._generate_and_send_invoices(invoices, **settings)

    def _send_batch(self, invoices):
        """Batch sending (Send for several invoices): processed later, as by the sending cron."""
        invoices.sending_data = {"author_user_id": self.env.user.id, "author_partner_id": self.env.user.partner_id.id}
        return self.env["account.move.send"]._generate_and_send_invoices(invoices, from_cron=True)

    def _fiscal_number(self, invoice):
        return invoice._get_l10n_hr_fiscalization_number(invoice.name)

    def _pay(self, invoice, amount):
        """A real payment: a bank entry reconciled with the receivable of the invoice."""
        receivable = invoice.line_ids.filtered(lambda line: line.account_id.account_type == "asset_receivable")
        bank_journal = self.company_data["default_journal_bank"]
        entry = self.env["account.move"].create({
            "move_type": "entry",
            "date": "2026-10-22",
            "journal_id": bank_journal.id,
            "line_ids": [
                Command.create({"account_id": bank_journal.default_account_id.id, "debit": amount,
                                "partner_id": invoice.commercial_partner_id.id}),
                Command.create({"account_id": receivable.account_id.id, "credit": amount,
                                "partner_id": invoice.commercial_partner_id.id}),
            ],
        })
        entry.action_post()
        (receivable + entry.line_ids.filtered(lambda line: line.account_id == receivable.account_id)).reconcile()
        return entry

    def _document(self, invoice):
        return self.env["eposlovanje.document"].search([("account_move_id", "=", invoice.id)])

    def _sent_tree(self, index=-1):
        return etree.fromstring(self.api.sent[index].encode())

    def _messages(self, record):
        return self.env["mail.message"].search([("model", "=", record._name), ("res_id", "=", record.id)])

    @contextmanager
    def assertUserError(self, regex=None):
        """assertRaises with the savepoint of Odoo's assertRaises (and an optional untranslated text)."""
        with self.assertRaises(UserError) as caught:
            yield
        if regex:
            self.assertRegex(str(caught.exception), regex)
