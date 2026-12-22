import logging
import re

import requests

from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

PRODUCTION_URL = "https://eracun.eposlovanje.hr"
TEST_URL = "https://test.eposlovanje.hr"
DEFAULT_SOFTWARE_ID = "Odoo-l10n_hr_edi_eposlovanje"
# Official rejection codes -> ePoslovanje API integers
REJECTION_TYPES = {"N": 1, "U": 2, "O": 3}


class EPoslovanjeConnectionError(UserError):
    """No answer from ePoslovanje (timeout, connection lost): the request may have arrived."""


class EPoslovanjeAPI:
    """Thin client for the ePoslovanje REST API v2 (https://doc.eposlovanje.hr)."""

    def __init__(self, company):
        self.company = company
        self.env = company.env
        _ = self.env._

        company_sudo = company.sudo()
        if not company_sudo.eposlovanje_api_key:
            raise UserError(_(
                "The ePoslovanje API key of %s is missing. An administrator enters it in "
                "Settings > Accounting > ePoslovanje E-Invoicing (ePoslovanje API Key).",
                company_sudo.display_name,
            ))

        self.base_url = (
            PRODUCTION_URL
            if company_sudo.eposlovanje_environment == "production"
            else TEST_URL
        )
        self.headers = {
            "Authorization": company_sudo.eposlovanje_api_key,
            "Accept": "application/json",
        }

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_error(text):
        """Errors of the Tax Authority carry its whole signed SOAP answer (with the
        certificate); the user needs only the text before it."""
        text = re.split(r"'?<\?xml", text, maxsplit=1)[0]
        # "..., odgovor servisa Porezne uprave:" left without its value
        text = re.sub(r"[,;]?\s*[^,;\n]*:\s*$", "", text.rstrip(" '"))
        return text[:1000].strip()

    @classmethod
    def _error_text(cls, data):
        if isinstance(data, dict):
            parts = []
            for key in ("error", "title", "message", "details", "errors", "Errors"):
                value = data.get(key)
                if not value:
                    continue
                if isinstance(value, (list, tuple)):
                    parts.extend(str(v) for v in value)
                elif isinstance(value, dict):
                    parts.extend(f"{k}: {v}" for k, v in value.items())
                else:
                    parts.append(str(value))
            if parts:
                return "\n".join(cls._clean_error(p) for p in parts)
        return cls._clean_error(str(data))

    def _request(self, method, path, payload=None, params=None, timeout=60, missing_ok=False):
        """missing_ok: return None instead of raising when ePoslovanje answers 400/404
        (used by lookups, where "not found" is a normal answer)."""
        _ = self.env._
        headers = dict(self.headers)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = requests.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                json=payload,
                params=params,
                timeout=timeout,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise EPoslovanjeConnectionError(_("ePoslovanje request failed: %s", exc)) from exc
        except requests.RequestException as exc:
            raise UserError(_("ePoslovanje request failed: %s", exc)) from exc

        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {"message": response.text}

        if missing_ok and response.status_code in (400, 404):
            # The API answers "not found" and other errors alike (400 with a text only).
            _logger.info("ePoslovanje %s %s -> %s (taken as not found): %s", method, path, response.status_code, data)
            return None
        if response.status_code >= 400:
            _logger.info("ePoslovanje %s %s -> %s: %s", method, path, response.status_code, data)
            raise UserError(
                _("ePoslovanje (%(code)s): %(error)s",
                  code=response.status_code, error=self._error_text(data))
            )
        return data

    def _get(self, path, params=None):
        return self._request("GET", path, params=params)

    def _post(self, path, payload, timeout=60):
        return self._request("POST", path, payload=payload, timeout=timeout)

    # ------------------------------------------------------------------
    # General
    # ------------------------------------------------------------------
    def ping(self):
        return self._get("/api/v2/ping")

    def get_f2_settings(self):
        return self._get("/api/v2/account/f2settings")

    def get_business_units(self, oib):
        return self._get(f"/api/v2/businessunits/{oib}")

    def ams_check(self, oib, timeout=60):
        return self._post("/api/v2/ams/check", {"schema": "9934", "identifier": oib}, timeout=timeout)

    # ------------------------------------------------------------------
    # Documents
    # ------------------------------------------------------------------
    def get_incoming(self, limit=100, offset=0, modified_from=None):
        params = {"limit": limit, "offset": offset}
        if modified_from:
            params["modifiedFrom"] = modified_from
        return self._get("/api/v2/document/incoming", params=params)

    def get_outgoing(self, limit=100, offset=0, modified_from=None):
        params = {"limit": limit, "offset": offset}
        if modified_from:
            params["modifiedFrom"] = modified_from
        return self._get("/api/v2/document/outgoing", params=params)

    def validate_document(self, xml):
        return self._post("/api/v2/document/validate", {"document": xml})

    def send_document(self, xml, send_as_email=False):
        return self._post(
            "/api/v2/document/send",
            {
                "document": xml,
                "sendAsEmail": bool(send_as_email),
                "softwareId": DEFAULT_SOFTWARE_ID,
            },
        )

    def get_document(self, document_id):
        """Signed XML of an incoming or outgoing document."""
        return self._get(f"/api/v2/document/get/{document_id}")

    def get_visualization(self, document_id):
        """Base64 PDF visualization made by ePoslovanje."""
        return self._get(f"/api/v2/document/visualization/{document_id}")

    def get_document_status(self, document_id):
        return self._get(f"/api/v2/document/status/{document_id}")

    def lookup_document(self, document_number, supplier_oib, customer_oib, issue_year):
        """Document already in ePoslovanje with this number, or None."""
        data = self._request(
            "GET",
            "/api/v2/document/statuslookup",
            params={
                "documentId": document_number,
                "supplierPartyVATId": supplier_oib,
                "customerPartyVATId": customer_oib,
                "issueYear": int(issue_year),
            },
            missing_ok=True,
        )
        return data if isinstance(data, dict) and data.get("id") else None

    def change_status(self, document_id, status, changed_on, note=None):
        payload = {"status": int(status), "changedOn": changed_on}
        if note:
            payload["note"] = note
        return self._post(f"/api/v2/document/changestatus/{document_id}", payload)

    # ------------------------------------------------------------------
    # eReporting (Fiscalization 2.0)
    # ------------------------------------------------------------------
    def fiscalize_document(self, document_id):
        return self._post(f"/api/v2/ereporting/fiscalize/{document_id}", {})

    def report_document(self, xml, doc_type):
        """doc_type: 'I' outgoing eInvoice, 'U' incoming eInvoice,
        'IR' invoice that cannot be issued as eInvoice (recipient not in AMS)."""
        return self._post(
            "/api/v2/ereporting/reportdocument",
            {"document": xml, "type": doc_type},
        )

    def get_ereporting_requests(self, document_number, issue_year, supplier_oib, customer_oib,
                                request_type=None):
        """eReporting requests for a document number. request_type: 1 outgoing invoice,
        2 incoming invoice, 3 invoice without eInvoice (IR), 4 payment, 5 rejection."""
        params = {
            "documentId": document_number,
            "issueYear": int(issue_year),
            "supplierPartyVATId": supplier_oib,
            "customerPartyVATId": customer_oib,
        }
        if request_type:
            params["type"] = int(request_type)
        data = self._request("GET", "/api/v2/ereporting/requests", params=params, missing_ok=True)
        return (data.get("requests") or []) if isinstance(data, dict) else []

    def report_paid(self, document_id, payment_date, paid_amount, payment_type):
        """payment_type: 1 = bank account (T), 2 = settlement (O), 3 = other (Z)."""
        return self._post(
            f"/api/v2/ereporting/paid/{document_id}",
            {
                "paymentDate": payment_date,
                "paidAmount": round(float(paid_amount), 2),
                "paymentType": int(payment_type),
            },
        )

    def report_paid_without_id(self, document_number, issue_date, supplier_oib,
                               customer_oib, payment_date, paid_amount, payment_type):
        """Payment report for an invoice that is not in ePoslovanje (e.g. IR)."""
        return self._post(
            "/api/v2/ereporting/paid",
            {
                "documentId": document_number,
                "issueDate": issue_date,
                "supplierPartyId": supplier_oib,
                "customerPartyId": customer_oib,
                "paymentDate": payment_date,
                "paidAmount": round(float(paid_amount), 2),
                "paymentType": int(payment_type),
            },
        )

    def report_rejected(self, document_id, rejection_date, rejection_type, reason):
        """rejection_type: 1 = N, 2 = U, 3 = O (official codes)."""
        return self._post(
            f"/api/v2/ereporting/rejected/{document_id}",
            {
                "rejectionDate": rejection_date,
                "rejectionType": int(rejection_type),
                "rejectionReason": reason,
            },
        )
