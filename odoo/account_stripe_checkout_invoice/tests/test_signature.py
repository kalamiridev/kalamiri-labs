from odoo.tests import BaseCase, tagged

from odoo.addons.account_stripe_checkout_invoice.tools import stripe

SECRET = "whsec_abc"
PAYLOAD = b'{"id": "evt_1", "object": "event"}'
NOW = 1_800_000_000


@tagged("post_install", "-at_install")
class TestStripeTools(BaseCase):

    def test_valid_signature(self):
        header = stripe.sign(PAYLOAD, SECRET, timestamp=NOW)
        self.assertEqual(stripe.verify_signature(PAYLOAD, header, SECRET, now=NOW + 10), NOW)

    def test_invalid_signature(self):
        header = stripe.sign(PAYLOAD, "whsec_other", timestamp=NOW)
        with self.assertRaises(stripe.SignatureError):
            stripe.verify_signature(PAYLOAD, header, SECRET, now=NOW)
        # The payload was changed after signing.
        header = stripe.sign(PAYLOAD, SECRET, timestamp=NOW)
        with self.assertRaises(stripe.SignatureError):
            stripe.verify_signature(PAYLOAD + b" ", header, SECRET, now=NOW)

    def test_expired_signature(self):
        header = stripe.sign(PAYLOAD, SECRET, timestamp=NOW)
        with self.assertRaises(stripe.SignatureError):
            stripe.verify_signature(PAYLOAD, header, SECRET, now=NOW + 301)

    def test_missing_signature(self):
        for header in ("", "t=1800000000", "v1=abc", "t=abc,v1=abc"):
            with self.assertRaises(stripe.SignatureError):
                stripe.verify_signature(PAYLOAD, header, SECRET, now=NOW)

    def test_rotated_secret(self):
        """While a rotated secret is valid, Stripe signs with both secrets."""
        old = stripe.sign(PAYLOAD, "whsec_old", timestamp=NOW).split(",")[1]
        header = stripe.sign(PAYLOAD, SECRET, timestamp=NOW) + "," + old
        self.assertEqual(stripe.verify_signature(PAYLOAD, header, "whsec_old", now=NOW), NOW)
        self.assertEqual(stripe.verify_signature(PAYLOAD, header, SECRET, now=NOW), NOW)

    def test_key_mode(self):
        self.assertEqual(stripe.key_mode("rk_test_1"), "test")
        self.assertEqual(stripe.key_mode("sk_live_1"), "live")
        self.assertIsNone(stripe.key_mode("pk_live_1"))
        self.assertIsNone(stripe.key_mode(False))

    def test_amounts(self):
        self.assertEqual(stripe.to_amount(3900, "eur"), 39.0)
        self.assertEqual(stripe.to_amount(3900, "JPY"), 3900.0)
        self.assertEqual(stripe.to_amount(3900, "kwd"), 3.9)
        self.assertEqual(stripe.to_amount(500, "ugx"), 5.0)  # no decimals, but in hundredths in Stripe
        self.assertEqual(stripe.to_amount(None, "eur"), 0.0)
