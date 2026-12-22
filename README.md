# Kalamiri Labs

Open-source integrations, tools, experiments and technical projects by Kalamiri.

## Projects

### Integrations

#### FusionSolar MQTT

Docker service that reads Huawei FusionSolar plant data and publishes it to MQTT, with optional Home Assistant MQTT Discovery support.

[`integrations/fusionsolar-mqtt`](./integrations/fusionsolar-mqtt/)

#### HomeKit MQTT

Docker service that pairs with HomeKit accessories on the local network and bridges them to MQTT, in the format of Zigbee2MQTT, with optional Home Assistant MQTT Discovery support.

[`integrations/homekit-mqtt`](./integrations/homekit-mqtt/)

### Odoo modules

Modules for Odoo 19 (Community and Enterprise), mostly for Croatian companies. Each module has a README
in Croatian with setup and usage. License: AGPL-3.

**To install the modules**, use the released versions in
**[odoo-croatia](https://github.com/kalamiridev/odoo-croatia)** (branch `19.0`) or the
Odoo Apps Store ([ePoslovanje E-Invoicing](https://apps.odoo.com/apps/modules/19.0/l10n_hr_edi_eposlovanje),
[Stripe Checkout Invoices](https://apps.odoo.com/apps/modules/19.0/account_stripe_checkout_invoice),
[Public Price List for Consumers](https://apps.odoo.com/apps/modules/19.0/l10n_hr_price_list)). This folder is
where they are developed; release tools are in [`odoo/tools`](./odoo/tools/).

| Module | Description |
|---|---|
| [`account_stripe_checkout_invoice`](./odoo/account_stripe_checkout_invoice/) | Issue, register as paid and send an invoice for every one-time Stripe Checkout payment, with any localization |
| [`l10n_hr_edi_eposlovanje`](./odoo/l10n_hr_edi_eposlovanje/) | Croatian eInvoices, Fiscalization 2.0 and eReporting through the ePoslovanje.hr intermediary |
| [`l10n_hr_price_list`](./odoo/l10n_hr_price_list/) | Public price lists of goods and services for consumers (CSV, per premises, with the base price, NN 132/26), with an optional webhook |

## Licensing

Projects in this repository may use different open-source licenses.  
See the `LICENSE` file inside each project directory for the license that applies to that project.

## About Kalamiri

Kalamiri develops software, infrastructure, automation and systems integrations.

https://kalamiri.hr
