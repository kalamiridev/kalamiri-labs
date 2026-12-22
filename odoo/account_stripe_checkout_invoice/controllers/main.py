import json

from odoo import http
from odoo.http import request

from odoo.addons.payment_stripe.controllers.main import StripeController

from ..models.stripe_event import HANDLED_EVENTS, URL_CHECK_EVENT


class StripeCheckoutController(StripeController):

    @http.route()
    def stripe_webhook(self):
        """The standard Stripe webhook also receives the Checkout events. They are stored
        and answered at once: the invoice is made in the background, so an error in Odoo
        never makes Stripe wait or send the event again. Other events: standard handling."""
        payload = request.httprequest.get_data()
        try:
            event_type = json.loads(payload).get("type")
        except (ValueError, AttributeError):
            event_type = None
        if event_type not in HANDLED_EVENTS + (URL_CHECK_EVENT,):
            return super().stripe_webhook()
        header = request.httprequest.headers.get("Stripe-Signature", "")
        events = request.env["stripe.event"].sudo()
        provider = events._stripe_provider_for_signature(payload, header)
        if not provider:
            return request.make_json_response({"error": "invalid signature"}, status=400)
        if event_type != URL_CHECK_EVENT:
            events._stripe_receive(provider.company_id, payload)
        return request.make_json_response({"received": True})
