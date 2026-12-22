import json
from unittest.mock import patch

import requests
from freezegun import freeze_time
from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import file_open

from odoo.addons.l10n_hr_edi_eposlovanje.models.account_edi_xml_ubl_hr import oib_from_vat
from odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api import EPoslovanjeAPI, EPoslovanjeConnectionError

from .common import CUSTOMER_OIB, NS, OPERATOR_OIB, SUPPLIER_OIB, EPoslovanjeCommon

# The real transport (the tests patch EPoslovanjeAPI._request with the fake API).
REQUEST = EPoslovanjeAPI._request


def response(status, json_data=None, text=None):
    result = requests.Response()
    result.status_code = status
    if json_data is not None:
        result._content = json.dumps(json_data).encode()
    elif text is not None:
        result._content = text.encode()
    return result


@freeze_time("2026-10-22 08:30:05")
@tagged("post_install_l10n", "post_install", "-at_install")
class TestEPoslovanjeMisc(EPoslovanjeCommon):

    # ------------------------------------------------------------------
    # API client
    # ------------------------------------------------------------------
    def test_api_transport(self):
        client = EPoslovanjeAPI(self.company)
        self.assertEqual(client.base_url, "https://test.eposlovanje.hr")
        self.assertEqual(client.headers["Authorization"], "test-key-not-real")
        target = "odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api.requests.request"
        with patch(target, return_value=response(200, {"status": "OK"})) as mocked:
            self.assertEqual(REQUEST(client, "POST", "/api/v2/ams/check", payload={"a": 1}), {"status": "OK"})
        self.assertEqual(mocked.call_args.args, ("POST", "https://test.eposlovanje.hr/api/v2/ams/check"))
        self.assertEqual(mocked.call_args.kwargs["headers"]["Content-Type"], "application/json")
        # "Not found" of lookups is a 400 like other errors.
        with patch(target, return_value=response(400, text="Dokument nije pronaden")):
            self.assertIsNone(REQUEST(client, "GET", "/api/v2/document/statuslookup", missing_ok=True))
            with self.assertUserError("Dokument nije pronaden"):
                REQUEST(client, "GET", "/api/v2/document/statuslookup")
        # The signed SOAP answer of the Tax Authority is not shown to the user.
        error = {"message": "Greška pri fiskalizaciji, odgovor servisa Porezne uprave: '<?xml version=\"1.0\"?><s/>",
                 "errors": ["S004: Neispravan OIB"]}
        with patch(target, return_value=response(422, error)):
            with self.assertRaises(UserError) as caught:
                REQUEST(client, "POST", "/api/v2/ereporting/fiscalize/1", payload={})
        message = str(caught.exception)
        self.assertIn("(422)", message)
        self.assertIn("Greška pri fiskalizaciji\nS004: Neispravan OIB", message)
        self.assertNotIn("xml", message)
        self.assertNotIn("Porezne uprave", message)
        # No answer: the request may have arrived.
        for exception in (requests.Timeout("Read timed out."), requests.ConnectionError("Connection reset")):
            with patch(target, side_effect=exception), self.assertRaises(EPoslovanjeConnectionError):
                REQUEST(client, "POST", "/api/v2/document/send", payload={})
        with patch(target, side_effect=requests.TooManyRedirects("redirects")), self.assertRaises(UserError) as caught:
            REQUEST(client, "GET", "/api/v2/ping")
        self.assertNotIsInstance(caught.exception, EPoslovanjeConnectionError)

        self.company.sudo().eposlovanje_environment = "production"
        self.assertEqual(EPoslovanjeAPI(self.company).base_url, "https://eracun.eposlovanje.hr")
        self.company.sudo().eposlovanje_api_key = False
        with self.assertUserError():
            EPoslovanjeAPI(self.company)

    def test_oib_from_vat(self):
        for vat, oib in (
            ("HR12345678903", "12345678903"), ("12345678903", "12345678903"), ("hr 123.456.789-03", "12345678903"),
            ("IT12345678901", ""), ("BE0477472701", ""), ("HR1234", ""), (False, ""),
        ):
            self.assertEqual(oib_from_vat(vat), oib, vat)

    # ------------------------------------------------------------------
    # eInvoice XML (corrections of the standard)
    # ------------------------------------------------------------------
    def _xml(self, invoice):
        invoice.l10n_hr_edi_addendum_id = self.env["l10n_hr_edi.addendum"].create({
            "move_id": invoice.id,
            "invoice_sending_time": "2026-10-22 22:30:00",  # 00:30 on 23 October in Zagreb
            "fiscalization_number": self._fiscal_number(invoice),
        })
        xml, errors = self.env["account.edi.xml.ubl_hr"]._export_invoice(invoice)
        self.assertFalse(errors)
        return etree.fromstring(xml)

    def test_xml_issue_time_party_ids_and_units(self):
        self.customer.company_registry = "080123456"  # court registry (MBS), not a GLN
        self.customer.l10n_hr_business_unit_code = "PJ1"
        self.uom_unit.eposlovanje_unece_code = "xpk"
        tree = self._xml(self._invoice())
        self.assertEqual(tree.findtext("cbc:IssueDate", namespaces=NS), "2026-10-23")
        self.assertEqual(tree.findtext("cbc:IssueTime", namespaces=NS), "00:30:00")
        party = tree.find("cac:AccountingCustomerParty/cac:Party", namespaces=NS)
        endpoint = party.find("cbc:EndpointID", namespaces=NS)
        self.assertEqual((endpoint.text, endpoint.get("schemeID")), (CUSTOMER_OIB, "9934"))
        self.assertEqual(party.findtext("cac:PartyIdentification/cbc:ID", namespaces=NS), f"9934:{CUSTOMER_OIB}::HR99:PJ1")
        self.assertEqual(tree.find("cac:InvoiceLine/cbc:InvoicedQuantity", namespaces=NS).get("unitCode"), "XPK")

        # A real GLN (13 digits) stays as in the standard.
        self.customer.company_registry = "3858881234567"
        self.uom_unit.eposlovanje_unece_code = False
        tree = self._xml(self._invoice())
        endpoint = tree.find("cac:AccountingCustomerParty/cac:Party/cbc:EndpointID", namespaces=NS)
        self.assertEqual((endpoint.text, endpoint.get("schemeID")), ("3858881234567", "0088"))
        self.assertNotEqual(tree.find("cac:InvoiceLine/cbc:InvoicedQuantity", namespaces=NS).get("unitCode"), "XPK")

    # ------------------------------------------------------------------
    # Access rights
    # ------------------------------------------------------------------
    def _user(self, login, *groups):
        user = self.env["res.users"].create({
            "name": login.capitalize(), "login": login, "email": f"{login}@example.com",
            "company_id": self.company.id, "company_ids": [Command.set(self.company.ids)],
            "group_ids": [Command.set([self.env.ref(group).id for group in groups])],
        })
        user.partner_id.l10n_hr_personal_oib = OPERATOR_OIB
        return user

    def test_settings_only_for_administrators(self):
        invoicing = self._user("fakturist", "account.group_account_invoice")
        # Even a manager of the companies (Access Rights) who is not an administrator.
        manager = self._user("voditelj", "account.group_account_manager", "base.group_erp_manager")
        for user in (invoicing, manager):
            company = self.company.with_user(user)
            for field, value in (("eposlovanje_enabled", False), ("eposlovanje_bookkeeping", "external"),
                                 ("eposlovanje_embed_pdf", False), ("eposlovanje_api_key", "x")):
                with self.subTest(user=user.login, field=field), self.assertRaises(AccessError):
                    company.write({field: value})
            with self.assertRaises(AccessError):
                company.read(["eposlovanje_api_key"])
        admin = self._user("administrator", "account.group_account_manager", "base.group_system")
        self.company.with_user(admin).write({"eposlovanje_bookkeeping": "external", "eposlovanje_api_key": "new"})
        self.assertEqual(self.company.eposlovanje_bookkeeping, "external")
        self.assertEqual(self.company.sudo().eposlovanje_api_key, "new")

    def test_invoicing_user_works_with_eposlovanje(self):
        user = self._user("fakturist", "account.group_account_invoice")
        self.env = self.env(user=user, context=dict(self.env.context, allowed_company_ids=self.company.ids))
        invoice = self._invoice()
        self._send(invoice)
        self.assertEqual(invoice.eposlovanje_state, "sent")
        self.assertTrue(self._document(invoice))
        self.assertTrue(invoice.eposlovanje_archived)
        reported = self._invoice(partner=self.customer_ir)
        self._send(reported)
        self.assertEqual(reported.eposlovanje_state, "reported")
        # Synchronization (also the first one, which sets the technical timestamp of the company).
        with file_open("l10n_hr_edi/tests/flows/in_invoice.xml", "r") as file:
            data = self.api.add_document("incoming", "2/1/1", f"HR{SUPPLIER_OIB}", xml=file.read())
        Document = self.env["eposlovanje.document"]
        result = Document.action_sync_incoming()
        self.assertEqual(result["params"]["type"], "success")
        # The list is refreshed without a browser reload, which would remove the notification.
        self.assertEqual(result["params"]["next"]["tag"], "soft_reload")
        self.assertEqual(Document.action_sync_outgoing()["params"]["type"], "success")
        document = Document.search([("external_id", "=", data["id"]), ("direction", "=", "incoming")])
        document.action_create_vendor_bill()
        self.assertEqual(document.account_move_id.state, "draft")
        self.env["eposlovanje.reject.wizard"].create({"document_id": document.id, "reason": "Kriva cijena"}).action_reject()
        self.assertTrue(document.rejected)
        self.assertEqual(document.account_move_id.state, "cancel")
        # Payment report.
        self._pay(invoice, 125.0)
        invoice.action_eposlovanje_report_paid()
        self.assertEqual(invoice.l10n_hr_payment_reported_amount, 125.0)

    # ------------------------------------------------------------------
    # Settings, contacts
    # ------------------------------------------------------------------
    def test_test_connection(self):
        settings = self.env["res.config.settings"].sudo().create({})
        action = settings.action_eposlovanje_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(action["params"]["message"], "pong")
        # Automatic fiscalization off in ePoslovanje: explained, never changed by Odoo.
        self.api.f2settings["AutomaticFiscalizeIncomingInvoices"] = False
        action = settings.action_eposlovanje_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertTrue(action["params"]["sticky"])
        self.assertEqual([c[0] for c in self.api.calls], ["GET"] * 4)
        self.api.failures["ping"] = UserError("ePoslovanje (401): Unauthorized")
        with self.assertUserError("401"):
            settings.action_eposlovanje_test_connection()

    def test_business_units(self):
        action = self.customer.action_eposlovanje_business_units()
        self.assertIn("PJ1 - Poslovnica Split", action["params"]["message"])
        self.assertEqual(self.api.calls[-1][1], f"businessunits/{CUSTOMER_OIB}")
        with self.assertUserError():
            self.foreign.action_eposlovanje_business_units()
