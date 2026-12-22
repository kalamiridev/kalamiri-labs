from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    stripe_id = fields.Char(
        string="Stripe ID",
        copy=False,
        index="btree_not_null",
        help="Stripe Price ID (price_...) or Product ID (prod_...) of this product. Invoices of "
        "Stripe Checkout payments get this product. A Product ID covers all prices of the product "
        "in Stripe (prices cannot be changed in Stripe: a new price gets a new ID).",
    )

    @api.constrains("stripe_id", "company_id")
    def _check_stripe_id(self):
        _ = self.env._
        for template in self.filtered("stripe_id"):
            if not template.stripe_id.startswith(("price_", "prod_")):
                raise ValidationError(_(
                    "The Stripe ID of %s must be a Price ID (price_...) or a Product ID (prod_...).",
                    template.display_name))
            domain = [("id", "!=", template.id), ("stripe_id", "=", template.stripe_id)]
            if template.company_id:
                domain.append(("company_id", "in", [template.company_id.id, False]))
            other = self.sudo().with_context(active_test=False).search(domain, limit=1)
            if other:
                raise ValidationError(_(
                    "The Stripe ID %(stripe_id)s is already on product %(product)s.",
                    stripe_id=template.stripe_id, product=other.display_name))
