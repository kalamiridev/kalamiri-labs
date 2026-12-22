from odoo import models

from ..models.account_move_send import METHOD


class AccountMoveSendWizard(models.TransientModel):
    _inherit = "account.move.send.wizard"

    def _compute_sending_method_checkboxes(self):
        # ePoslovanje is offered only where it can be used (a company with a Croatian OIB,
        # not sent yet): not for consumers (Fiscalization 1.0) or foreign customers.
        super()._compute_sending_method_checkboxes()
        for wizard in self:
            checkboxes = wizard.sending_method_checkboxes or {}
            if METHOD in checkboxes and not wizard.move_id._eposlovanje_is_applicable():
                wizard.sending_method_checkboxes = {key: val for key, val in checkboxes.items() if key != METHOD}
