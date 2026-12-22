"""Neutral demo data for the Apps Store screenshots of l10n_hr_edi_eposlovanje (never a real company).

In a throwaway database with l10n_hr_edi_eposlovanje installed:

    SHOTS_PASSWORD=... odoo shell -d shots < demo_eposlovanje.py

ePoslovanje is replaced by the fake API of the module's tests: nothing is sent anywhere. Then serve the
database alone (e.g. --http-port=8070 --max-cron-threads=0), log in as admin with SHOTS_PASSWORD and run
screenshots.py; drop the database afterwards.
"""
import datetime
import os
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_hr_edi_eposlovanje.models.eposlovanje_api import EPoslovanjeAPI
from odoo.addons.l10n_hr_edi_eposlovanje.tests import common as fake

STATUS = {3: "Poslan", 4: "Isporučen", 5: "Odobren"}
REQUEST = {1: "Evidencija izlaznog računa", 2: "Evidencija ulaznog računa",
           3: "Evidencija računa za koji nije izdan eRačun", 4: "Evidencija naplate računa"}


def oib(ten_digits):
    """OIB with a valid check digit (ISO 7064, MOD 11,10)."""
    rest = 10
    for digit in ten_digits:
        rest = (rest + int(digit)) % 10 or 10
        rest = rest * 2 % 11
    return ten_digits + str((11 - rest) % 10)


hr = env.ref("base.hr")
eur = env.ref("base.EUR")
eur.active = True
company = env.company
fake.COMPANY_OIB = oib("1234567890")
company.write({
    "name": "Primjer d.o.o.", "street": "Trg primjera 1", "zip": "10000", "city": "Zagreb",
    "country_id": hr.id, "email": "info@primjer.example", "vat": f"HR{fake.COMPANY_OIB}",
})
env["account.chart.template"].try_loading("hr", company, install_demo=False)
company.currency_id = eur
company.external_report_layout_id = env.ref("web.external_layout_standard")  # otherwise Send asks for it
env.ref("base.user_admin").write({"name": "Ana Primjer", "tz": "Europe/Zagreb", "password": os.environ["SHOTS_PASSWORD"]})
env.ref("base.user_admin").partner_id.write({"l10n_hr_personal_oib": oib("0123456789"), "email": "ana@primjer.example"})
env = env(user=env.ref("base.user_admin"), su=True)  # the operator on the invoices, not OdooBot
company = env.company
env["ir.config_parameter"].set_param("web.base.url", "https://odoo.example.com")
env["ir.config_parameter"].set_param("web.base.url.freeze", "True")
company.write({
    "eposlovanje_enabled": True, "eposlovanje_api_key": "example-key-not-real",
    "eposlovanje_environment": "production", "eposlovanje_bookkeeping": "internal",
})
journal = env["account.journal"].search([("type", "=", "sale"), ("company_id", "=", company.id)], limit=1)
journal.write({
    "l10n_hr_business_premises_label": "P1", "l10n_hr_issuing_device_label": "1",
    "l10n_hr_business_premises_label_refund": "P1", "l10n_hr_issuing_device_label_refund": "1",
})
bank = env["account.journal"].search([("type", "=", "bank"), ("company_id", "=", company.id)], limit=1)
tax = env["account.chart.template"].with_company(company).ref("VAT_S_IN_ROC_25")
kpd = env["l10n_hr.kpd.category"].search([("name", "=like", "62.%")], limit=1)
product = env["product.product"].create({
    "name": "Održavanje sustava", "type": "service", "list_price": 100.0,
    "taxes_id": [Command.set(tax.ids)], "l10n_hr_kpd_category_id": kpd.id,
})


def partner(name, digits, street):
    return env["res.partner"].create({
        "name": name, "is_company": True, "vat": f"HR{oib(digits)}", "street": street, "zip": "10000",
        "city": "Zagreb", "country_id": hr.id, "email": "racuni@kupac.example", "lang": "en_US",
    })


customer = partner("Kupac d.o.o.", "4444444444", "Ulica kupca 4")
second = partner("Drugi kupac d.o.o.", "5555555555", "Ulica kupca 5")
craftsman = partner("Obrt Primjerak", "6666666666", "Ulica obrta 6")

