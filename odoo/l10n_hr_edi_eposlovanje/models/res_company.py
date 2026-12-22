import logging

from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from .eposlovanje_api import EPoslovanjeAPI

_logger = logging.getLogger(__name__)

# Settings that only administrators (Administration: Settings) may change.
# Technical fields (last synchronization) are written by everyday actions.
EPOSLOVANJE_SETTINGS = {
    "eposlovanje_enabled",
    "eposlovanje_environment",
    "eposlovanje_api_key",
    "eposlovanje_bookkeeping",
    "eposlovanje_embed_pdf",
}


class ResCompany(models.Model):
    _inherit = "res.company"

    eposlovanje_enabled = fields.Boolean(string="ePoslovanje Enabled", default=False)

    eposlovanje_environment = fields.Selection(
        selection=[("test", "Test"), ("production", "Production")],
        string="ePoslovanje Environment",
        default="test",
        required=True,
    )

    # Only administrators may read or change the API key.
    eposlovanje_api_key = fields.Char(
        string="ePoslovanje API Key",
        copy=False,
        groups="base.group_system",
    )

    eposlovanje_bookkeeping = fields.Selection(
        selection=[
            ("internal", "Internal (in Odoo)"),
            ("external", "External bookkeeping"),
        ],
        string="Bookkeeping",
        default="internal",
        required=True,
        help="Internal: every incoming eInvoice becomes a draft vendor bill and payments of "
        "fiscalized invoices are reported to the Tax Authority once a day (also manually with "
        "Report payment). External: an accounting service processes incoming invoices and "
        "reports payments and rejections; these actions are disabled in Odoo so nothing is "
        "reported twice.",
    )

    eposlovanje_embed_pdf = fields.Boolean(
        string="Embed invoice PDF in the eInvoice",
        default=True,
        help="The invoice PDF (the same report as for e-mail: set on the customer or the "
        "journal, otherwise the standard invoice) is embedded in the eInvoice, so the "
        "customer sees your layout.",
    )

    eposlovanje_last_incoming_sync = fields.Datetime(string="Last Incoming Sync", copy=False)
    eposlovanje_last_outgoing_sync = fields.Datetime(string="Last Outgoing Sync", copy=False)

    def write(self, vals):
        if EPOSLOVANJE_SETTINGS.intersection(vals) and not self.env.is_system():
            raise AccessError(self.env._("Only administrators can change the ePoslovanje settings."))
        return super().write(vals)

    def _eposlovanje_is_external(self):
        self.ensure_one()
        return self.eposlovanje_bookkeeping == "external"

    def _eposlovanje_f2_settings(self, api_client=None):
        """Automatic fiscalization in the ePoslovanje profile:
        {"outgoing": bool, "incoming": bool}, or None if it cannot be read."""
        self.ensure_one()
        try:
            data = (api_client or EPoslovanjeAPI(self)).get_f2_settings()
        except UserError as exc:
            _logger.info("ePoslovanje: fiscalization settings of %s not available: %s", self.display_name, exc)
            return None
        if not isinstance(data, dict):
            return None
        # Documented in PascalCase; accept camelCase as well.
        lowered = {key.lower(): value for key, value in data.items()}
        return {
            "outgoing": bool(lowered.get("automaticfiscalizeoutgoinginvoices")),
            "incoming": bool(lowered.get("automaticfiscalizeincominginvoices")),
        }
