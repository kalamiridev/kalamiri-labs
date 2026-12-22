from odoo import fields, models
from odoo.exceptions import UserError

from .eposlovanje_api import EPoslovanjeAPI


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    eposlovanje_enabled = fields.Boolean(related="company_id.eposlovanje_enabled", readonly=False)
    eposlovanje_environment = fields.Selection(
        related="company_id.eposlovanje_environment", readonly=False
    )
    eposlovanje_api_key = fields.Char(
        related="company_id.eposlovanje_api_key", readonly=False, groups="base.group_system"
    )
    eposlovanje_bookkeeping = fields.Selection(
        related="company_id.eposlovanje_bookkeeping", readonly=False
    )
    eposlovanje_embed_pdf = fields.Boolean(
        related="company_id.eposlovanje_embed_pdf", readonly=False
    )

    def _eposlovanje_notify(self, message, notif_type="success", sticky=False):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "ePoslovanje",
                "message": message,
                "type": notif_type,
                "sticky": sticky,
            },
        }

    def _eposlovanje_api(self):
        self.ensure_one()
        # Settings are saved by the button click before the action runs.
        return EPoslovanjeAPI(self.company_id)

    def action_eposlovanje_test_connection(self):
        _ = self.env._
        api_client = self._eposlovanje_api()
        data = api_client.ping()
        if not isinstance(data, dict) or data.get("status") != "OK":
            raise UserError(_("ePoslovanje returned an unexpected response: %s", data))
        message = data.get("message") or _("Connection successful.")
        # The only place that explains automatic fiscalization; Odoo never changes it in ePoslovanje.
        settings = self.company_id._eposlovanje_f2_settings(api_client)
        if settings and not (settings["outgoing"] and settings["incoming"]):
            return self._eposlovanje_notify(message + "\n" + _(
                "Automatic fiscalization in ePoslovanje is off (outgoing: %(out)s, incoming: %(inc)s). "
                "Odoo then requests the fiscalization itself at synchronization, outgoing eInvoices "
                "only once they are delivered. To have every eInvoice fiscalized right away, log in "
                "to ePoslovanje.hr, turn on automatic fiscalization of outgoing and incoming invoices "
                "in the settings of your account, then click Test connection again.",
                out=_("on") if settings["outgoing"] else _("off"),
                inc=_("on") if settings["incoming"] else _("off"),
            ), "warning", sticky=True)
        return self._eposlovanje_notify(message)