api = fake.FakeEPoslovanje()
api.ams = {oib("4444444444"): True, oib("5555555555"): True}


def invoice(customer, day, price, quantity=1):
    move = env["account.move"].create({
        "move_type": "out_invoice", "partner_id": customer.id, "journal_id": journal.id,
        "invoice_date": datetime.date(2026, 12, day), "invoice_date_due": datetime.date(2026, 12, day) + datetime.timedelta(days=15),
        "invoice_line_ids": [Command.create({"product_id": product.id, "quantity": quantity, "price_unit": price})],
    })
    move.action_post()
    return move


def tidy(document, status, day, amount, supplier=None, customer=None):
    """The answers of ePoslovanje as they look in reality (texts of its API)."""
    issued = f"2026-12-{day:02d}T09:14:0{day % 10}"
    document.update(status=status, amount=amount, issuedOn=issued, insertedOn=issued, modifiedOn=issued)
    document["statusHistory"] = [
        {"status": number, "statusText": STATUS[number], "createdOn": issued, "note": None}
        for number in STATUS if number <= status
    ]
    document["supplierPartyName"] = supplier or company.name
    document["customerPartyName"] = customer or company.name
    for request in document["eReportingRequests"]:
        request.update(description=REQUEST[request["type"]], createdOn=issued)


def bill_xml(number, supplier, digits, street, day, name, net):
    vat = net * 0.25
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
 xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
 xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
