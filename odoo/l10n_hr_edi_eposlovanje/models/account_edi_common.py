from odoo import models


class AccountEdiCommon(models.AbstractModel):
    _inherit = "account.edi.common"

    def _get_uom_unece_code(self, uom):
        code = (uom.eposlovanje_unece_code or "").strip().upper() if uom else ""
        if code:
            return code
        return super()._get_uom_unece_code(uom)
