import logging
from datetime import timedelta

from odoo import fields, models
from odoo.exceptions import UserError

from .eposlovanje_api import EPoslovanjeAPI

_logger = logging.getLogger(__name__)

# How long the AMS answer is trusted when preselecting the sending method.
# Sending itself always checks AMS again.
AMS_CACHE_HOURS = 24


class ResPartner(models.Model):
    _inherit = "res.partner"

    invoice_sending_method = fields.Selection(
        selection_add=[("eposlovanje", "by ePoslovanje")],
    )
    eposlovanje_ams_status = fields.Selection(
        selection=[("yes", "Registered"), ("no", "Not registered")],
        string="Receives eInvoices (AMS)",
        copy=False,
        readonly=True,
        help="Whether the company is registered for receiving eInvoices (AMS), "
        "as of the last check. Customers that are not registered are fiscalized "
        "without an eInvoice (IR) and receive the invoice by e-mail.",
    )
    eposlovanje_ams_checked_on = fields.Datetime(
        string="AMS Checked On", copy=False, readonly=True
    )

    def _eposlovanje_ams_published(self, company, refresh=False, raise_errors=False):
        """True/False if the commercial partner is (not) registered in AMS,
        None if unknown (no OIB with an unreachable API and no earlier answer)."""
        partner = self.commercial_partner_id
        oib = self.env["account.move"]._eposlovanje_oib(partner)
        if not oib or not partner.is_company:
            return False
        fresh = bool(
            partner.eposlovanje_ams_checked_on
            and partner.eposlovanje_ams_checked_on
            > fields.Datetime.now() - timedelta(hours=AMS_CACHE_HOURS)
        )
        if partner.eposlovanje_ams_status and fresh and not refresh:
            return partner.eposlovanje_ams_status == "yes"
        try:
            data = EPoslovanjeAPI(company).ams_check(oib, timeout=60 if raise_errors else 10)
        except UserError as exc:
            if raise_errors:
                raise
            _logger.info("ePoslovanje: AMS check for %s failed: %s", oib, exc)
            return (partner.eposlovanje_ams_status == "yes") if partner.eposlovanje_ams_status else None
        published = bool(isinstance(data, dict) and data.get("publishedOnAms"))
        partner.sudo().write({
            "eposlovanje_ams_status": "yes" if published else "no",
            "eposlovanje_ams_checked_on": fields.Datetime.now(),
        })
        return published

    def action_eposlovanje_business_units(self):
        """Show the eInvoice business units of this company (HR99 codes)."""
        self.ensure_one()
        _ = self.env._
        oib = self.env["account.move"]._eposlovanje_oib(self)
        if not oib:
            raise UserError(_("This contact has no valid Croatian OIB."))
        units = EPoslovanjeAPI(self.env.company).get_business_units(oib) or []
        # API returns a list (possibly nested) of {name, code}
        flat = []
        for item in units:
            flat.extend(item if isinstance(item, list) else [item])
        if flat:
            lines = "\n".join(f"{u.get('code')} - {u.get('name')}" for u in flat if isinstance(u, dict))
            message = _("Business units (enter the code in 'Business Unit Code'):\n%s", lines)
        else:
            message = _("This company has no business units; eInvoices are sent to its OIB.")
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": "ePoslovanje", "message": message, "type": "info", "sticky": True},
        }
