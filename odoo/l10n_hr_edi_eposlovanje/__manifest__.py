{
    "name": "Croatia - ePoslovanje E-Invoicing (Fiscalization 2.0)",
    "version": "19.0.4.5.2",
    "category": "Accounting/Localizations/EDI",
    "summary": "Send and receive Croatian eInvoices, fiscalization and eReporting through ePoslovanje.hr",
    "description": """
Integration of the Croatian localization (l10n_hr_edi) with the ePoslovanje.hr
information intermediary (API v2):

* sending with the standard Send button: eInvoice for customers registered in AMS,
  fiscalization without eInvoice (IR) and e-mail for the others,
* invoice PDF (your own report) embedded in the eInvoice, fiscal data on the report,
* fiscalization status, payment reporting (eReporting > Paid), automatic or manual,
* internal or external bookkeeping,
* incoming eInvoices: synchronization, vendor bills, rejection,
* archive of the signed XML and PDF visualization (on the invoice and on every
  eInvoice document, also without an invoice in Odoo),
* UN/ECE units of measure, fixes for issue time and party identifiers.
""",
    "author": "Kalamiri d.o.o.",
    "website": "https://kalamiri.hr",
    "maintainer": "Kalamiri d.o.o.",
    "support": "info@kalamiri.com",
    "images": ["static/description/banner.png"],
    "license": "AGPL-3",
    "depends": [
        "account",
        "l10n_hr",
        "account_edi_ubl_cii",
        "l10n_hr_edi",
        "uom",
    ],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "security/eposlovanje_security.xml",
        "data/ir_cron.xml",
        "views/res_config_settings_views.xml",
        "views/eposlovanje_document_views.xml",
        "views/account_move_views.xml",
        "views/uom_uom_views.xml",
        "views/res_partner_views.xml",
        "views/eposlovanje_reject_wizard_views.xml",
        "views/report_invoice.xml",
    ],
    "installable": True,
    "application": False,
}
