"""Neutral demo data for the Apps Store screenshots of account_stripe_checkout_invoice (never a real company).

In a throwaway database with account_stripe_checkout_invoice and l10n_hr installed:

    SHOTS_PASSWORD=... odoo shell -d shots < demo_stripe_checkout.py

The Stripe API is replaced by a fake one: nothing is sent anywhere. Then serve the database alone
(e.g. --http-port=8070 --max-cron-threads=0), log in as admin with SHOTS_PASSWORD and run
screenshots.py; drop the database afterwards.
"""
import datetime
import json
import os
from unittest.mock import patch

from odoo import Command

hr = env.ref("base.hr")
eur = env.ref("base.EUR")
eur.active = True
company = env.company
company.write({
    "name": "Example Software d.o.o.", "street": "Example Street 1", "zip": "10000", "city": "Zagreb",
    "country_id": hr.id, "email": "info@example.com", "vat": "HR12345678903",
})
env["account.chart.template"].try_loading("hr", company, install_demo=False)
company.currency_id = eur
company.external_report_layout_id = env.ref("web.external_layout_standard")
admin = env.ref("base.user_admin")
admin.write({"name": "Ana Example", "tz": "Europe/Zagreb", "password": os.environ["SHOTS_PASSWORD"]})
admin.partner_id.email = "ana@example.com"
env = env(user=admin, su=True)
company = env.company
env["ir.config_parameter"].set_param("web.base.url", "https://odoo.example.com")
env["ir.config_parameter"].set_param("web.base.url.freeze", "True")

base_tax = env["account.chart.template"].with_company(company).ref("VAT_S_IN_ROC_25")
tax = base_tax.copy({"name": "VAT 25% (included)", "price_include_override": "tax_included"})
licence, seats = env["product.product"].create([
    {"name": "Planner Pro, annual licence", "type": "service", "list_price": 49.0,
     "taxes_id": [Command.set(tax.ids)], "stripe_id": "prod_PlannerPro"},
    {"name": "Planner Pro, extra seat", "type": "service", "list_price": 12.0,
     "taxes_id": [Command.set(tax.ids)], "stripe_id": "prod_ExtraSeat"},
])
journal = env["account.journal"].create({"name": "Stripe", "code": "STRP", "type": "bank", "company_id": company.id})
provider = env["payment.provider"].search([("code", "=", "stripe"), ("company_id", "=", company.id)], limit=1)
provider.write({
    "stripe_publishable_key": "example-key-not-real", "stripe_secret_key": "example-key-not-real",
    "stripe_webhook_secret": "example-secret-not-real", "state": "enabled",
})
provider.journal_id = journal
company.stripe_checkout_user_id = admin

now = datetime.datetime.now(datetime.timezone.utc)
sessions, items = {}, {}


def request(self, method, endpoint, **kwargs):
    session_id = endpoint.split("/")[2]
    if endpoint.endswith("/line_items"):
        return {"object": "list", "data": items[session_id], "has_more": False}
    return sessions[session_id]


def item(product, quantity, unit, discount=0):
    subtotal = quantity * unit
    return {"description": product, "quantity": quantity, "amount_subtotal": subtotal, "amount_discount": discount,
            "amount_total": subtotal - discount, "price": {"id": f"price_{product}", "product": f"prod_{product}"}}


def pay(number, minutes_ago, name, email, lines, country="HR", tax_id=None, mode="payment"):
    """A payment of the demo shop and its event."""
    paid_at = now - datetime.timedelta(minutes=minutes_ago)
    session_id = f"cs_live_example{number:04d}"
    items[session_id] = lines
    session = sessions[session_id] = {
        "id": session_id, "object": "checkout.session", "mode": mode, "payment_status": "paid", "currency": "eur",
        "amount_total": sum(line["amount_total"] for line in lines), "locale": "en",
        "created": int(paid_at.timestamp()), "client_reference_id": f"user-{1040 + number}",
        "customer_details": {
            "email": email, "name": name, "phone": None,
            "address": {"country": country, "line1": f"Sample Street {number}", "city": "Sampletown", "postal_code": "10000"},
            "tax_ids": [{"type": "eu_vat", "value": tax_id}] if tax_id else [],
        },
        "payment_intent": {"id": f"pi_example{number:04d}", "latest_charge": {
            "id": "ch_example", "created": int(paid_at.timestamp()), "payment_method_details": {"type": "card"}}},
    }
    payload = {
        "id": f"evt_example{number:04d}", "object": "event", "type": "checkout.session.completed", "livemode": True,
        "created": int(paid_at.timestamp()),
        "data": {"object": dict(session, payment_intent=session["payment_intent"]["id"])},
    }
    Event = env["stripe.event"]
    Event._stripe_receive(company, json.dumps(payload).encode())
    event = Event.search([("name", "=", payload["id"])])
    event._stripe_process()
    env.cr.commit()
    env.cr.execute("UPDATE stripe_event SET create_date = %s WHERE id = %s", [paid_at.replace(tzinfo=None), event.id])
    env.cr.commit()
    env.invalidate_all()
    print("EVENT", event.id, event.state, event.invoice_id.id, event.invoice_id.name, event.invoice_id.amount_total,
          event.invoice_id.payment_state, event.message or "")
    return event


with patch.object(env.registry["payment.provider"], "_send_api_request", request):
    pay(1, 190, "Marta Sample", "marta@example.com", [item("PlannerPro", 1, 4900)])
    pay(2, 165, "Sample Studio Ltd", "office@studio.example", [item("PlannerPro", 1, 4900), item("ExtraSeat", 3, 1200)],
        tax_id="HR69114397826")
    pay(3, 120, "Ivan Sample", "ivan@example.com", [item("PlannerPro", 1, 4900, 490)])
    pay(4, 80, "Lena Muster", "lena@example.com", [item("PlannerPro", 1, 4900)], country="DE")
    pay(5, 45, "Petra Sample", "petra@example.com", [item("TeamTraining", 1, 15000)])
    pay(6, 20, "Luka Sample", "luka@example.com", [item("PlannerPro", 1, 900)], mode="subscription")

print("IDS action", env.ref("account_stripe_checkout_invoice.action_stripe_event").id, "product", licence.product_tmpl_id.id)
