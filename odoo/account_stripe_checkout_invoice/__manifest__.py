{
    "name": "Stripe Checkout Invoices",
    "version": "19.0.1.4.5",
    "category": "Accounting/Accounting",
    "summary": "Issue, register as paid and send an invoice for every one-time Stripe Checkout payment",
    "description": """
When a customer pays through Stripe Checkout in any application, Stripe notifies Odoo
(webhook). Odoo then, without the application knowing about Odoo:

* creates the customer (individual, or company when Stripe collected a tax ID),
* creates and confirms the invoice with the products linked to the Stripe prices,
  exactly for the amount paid (prices with taxes included, discounts),
* registers the payment in the payment journal of the Stripe payment provider,
* sends the invoice with the standard Send (e-mail, or the customer's eInvoicing method).

Works with any localization and fiscalization module, as the invoices are confirmed and
sent the standard way. With the Croatian Fiscalization 1.0 module (l10n_hr_cis) installed,
invoices to consumers also get the payment method actually used in Stripe (card, bank
transfer, other); it is not required.

Stripe is set up once, on the standard Stripe payment provider (keys, webhook signing
secret, test or live mode, payment journal); the Checkout events arrive at its standard
webhook URL. Events are stored once (signature checked, duplicates ignored) and processed
in the background; errors are shown with what to do. Several companies, each with its
own Stripe provider, share the webhook URL.
""",
    "author": "Kalamiri d.o.o.",
    "website": "https://kalamiri.hr",
    "maintainer": "Kalamiri d.o.o.",
    "support": "info@kalamiri.com",
    "images": ["static/description/banner.png"],
    "license": "AGPL-3",
    "depends": ["account", "account_payment", "payment_stripe"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "security/stripe_security.xml",
        "data/ir_cron.xml",
        "views/res_config_settings_views.xml",
        "views/stripe_event_views.xml",
        "views/product_template_views.xml",
    ],
    "installable": True,
    "application": False,
}
