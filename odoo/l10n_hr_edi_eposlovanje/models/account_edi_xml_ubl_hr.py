import re

import pytz

from odoo import models


def _is_gln(value):
    """A GLN (scheme 0088) has exactly 13 digits."""
    return bool(value) and bool(re.fullmatch(r"\d{13}", value.strip()))


def oib_from_vat(vat):
    """'HR12345678901' or '12345678901' -> '12345678901', otherwise '' (also for
    foreign VAT numbers with 11 digits, e.g. 'IT12345678901')."""
    vat = re.sub(r"[\s.\-]", "", vat or "").upper()
    if vat.startswith("HR"):
        vat = vat[2:]
    return vat if re.fullmatch(r"\d{11}", vat) else ""


class AccountEdiXmlUblHr(models.AbstractModel):
    _inherit = "account.edi.xml.ubl_hr"

    def _eposlovanje_use_oib_instead_of_registry(self, commercial_partner):
        """The standard l10n_hr_edi sends any value of "Company Registry" as a
        GLN (0088). In Croatia this field usually holds the court registry
        number (MBS), which is not a GLN and is rejected by intermediaries.
        If the value is not a GLN (13 digits), use the OIB (9934) instead.
        """
        return bool(
            not commercial_partner.l10n_hr_personal_oib
            and commercial_partner.company_registry
            and not _is_gln(commercial_partner.company_registry)
            and oib_from_vat(commercial_partner.vat)
        )

    def _ubl_add_party_endpoint_id_node(self, vals):
        super()._ubl_add_party_endpoint_id_node(vals)
        commercial_partner = vals["party_vals"]["partner"].commercial_partner_id
        if self._eposlovanje_use_oib_instead_of_registry(commercial_partner):
            vals["party_node"]["cbc:EndpointID"]["_text"] = oib_from_vat(commercial_partner.vat)
            vals["party_node"]["cbc:EndpointID"]["schemeID"] = "9934"

    def _ubl_add_party_identification_nodes(self, vals):
        super()._ubl_add_party_identification_nodes(vals)
        commercial_partner = vals["party_vals"]["partner"].commercial_partner_id
        if self._eposlovanje_use_oib_instead_of_registry(commercial_partner):
            bu_code = ""
            if commercial_partner.l10n_hr_business_unit_code:
                bu_code = "::HR99:" + commercial_partner.l10n_hr_business_unit_code
            vals["party_node"]["cac:PartyIdentification"] = [{
                "cbc:ID": {
                    "_text": "9934:" + oib_from_vat(commercial_partner.vat) + bu_code,
                    "schemeID": None,
                },
            }]

    def _ubl_add_issue_date_node(self, vals):
        """The standard l10n_hr_edi writes the issue time in UTC, so the time
        on the eInvoice is off by 1-2 hours. HR-BR-2 requires hh:mm:ss
        (without time zone), so write local date and time (Europe/Zagreb).
        """
        super()._ubl_add_issue_date_node(vals)
        invoice = vals.get("invoice")
        if not invoice or not invoice.l10n_hr_invoice_sending_time:
            return

        local = pytz.utc.localize(invoice.l10n_hr_invoice_sending_time).astimezone(
            pytz.timezone("Europe/Zagreb")
        )
        vals["document_node"]["cbc:IssueDate"]["_text"] = local.strftime("%Y-%m-%d")
        vals["document_node"]["cbc:IssueTime"]["_text"] = local.strftime("%H:%M:%S")

    def _ubl_add_billing_reference_nodes(self, vals):
        """The standard l10n_hr_edi writes the credit note's own reference
        ("Reversal of: ...") as the number of the previous invoice. HR-BR-6 /
        BT-25 require the number of the original invoice, i.e. its fiscal
        number - the same value as cbc:ID in the original eInvoice.
        """
        super()._ubl_add_billing_reference_nodes(vals)
        invoice = vals.get("invoice")
        if not invoice or "refund" not in invoice.move_type or not invoice.reversed_entry_id:
            return
        original = invoice.reversed_entry_id
        vals["document_node"]["cac:BillingReference"] = [{
            "cac:InvoiceDocumentReference": {
                "cbc:ID": {"_text": original.l10n_hr_fiscalization_number or original.name},
                "cbc:IssueDate": {"_text": original.invoice_date},
            },
        }]
