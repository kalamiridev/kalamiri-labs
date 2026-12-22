from datetime import datetime

import pytz

from odoo import fields, models
from odoo.exceptions import UserError

from ..models.eposlovanje_api import EPoslovanjeAPI


class EPoslovanjeRejectWizard(models.TransientModel):
    _name = "eposlovanje.reject.wizard"
    _description = "Reject incoming eInvoice"

    document_id = fields.Many2one(
        "eposlovanje.document", string="eInvoice", required=True, readonly=True
    )
    rejection_type = fields.Selection(
        selection=[
            ("N", "N - Data mismatch not affecting tax calculation"),
            ("U", "U - Data mismatch affecting tax calculation"),
            ("O", "O - Other"),
        ],
        string="Rejection Type",
        required=True,
        default="N",
    )
    rejection_date = fields.Date(
        string="Rejection Date", required=True, default=fields.Date.context_today
    )
    reason = fields.Text(string="Reason", required=True)

    def action_reject(self):
        self.ensure_one()
        _ = self.env._
        document = self.document_id
        if document.direction != "incoming" or document.rejected:
            raise UserError(_("Only received eInvoices that were not rejected yet can be rejected."))
        if document.company_id._eposlovanje_is_external():
            raise UserError(_(
                "Rejections are handled by the external bookkeeping service "
                "(Settings > Accounting > ePoslovanje > Bookkeeping)."
            ))

        api_client = EPoslovanjeAPI(document.company_id)
        # 1. Process status (notifies the supplier's intermediary). If an earlier attempt set it
        #    and then failed at step 2, everything was rolled back here: do not set it twice.
        current = api_client.get_document_status(document.external_id) or {}
        if current.get("status") != 6:
            api_client.change_status(
                document.external_id, 6, datetime.now(pytz.timezone("Europe/Zagreb")).isoformat(), note=self.reason
            )
        document.write({
            "rejected": True,
            "rejection_type": self.rejection_type,
            "rejection_reason": self.reason,
        })
        # 2. eReporting > Rejected (Tax Authority); also refreshes the document
        document._report_rejection(api_client, self.rejection_date, self.rejection_type, self.reason)

        move = document.account_move_id
        if move:
            move.eposlovanje_state = "rejected"
            move.message_post(body=_(
                "eInvoice rejected and reported to the Tax Authority (type %(type)s): %(reason)s",
                type=self.rejection_type, reason=self.reason,
            ))
            if move.state == "draft":
                move.button_cancel()
        return {"type": "ir.actions.act_window_close"}
