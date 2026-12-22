from odoo import models

FISCAL_DATA = {"fiscalization_number", "invoice_sending_time"}


class L10nHrEdiAddendum(models.Model):
    _inherit = "l10n_hr_edi.addendum"

    def write(self, vals):
        """The fiscal number and issue time of a sent or fiscalized invoice are final.
        l10n_hr_edi sets them again on every Send (e.g. an e-mail copy), which would
        change the issue time on the report and in the XML after the Tax Authority got it.
        Only this module may set them then (context eposlovanje_fiscal_data), with the
        values from ePoslovanje."""
        if not FISCAL_DATA.intersection(vals) or self.env.context.get("eposlovanje_fiscal_data"):
            return super().write(vals)
        locked = self.filtered(lambda a: a.move_id.eposlovanje_state in ("sent", "reported"))
        if not locked:
            return super().write(vals)
        other_vals = {k: v for k, v in vals.items() if k not in FISCAL_DATA}
        if other_vals:
            super(L10nHrEdiAddendum, locked).write(other_vals)
        rest = self - locked
        return super(L10nHrEdiAddendum, rest).write(vals) if rest else True