<cbc:CustomizationID>urn:cen.eu:en16931:2017#compliant#urn:mfin.gov.hr:cius-2025:1.0#conformant#urn:mfin.gov.hr:ext-2025:1.0</cbc:CustomizationID>
<cbc:ProfileID>P1</cbc:ProfileID><cbc:ID>{number}</cbc:ID>
<cbc:IssueDate>2026-12-{day:02d}</cbc:IssueDate><cbc:IssueTime>09:14:00</cbc:IssueTime><cbc:DueDate>2026-12-{day + 10}</cbc:DueDate>
<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode><cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
<cac:AccountingSupplierParty><cac:Party><cbc:EndpointID schemeID="9934">{oib(digits)}</cbc:EndpointID>
<cac:PartyName><cbc:Name>{supplier}</cbc:Name></cac:PartyName>
<cac:PostalAddress><cbc:StreetName>{street}</cbc:StreetName><cbc:CityName>Zagreb</cbc:CityName><cbc:PostalZone>10000</cbc:PostalZone><cac:Country><cbc:IdentificationCode>HR</cbc:IdentificationCode></cac:Country></cac:PostalAddress>
<cac:PartyTaxScheme><cbc:CompanyID>HR{oib(digits)}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>
<cac:PartyLegalEntity><cbc:RegistrationName>{supplier}</cbc:RegistrationName><cbc:CompanyID>{oib(digits)}</cbc:CompanyID></cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
<cac:AccountingCustomerParty><cac:Party><cbc:EndpointID schemeID="9934">{fake.COMPANY_OIB}</cbc:EndpointID>
<cac:PartyName><cbc:Name>{company.name}</cbc:Name></cac:PartyName>
<cac:PartyTaxScheme><cbc:CompanyID>HR{fake.COMPANY_OIB}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme></cac:Party></cac:AccountingCustomerParty>
<cac:TaxTotal><cbc:TaxAmount currencyID="EUR">{vat:.2f}</cbc:TaxAmount><cac:TaxSubtotal><cbc:TaxableAmount currencyID="EUR">{net:.2f}</cbc:TaxableAmount><cbc:TaxAmount currencyID="EUR">{vat:.2f}</cbc:TaxAmount><cac:TaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>25.0</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>
<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="EUR">{net:.2f}</cbc:LineExtensionAmount><cbc:TaxExclusiveAmount currencyID="EUR">{net:.2f}</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount currencyID="EUR">{net + vat:.2f}</cbc:TaxInclusiveAmount><cbc:PayableAmount currencyID="EUR">{net + vat:.2f}</cbc:PayableAmount></cac:LegalMonetaryTotal>
<cac:InvoiceLine><cbc:ID>1</cbc:ID><cbc:InvoicedQuantity unitCode="H87">1</cbc:InvoicedQuantity><cbc:LineExtensionAmount currencyID="EUR">{net:.2f}</cbc:LineExtensionAmount>
<cac:Item><cbc:Name>{name}</cbc:Name><cac:ClassifiedTaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>25.0</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>
<cac:Price><cbc:PriceAmount currencyID="EUR">{net:.2f}</cbc:PriceAmount></cac:Price></cac:InvoiceLine></Invoice>"""


SUPPLIERS = [
    ("118/PP1/1", "Dobavljač d.o.o.", "7777777777", "Ulica dobavljača 7", 9, "Uredski materijal", 64.0, 5),
    ("2045/1/1", "Primjer telekom d.o.o.", "8888888888", "Ulica mreže 8", 14, "Internetska veza, prosinac", 32.0, 4),
    ("77/V1/2", "Primjer oprema d.o.o.", "9999999999", "Ulica opreme 9", 18, "Mrežni preklopnik", 180.0, 4),
]

with patch.object(EPoslovanjeAPI, "_request", autospec=True, side_effect=api.request):
    Document = env["eposlovanje.document"]
    Send = env["account.move.send"]
    Document._sync_direction("incoming")  # the first synchronization makes no vendor bills
    shown = invoice(customer, 3, 100.0, 4)
    others = [(shown, 3, 5), (invoice(second, 10, 120.0, 2), 10, 4), (invoice(customer, 17, 100.0, 4), 17, 4)]
    for move, day, status in others:
        Send._generate_and_send_invoices(move)
        tidy(api.outgoing[move.eposlovanje_external_id], status, day, move.amount_total, customer=move.partner_id.name)
    Document._sync_direction("outgoing")
    for move, day, _status in others:  # issued on their own days, not all at the time of this script
        move.l10n_hr_edi_addendum_id.with_context(eposlovanje_fiscal_data=True).invoice_sending_time = (
            datetime.datetime(2026, 12, day, 8, 14))
    # Paid and reported to the Tax Authority.
    env["account.payment.register"].with_context(active_model="account.move", active_ids=shown.ids).create({
        "journal_id": bank.id, "payment_date": datetime.date(2026, 12, 15),
    })._create_payments()
    shown.invalidate_recordset()
    print("paid", shown.payment_state, shown._eposlovanje_paid_amount())
    if shown._eposlovanje_paid_amount():
        shown.action_eposlovanje_report_paid()
        request = api.outgoing[shown.eposlovanje_external_id]["eReportingRequests"][-1]
        request.update(success=True, description=REQUEST[4], createdOn="2026-12-15T10:02:11")
        api.outgoing[shown.eposlovanje_external_id]["modifiedOn"] = fake.local_now()
    for number, name, digits, street, day, item, net, status in SUPPLIERS:
        document = api.add_document("incoming", number, f"HR{oib(digits)}",
                                    requests=[api._request_values(2, True)],
                                    xml=bill_xml(number, name, digits, street, day, item, net))
        tidy(document, status, day, net * 1.25, supplier=name)
    company.write({"eposlovanje_last_incoming_sync": False, "eposlovanje_last_outgoing_sync": False})
    # Not the first synchronization: every new eInvoice becomes a draft vendor bill.
    company.eposlovanje_last_incoming_sync = datetime.datetime(2026, 12, 1)
    Document._sync_direction("incoming")
    Document._sync_direction("outgoing")
    # Confirmed, not sent yet: for the picture of the Send wizard. The AMS answer stays valid for a day.
    draft = invoice(second, 22, 120.0, 3)
    second._eposlovanje_ams_published(company, refresh=True)

env.cr.commit()
for document in Document.search([]):
    print("DOC", document.direction, document.document_id, document.amount, document.status_text, document.fiscalized,
          document.ereporting_status, document.account_move_id.name, document.account_move_id.amount_total)
print("IDS shown", shown.id, "unsent", draft.id, draft.name,
      "incoming", env.ref("l10n_hr_edi_eposlovanje.action_eposlovanje_incoming").id,
      "outgoing", env.ref("l10n_hr_edi_eposlovanje.action_eposlovanje_outgoing").id)
