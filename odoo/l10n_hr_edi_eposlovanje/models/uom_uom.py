from odoo import fields, models


class UomUom(models.Model):
    _inherit = "uom.uom"

    eposlovanje_unece_code = fields.Char(
        string="UN/ECE Code (eInvoice)",
        size=3,
        help="Unit of measure code for eInvoices (UN/ECE Rec 20), e.g. H87 = piece, "
        "XPK = package, LS = lump sum, MON = month, ANN = year, HUR = hour, DAY = day. "
        "If empty, the standard Odoo code is used (C62 for custom units).",
    )
