from odoo import fields, models

from odoo.addons.payment_stripe import utils as stripe_utils


class ResCompany(models.Model):
    _inherit = "res.company"

    # The Stripe keys, the webhook signing secret, the mode and the payment journal are on
    # the standard Stripe payment provider of the company. Only administrators may read or
    # change these settings.
    stripe_checkout_sale_journal_id = fields.Many2one(
        "account.journal",
        string="Stripe sales journal",
        domain="[('type', '=', 'sale'), ('company_id', '=', id)]",
        groups="base.group_system",
        help="Journal of the invoices for Stripe payments. Empty: the default sales journal "
        "of the company.",
    )
    stripe_checkout_user_id = fields.Many2one(
        "res.users",
        string="Invoices issued by",
        domain="[('share', '=', False), ('company_ids', 'in', id)]",
        groups="base.group_system",
        help="The invoices are created, confirmed and sent in the name of this user "
        "(salesperson, sender of the e-mail; operator where fiscalization needs one).",
    )

    def _stripe_checkout_provider(self):
        """The Stripe payment provider of the company (sudo), or an empty recordset."""
        self.ensure_one()
        return self.env["payment.provider"]._stripe_checkout_get_provider(self)

    def _stripe_checkout_setting_problems(self):
        """What is missing for invoicing Stripe payments (list of messages)."""
        self.ensure_one()
        _ = self.env._
        company = self.sudo()
        problems = []
        provider = company._stripe_checkout_provider()
        if not provider:
            problems.append(_("Company %s has no Stripe payment provider.", company.name))
        else:
            if provider.state not in ("enabled", "test"):
                problems.append(_("The Stripe payment provider is disabled: set it to Enabled or Test Mode."))
            if not stripe_utils.get_secret_key(provider):
                problems.append(_("Enter the Secret Key on the Stripe payment provider."))
            if not stripe_utils.get_webhook_secret(provider):
                problems.append(_("Enter the Webhook Signing Secret (whsec_...) on the Stripe payment provider."))
            if not provider.journal_id:
                problems.append(_("Set the Payment Journal on the Stripe payment provider."))
        user = company.stripe_checkout_user_id
        if not user:
            problems.append(_("Choose the user the invoices are issued by."))
        elif not user.active or company not in user.company_ids:
            problems.append(_(
                "The user %(user)s the invoices are issued by is archived or has no access to company %(company)s.",
                user=user.name, company=company.name))
        return problems
