"""19.0.1.4.0: Stripe is set up on the standard Stripe payment provider (payment_stripe).

For each company with the old settings, what its Stripe payment provider does not have yet
is copied there: API key -> Secret Key, webhook signing secret -> Webhook Signing Secret,
payment journal -> Payment Journal. No provider is created and its state is not changed:
the administrator enables it after entering the publishable key (and the full secret key
when the old key was a restricted one). The old columns are dropped by Odoo at the end of
the update (removed fields), so this runs before.
"""
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

OLD_COLUMNS = ("stripe_checkout_api_key", "stripe_checkout_webhook_secret", "stripe_checkout_payment_journal_id")


def migrate(cr, version):
    if not version:
        return
    if not all(column_exists(cr, "res_company", column) for column in OLD_COLUMNS):
        _logger.info("account_stripe_checkout_invoice: no old Stripe settings, nothing to migrate")
        return
    cr.execute("""
        SELECT id, name, stripe_checkout_api_key, stripe_checkout_webhook_secret, stripe_checkout_payment_journal_id
          FROM res_company
         WHERE stripe_checkout_api_key IS NOT NULL
            OR stripe_checkout_webhook_secret IS NOT NULL
            OR stripe_checkout_payment_journal_id IS NOT NULL
         ORDER BY id
    """)
    rows = cr.fetchall()
    if not rows:
        _logger.info("account_stripe_checkout_invoice: no company had Stripe settings")
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    for company_id, company_name, api_key, webhook_secret, journal_id in rows:
        company = env["res.company"].browse(company_id)
        provider = env["payment.provider"]._stripe_checkout_get_provider(company)
        if not provider:
            _logger.warning(
                "account_stripe_checkout_invoice: company %s (%s) has no Stripe payment provider: "
                "settings not copied, enter them on its Stripe provider", company_id, company_name)
            continue
        vals, copied, kept = {}, [], []
        if api_key:
            if provider.stripe_secret_key:
                kept.append("Secret Key")
            else:
                vals["stripe_secret_key"] = api_key
                copied.append("Secret Key (restricted key rk_: replace it with the secret key sk_ before "
                              "enabling online payments)" if api_key.startswith("rk_") else "Secret Key")
        if webhook_secret:
            if provider.stripe_webhook_secret:
                kept.append("Webhook Signing Secret")
            else:
                vals["stripe_webhook_secret"] = webhook_secret
                copied.append("Webhook Signing Secret")
        journal = env["account.journal"].browse(journal_id).exists() if journal_id else None
        if journal:
            if provider.journal_id:
                kept.append(f"Payment Journal ({provider.journal_id.name})")
            else:
                vals["journal_id"] = journal.id  # not a column: the method line of the journal
                copied.append(f"Payment Journal ({journal.name})")
        if vals:
            provider.write(vals)
            provider.invalidate_recordset(["journal_id"])
            if journal and "journal_id" in vals and provider.journal_id != journal:
                copied[-1] += " NOT SET (no Stripe payment method in Accounting: set it on the provider)"
        _logger.info(
            "account_stripe_checkout_invoice: company %s (%s), Stripe provider %s (state %s): copied %s; "
            "kept the provider's %s",
            company_id, company_name, provider.id, provider.state,
            ", ".join(copied) or "nothing", ", ".join(kept) or "nothing")
