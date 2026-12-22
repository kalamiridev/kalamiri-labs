"""Stripe webhook signatures and amounts, without the Stripe Python library."""
import hashlib
import hmac
import time
from decimal import Decimal

# Stripe rejects nothing older itself; the Stripe libraries use 5 minutes.
SIGNATURE_TOLERANCE = 300

# Currencies whose Stripe amounts are not in hundredths
# (https://docs.stripe.com/currencies#zero-decimal). ISK and UGX have no decimals, but
# Stripe keeps their amounts in hundredths.
ZERO_DECIMAL_CURRENCIES = {
    "BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "VND",
    "VUV", "XAF", "XOF", "XPF",
}
THREE_DECIMAL_CURRENCIES = {"BHD", "JOD", "KWD", "OMR", "TND"}


class SignatureError(Exception):
    """The Stripe-Signature header does not prove the payload comes from Stripe."""


def verify_signature(payload, header, secret, tolerance=SIGNATURE_TOLERANCE, now=None):
    """Check the Stripe-Signature header (https://docs.stripe.com/webhooks#verify-manually).

    :param bytes payload: raw request body
    :param str header: value of the Stripe-Signature header ("t=...,v1=...,v1=...")
    :param str secret: signing secret of the webhook endpoint (whsec_...)
    :return: the signed timestamp
    :raise SignatureError: missing, expired or invalid signature
    """
    timestamp = None
    signatures = []
    for item in (header or "").split(","):
        key, _sep, value = item.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            # Several v1 signatures while a rotated secret is still valid.
            signatures.append(value)
    if not timestamp or not timestamp.isdigit() or not signatures:
        raise SignatureError("missing timestamp or v1 signature")
    signed = timestamp.encode() + b"." + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(signature.isascii() and hmac.compare_digest(expected, signature) for signature in signatures):
        raise SignatureError("signature does not match")
    now = time.time() if now is None else now
    if abs(now - int(timestamp)) > tolerance:
        raise SignatureError("timestamp outside the tolerance")
    return int(timestamp)


def sign(payload, secret, timestamp=None):
    """Stripe-Signature header for a payload (tests and the Stripe CLI behave the same)."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    signature = hmac.new(secret.encode(), str(timestamp).encode() + b"." + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={signature}"


def key_mode(key):
    """'test' or 'live' for a secret or restricted API key, None if it is not one."""
    for prefix in ("sk_", "rk_"):
        for mode in ("test", "live"):
            if (key or "").startswith(f"{prefix}{mode}_"):
                return mode
    return None


def decimals(currency_code):
    code = (currency_code or "").upper()
    if code in ZERO_DECIMAL_CURRENCIES:
        return 0
    if code in THREE_DECIMAL_CURRENCIES:
        return 3
    return 2


def to_amount(minor, currency_code):
    """Stripe integer amount (smallest currency unit) to a float amount."""
    if minor is None:
        return 0.0
    return float(Decimal(int(minor)).scaleb(-decimals(currency_code)))
