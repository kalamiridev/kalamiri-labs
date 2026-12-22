import base64
import logging
import re
from datetime import date, datetime, timedelta

import pytz
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from odoo.addons.account.models.account_document_import_mixin import rollbackable_transaction

from .account_edi_xml_ubl_hr import oib_from_vat
from .eposlovanje_api import REJECTION_TYPES, EPoslovanjeAPI

_logger = logging.getLogger(__name__)

SALE_TYPES = ("out_invoice", "out_refund")
PURCHASE_TYPES = ("in_invoice", "in_refund")
# Linking to Odoo documents and fiscalization requests look this far back.
RECENT_DAYS = 90
# Outgoing documents delivered to the recipient's intermediary (sent, delivered, approved,
# rejected, paid, partially paid): only these can be fiscalized.
DELIVERED_STATUSES = (3, 4, 5, 6, 7, 8)
# Archive (signed XML, PDF visualization) downloaded per synchronization run; a document
# whose archive could not be downloaded is tried again after ARCHIVE_RETRY.
ARCHIVE_BATCH = 20
ARCHIVE_RETRY = timedelta(days=1)


class EPoslovanjeDocument(models.Model):
    _name = "eposlovanje.document"
    _inherit = ["mail.thread.main.attachment"]
    _description = "ePoslovanje document"
    _order = "issued_on desc, external_id desc"
    _rec_name = "document_id"

    company_id = fields.Many2one(
        "res.company", string="Company", required=True, default=lambda self: self.env.company, index=True
    )
    direction = fields.Selection(
        selection=[("incoming", "Incoming"), ("outgoing", "Outgoing")],
        string="Direction", required=True, index=True,
    )
    # External bookkeeping: vendor bills and rejections are not done in Odoo (buttons hidden).
    eposlovanje_bookkeeping = fields.Selection(related="company_id.eposlovanje_bookkeeping")
    external_id = fields.Integer(string="ePoslovanje ID", required=True, index=True)
    document_id = fields.Char(string="Document Number", required=True, index=True)
    document_type = fields.Char(string="Document Type")
    issued_on = fields.Datetime(string="Issue Date", index=True)
    issued_on_display = fields.Char(string="Issued On", compute="_compute_display_dates")
    amount = fields.Float(string="Amount", digits=(16, 2))
    currency = fields.Char(string="Currency", size=3)
    supplier_name = fields.Char(string="Supplier")
    supplier_vat = fields.Char(string="Supplier OIB", index=True)
    customer_name = fields.Char(string="Customer")
    customer_vat = fields.Char(string="Customer OIB", index=True)
    partner_id = fields.Many2one("res.partner", string="Partner", index=True, ondelete="set null")
    account_move_id = fields.Many2one(
        "account.move", string="Odoo Invoice", index=True, ondelete="set null", copy=False
    )
    status = fields.Integer(string="Status", index=True)
    status_text = fields.Char(string="Status Description")
    inserted_on = fields.Datetime(string="Received On")
    inserted_on_display = fields.Char(string="Received", compute="_compute_display_dates")
    modified_on = fields.Datetime(string="Modified On", index=True)
    modified_on_display = fields.Char(string="Modified", compute="_compute_display_dates")
    fiscalized = fields.Selection(
        selection=[("yes", "Yes"), ("no", "No"), ("error", "Error")],
        string="Fiscalized", default="no", index=True,
    )
    fiscalization_reference = fields.Char(string="Fiscalization Reference")
    ereporting_status = fields.Selection(
        selection=[("success", "Successful"), ("error", "Error"), ("none", "No data")],
        string="eReporting", default="none", index=True,
    )
    ereporting_description = fields.Char(string="eReporting Description")
    ereporting_reference = fields.Char(string="eReporting Reference")
    rejected = fields.Boolean(string="Rejected", readonly=True, copy=False, index=True)
    rejection_type = fields.Selection(
        selection=[("N", "N"), ("U", "U"), ("O", "O")],
        string="Rejection Type", readonly=True, copy=False,
    )
    rejection_reason = fields.Text(string="Rejection Reason", readonly=True, copy=False)
    status_history = fields.Json(string="Status History")
    ereporting_requests = fields.Json(string="eReporting Details")
    raw_payload = fields.Json(string="Raw API Data")
    archived = fields.Boolean(
        string="Archive downloaded", readonly=True, copy=False, index=True,
        help="The signed XML and the PDF visualization of the eInvoice are attached to the document.",
    )
    archive_attempt = fields.Datetime(string="Last archive attempt", readonly=True, copy=False)
    status_history_html = fields.Html(
        string="Status History (table)", compute="_compute_history_html", sanitize=False
    )
    ereporting_html = fields.Html(
        string="eReporting Details (table)", compute="_compute_history_html", sanitize=False
    )

    _unique_external_document = models.Constraint(
        "UNIQUE(company_id, direction, external_id)",
        "This ePoslovanje document already exists.",
    )

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        """The list view depends on the bookkeeping of the current company (see _get_view)."""
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return key + (self.env.company.eposlovanje_bookkeeping,)

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        """External bookkeeping: no Create vendor bills in the list (the form hides it per document)."""
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == "list" and self.env.company._eposlovanje_is_external():
            for button in arch.xpath("//header/button[@name='action_create_vendor_bill']"):
                button.getparent().remove(button)
        return arch, view

    @api.depends("issued_on", "inserted_on", "modified_on")
    def _compute_display_dates(self):
        for record in self:
            for name in ("issued_on", "inserted_on", "modified_on"):
                value = record[name]
                record[f"{name}_display"] = (
                    fields.Datetime.context_timestamp(record, value).strftime("%d.%m.%Y %H:%M")
                    if value else False
                )

    @api.depends("status_history", "ereporting_requests")
    def _compute_history_html(self):
        _ = self.env._
        for record in self:
            record.status_history_html = self._html_table(
                [_("Time"), _("Status"), _("Note")],
                [
                    (self._format_api_time(h.get("createdOn")), h.get("statusText") or h.get("status"), h.get("note"))
                    for h in record.status_history or []
                ],
            )
            rows = []
            for request in record.ereporting_requests or []:
                if request.get("success") is True:
                    result = Markup('<span class="text-success">%s</span>') % _("Accepted")
                elif request.get("success") is False:
                    result = Markup('<span class="text-danger">%s</span>') % _("Refused")
                else:
                    result = Markup('<span class="text-muted">%s</span>') % _("Waiting")
                details = [
                    part for part in (
                        _("Amount: %s", request["paidAmount"]) if request.get("paidAmount") is not None else None,
                        request.get("rejectionReason"),
                        " - ".join(p for p in (request.get("errorCode"), request.get("errorDescription")) if p),
                    ) if part
                ]
                rows.append((
                    self._format_api_time(request.get("createdOn")),
                    request.get("description") or request.get("type"),
                    result,
                    "; ".join(details) or request.get("referenceId"),
                ))
            record.ereporting_html = self._html_table(
                [_("Time"), _("Request"), _("Result"), _("Details")], rows
            )

    @api.model
    def _format_api_time(self, value):
        """API time (local, with or without offset) -> dd.mm.yyyy hh:mm:ss in Croatian time."""
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return value or ""
        if parsed.tzinfo:
            parsed = parsed.astimezone(pytz.timezone("Europe/Zagreb"))
        return parsed.strftime("%d.%m.%Y %H:%M:%S")

    @api.model
    def _html_table(self, headers, rows):
        if not rows:
            return False
        head = Markup("").join(Markup("<th>%s</th>") % header for header in headers)
        body = Markup("").join(
            Markup("<tr>%s</tr>") % Markup("").join(
                Markup("<td>%s</td>") % ("" if cell is None else cell) for cell in row
            )
            for row in rows
        )
        return Markup('<table class="table table-sm"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>') % (head, body)

    # ------------------------------------------------------------------
    # Partners
    # ------------------------------------------------------------------
    @api.model
    def _find_partner(self, vat):
        """Existing partner with this OIB (or foreign VAT number). Nothing is created or changed
        here: the vendor bill import creates a missing supplier, as for any uploaded eInvoice."""
        # sudo: invoicing users may not read every contact, the synchronization must work for them.
        Partner = self.env["res.partner"].sudo().with_context(active_test=False)
        normalized_vat = re.sub(r"[\s.\-]", "", vat or "").upper()
        if not normalized_vat:
            return Partner.sudo(False)
        oib = oib_from_vat(normalized_vat)
        if oib:
            domain = ["|", ("vat", "in", [oib, f"HR{oib}"]), ("company_registry", "=", oib)]
        else:
            domain = [("vat", "=", normalized_vat)]
        return Partner.search(domain, limit=1).commercial_partner_id.sudo(False)

    @api.model
    def _get_partner_from_payload(self, payload, direction):
        prefix = "supplierParty" if direction == "incoming" else "customerParty"
        return self._find_partner(payload.get(f"{prefix}VATId"))

    # ------------------------------------------------------------------
    # Link to Odoo invoices and vendor bills
    # ------------------------------------------------------------------
    @api.model
    def _move_types(self, direction, document_type=None):
        types = SALE_TYPES if direction == "outgoing" else PURCHASE_TYPES
        if document_type == "Invoice":
            return [types[0]]
        if document_type == "CreditNote":
            return [types[1]]
        return list(types)

    @api.model
    def _find_account_move(self, company, direction, values):
        """Odoo invoice (outgoing) or vendor bill (incoming) of an ePoslovanje document:
        by ePoslovanje ID, otherwise by number and partner. An outgoing document must also have
        the amount and time of the invoice: the number may belong to an invoice issued before Odoo."""
        Move = self.env["account.move"]
        domain = [
            ("company_id", "=", company.id),
            ("move_type", "in", self._move_types(direction, values.get("document_type"))),
        ]
        if values.get("external_id"):
            move = Move.search(domain + [("eposlovanje_external_id", "=", values["external_id"])], limit=1)
            if move:
                return move

        number = values.get("document_id")
        partner = self.env["res.partner"].browse(values.get("partner_id"))
        if not number or not partner:
            return Move
        domain.append(("commercial_partner_id", "=", partner.commercial_partner_id.id))
        if direction == "incoming":
            return Move.search(domain + [("ref", "=", number)], order="id desc", limit=1)

        def same_invoice(move):
            return move._eposlovanje_is_same_invoice(
                values.get("issued_on"), values.get("amount"), values.get("currency"))

        move = Move.search(
            domain + ["|", ("name", "=", number), ("l10n_hr_edi_addendum_id.fiscalization_number", "=", number)],
            order="id desc",
        ).filtered(same_invoice)[:1]
        if move or "/" not in number or not values.get("issued_on"):
            return move
        # The fiscal number is stored only after a successful sending; after a lost answer
        # it is not there, so derive it from the name (INV-2026-0002/PP1/1 -> 2/PP1/1).
        year = fields.Datetime.to_datetime(values["issued_on"]).year
        candidates = Move.search(domain + [
            ("state", "=", "posted"),
            ("name", "=like", "%" + number),
            ("invoice_date", ">=", date(year, 1, 1)),
            ("invoice_date", "<=", date(year, 12, 31)),
        ], order="id desc")
        return candidates.filtered(
            lambda m: m._get_l10n_hr_fiscalization_number(m.name) == number and same_invoice(m))[:1]

    @api.model
    def _relink_direction(self, company, direction):
        """Link recent documents that have no Odoo document yet (or one of the wrong kind)."""
        wrong_types = SALE_TYPES if direction == "incoming" else PURCHASE_TYPES
        documents = self.search([
            ("company_id", "=", company.id),
            ("direction", "=", direction),
            "|",
            "&", ("account_move_id", "=", False),
            ("modified_on", ">=", fields.Datetime.now() - timedelta(days=RECENT_DAYS)),
            ("account_move_id.move_type", "in", wrong_types),
        ])
        for document in documents:
            move = self._find_account_move(company, direction, {
                "external_id": document.external_id,
                "document_id": document.document_id,
                "document_type": document.document_type,
                "partner_id": document.partner_id.id,
                "issued_on": document.issued_on,
                "amount": document.amount,
                "currency": document.currency,
            })
            if move != document.account_move_id:
                document.account_move_id = move
                document._apply_to_account_move()

    # ------------------------------------------------------------------
    # API data
    # ------------------------------------------------------------------
    @api.model
    def _parse_datetime(self, value):
        """ePoslovanje returns local time (with or without offset); Odoo stores UTC."""
        if not value:
            return False
        try:
            parsed = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            return False
        if parsed.tzinfo is None:
            parsed = pytz.timezone("Europe/Zagreb").localize(parsed)
        return fields.Datetime.to_string(parsed.astimezone(pytz.utc).replace(tzinfo=None))

    @api.model
    def _format_api_datetime(self, value):
        """UTC (Odoo) -> local time expected by the API."""
        if not value:
            return None
        local = pytz.utc.localize(value).astimezone(pytz.timezone("Europe/Zagreb"))
        return local.strftime("%Y-%m-%dT%H:%M:%S")

    @api.model
    def _get_ereporting_values(self, payload, direction):
        result = {
            "ereporting_status": "none",
            "ereporting_description": False,
            "ereporting_reference": False,
            "fiscalized": "no",
            "fiscalization_reference": False,
        }
        requests = payload.get("eReportingRequests") or []
        if not requests:
            return result

        latest = requests[-1]
        if latest.get("success") is True:
            result["ereporting_status"] = "success"
        elif latest.get("success") is False:
            result["ereporting_status"] = "error"
            result["ereporting_description"] = " - ".join(
                part for part in (latest.get("errorCode"), latest.get("errorDescription")) if part
            )
        result["ereporting_description"] = result["ereporting_description"] or latest.get("description")
        result["ereporting_reference"] = latest.get("referenceId")

        # Fiscalization: request type 1 (outgoing invoice) or 2 (incoming invoice). A document
        # sent to oneself carries both; each direction counts only its own.
        fiscal_type = 1 if direction == "outgoing" else 2
        for request in requests:
            if request.get("type") != fiscal_type or request.get("success") is None:
                continue
            result["fiscalization_reference"] = request.get("referenceId")
            if request["success"]:
                result["fiscalized"] = "yes"
                break
            result["fiscalized"] = "error"
        return result

    @api.model
    def _prepare_document_values(self, payload, direction, company):
        status_history = payload.get("statusHistory") or []
        partner = self._get_partner_from_payload(payload, direction)
        values = {
            "company_id": company.id,
            "direction": direction,
            "external_id": payload.get("id"),
            "document_id": payload.get("documentId"),
            "document_type": payload.get("documentType"),
            "issued_on": self._parse_datetime(payload.get("issuedOn")),
            "amount": payload.get("amount") or 0.0,
            "currency": payload.get("currency"),
            "supplier_name": payload.get("supplierPartyName"),
            "supplier_vat": payload.get("supplierPartyVATId"),
            "customer_name": payload.get("customerPartyName"),
            "customer_vat": payload.get("customerPartyVATId"),
            "partner_id": partner.id,
            "status": payload.get("status"),
            "status_text": status_history[-1].get("statusText") if status_history else False,
            "inserted_on": self._parse_datetime(payload.get("insertedOn")),
            "modified_on": self._parse_datetime(payload.get("modifiedOn")),
            "status_history": status_history,
            "ereporting_requests": payload.get("eReportingRequests") or [],
            "raw_payload": payload,
        }
        move = self._find_account_move(company, direction, values)
        values["account_move_id"] = move.id
        if not partner and move:
            values["partner_id"] = move.commercial_partner_id.id
        values.update(self._get_ereporting_values(payload, direction))
        return values

    # ------------------------------------------------------------------
    # Synchronization
    # ------------------------------------------------------------------
    @api.model
    def _sync_document(self, payload, direction, company):
        external_id = payload.get("id")
        if not external_id:
            return False
        values = self._prepare_document_values(payload, direction, company)
        document = self.search([
            ("company_id", "=", company.id),
            ("direction", "=", direction),
            ("external_id", "=", external_id),
        ], limit=1)
        if document:
            known_failed = self._failed_request_keys(document.ereporting_requests)
            old_status = document.status
            document.write(values)
            document._apply_to_account_move()
            document._notify_failed_requests(known_failed)
            document._notify_customer_rejection(old_status)
            return "updated"
        document = self.with_context(mail_create_nolog=True).create(values)
        document._apply_to_account_move()
        document._notify_customer_rejection(None)
        return "created"

    @api.model
    def _sync_direction(self, direction):
        company = self.env.company
        if not company.eposlovanje_enabled:
            raise UserError(self.env._(
                "ePoslovanje is not enabled for %s. An administrator turns it on and enters the API key "
                "in Settings > Accounting > ePoslovanje E-Invoicing.",
                company.display_name,
            ))
        if direction not in ("incoming", "outgoing"):
            raise UserError(self.env._("Unsupported ePoslovanje document direction: %s", direction))

        api_client = EPoslovanjeAPI(company)
        fetch = api_client.get_incoming if direction == "incoming" else api_client.get_outgoing
        last_sync_field = f"eposlovanje_last_{direction}_sync"
        last_sync = company[last_sync_field]
        modified_from = self._format_api_datetime(last_sync - timedelta(minutes=1)) if last_sync else None
        sync_started_at = fields.Datetime.now()

        limit, offset = 100, 0
        counts = {"created": 0, "updated": 0, "failed": 0}
        created_ids = []
        while True:
            documents = fetch(limit=limit, offset=offset, modified_from=modified_from)
            if not isinstance(documents, list):
                raise UserError(self.env._("ePoslovanje returned an unexpected list format."))
            for payload in documents:
                # One faulty document must not stop the others.
                try:
                    with self.env.cr.savepoint():
                        result = self._sync_document(payload, direction, company)
                except Exception:
                    _logger.exception(
                        "ePoslovanje: %s document %s (ID %s) could not be synchronized",
                        direction, payload.get("documentId"), payload.get("id"),
                    )
                    counts["failed"] += 1
                    continue
                if result:
                    counts[result] += 1
                if result == "created":
                    created_ids.append(payload["id"])
            if len(documents) < limit:
                break
            offset += limit

        # Failed documents are fetched again next time.
        if not counts["failed"]:
            # Technical timestamp: accounting users may refresh, but cannot write companies.
            company.sudo()[last_sync_field] = sync_started_at
        self._relink_direction(company, direction)
        self._fiscalize_missing(company, direction, api_client)
        # Not at the first synchronization of a company: the eInvoices received before are usually
        # booked already (Create vendor bills in the list makes them on request).
        if direction == "incoming" and last_sync:
            self.search([
                ("company_id", "=", company.id),
                ("direction", "=", direction),
                ("external_id", "in", created_ids),
            ], order="issued_on, external_id")._auto_import_bills()
        self._archive_missing(company, direction, api_client)
        return counts["created"], counts["updated"], counts["failed"]

    @api.model
    def _fiscalize_missing(self, company, direction, api_client):
        """ePoslovanje fiscalizes documents only if automatic fiscalization is on in the
        profile. If it is off, request fiscalization of recent documents that have no
        fiscalization request yet (incoming only with internal bookkeeping)."""
        if direction == "incoming" and company._eposlovanje_is_external():
            return
        settings = company._eposlovanje_f2_settings(api_client)
        if settings is None or settings[direction]:
            return
        request_type = 1 if direction == "outgoing" else 2
        domain = [
            ("company_id", "=", company.id),
            ("direction", "=", direction),
            ("fiscalized", "!=", "yes"),
            ("inserted_on", ">=", fields.Datetime.now() - timedelta(days=RECENT_DAYS)),
        ]
        if direction == "outgoing":
            domain.append(("status", "in", DELIVERED_STATUSES))
        documents = self.search(domain)
        for document in documents:
            if any(r.get("type") == request_type for r in document.ereporting_requests or []):
                continue
            try:
                api_client.fiscalize_document(document.external_id)
            except UserError as exc:
                _logger.warning(
                    "ePoslovanje: fiscalization request for document %s (ID %s) failed: %s",
                    document.document_id, document.external_id, exc,
                )
                continue
            if document.account_move_id:
                document.account_move_id.message_post(body=self.env._(
                    "Automatic fiscalization is off in ePoslovanje: fiscalization was requested."
                ))
            # Refresh, so the request is seen and not sent again.
            try:
                with self.env.cr.savepoint():
                    self._sync_document(
                        api_client.get_document_status(document.external_id), direction, company
                    )
            except Exception:
                _logger.exception("ePoslovanje: status of document %s could not be refreshed", document.external_id)

    # ------------------------------------------------------------------
    # Archive: signed XML and PDF visualization on the document
    # ------------------------------------------------------------------
    @api.model
    def _archive_missing(self, company, direction, api_client):
        """Download the archive of documents that have none yet, the newest first. Every
        document is archived, also the ones without an invoice in Odoo (incoming eInvoices
        with external bookkeeping, invoices issued outside Odoo)."""
        documents = self.search([
            ("company_id", "=", company.id),
            ("direction", "=", direction),
            ("archived", "=", False),
            "|", ("archive_attempt", "=", False),
            ("archive_attempt", "<", fields.Datetime.now() - ARCHIVE_RETRY),
        ], limit=ARCHIVE_BATCH)
        for document in documents:
            # Written outside the savepoint: a failing document waits and does not block the others.
            document.archive_attempt = fields.Datetime.now()
            try:
                with self.env.cr.savepoint():
                    document._archive_files(api_client)
            except Exception as exc:  # noqa: BLE001 - tried again later
                _logger.warning("ePoslovanje: archive of document %s (ID %s) not downloaded: %s",
                                document.document_id, document.external_id, exc)

    def _archive_files(self, api_client=None):
        """Attach the signed XML and the PDF visualization. The files of a linked invoice
        that already has its archive are reused instead of downloaded again."""
        Attachment = self.env["ir.attachment"]
        for document in self:
            base = "eRacun_" + (re.sub(r"[^\w\-]+", "-", document.document_id or "") or str(document.external_id))
            values = {"res_model": document._name, "res_id": document.id}
            Attachment.search([("res_model", "=", document._name), ("res_id", "=", document.id),
                               ("name", "=like", "eRacun_%")]).unlink()
            move = document.account_move_id
            if move.eposlovanje_archived:
                attachments = Attachment.search([("res_model", "=", "account.move"), ("res_id", "=", move.id),
                                                 ("name", "=like", "eRacun_%")])
                attachments = Attachment.browse([a.copy(values).id for a in attachments])
            else:
                api_client = api_client or EPoslovanjeAPI(document.company_id)
                attachments = Attachment
                xml = (api_client.get_document(document.external_id) or {}).get("document")
                if xml:
                    attachments |= Attachment.create(dict(
                        values, name=f"{base}.xml", raw=xml.encode("utf-8"), mimetype="application/xml"))
                pdf = (api_client.get_visualization(document.external_id) or {}).get("pdf")
                if pdf:
                    attachments |= Attachment.create(dict(
                        values, name=f"{base}.pdf", raw=base64.b64decode(pdf), mimetype="application/pdf"))
            document._message_set_main_attachment_id(attachments, force=True)
            # By name: Odoo stores XML uploaded by non-administrators as text/plain.
            if attachments.filtered(lambda a: a.name.lower().endswith(".xml")):
                document.archived = True

    def action_fetch_archive(self):
        self._archive_files()
        return True

    def action_sync_incoming(self):
        return self._sync_notification(self.env._("Incoming documents"), *self._sync_direction("incoming"))

    def action_sync_outgoing(self):
        return self._sync_notification(self.env._("Outgoing documents"), *self._sync_direction("outgoing"))

    @api.model
    def _sync_notification(self, title, created, updated, failed=0):
        _ = self.env._
        message = _(
            "%(title)s refreshed. New: %(created)s, updated: %(updated)s.",
            title=title, created=created, updated=updated,
        )
        if failed:
            message += " " + _(
                "Not synchronized: %s (they are retried at the next refresh; details in the server log).",
                failed,
            )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "ePoslovanje",
                "message": message,
                "type": "warning" if failed else "success",
                "sticky": bool(failed),
                # Not "reload": a full browser reload would remove the notification at once.
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _apply_to_account_move(self):
        """Status and fiscalization from ePoslovanje -> linked invoice."""
        for document in self.filtered("account_move_id"):
            document._move_in_user_lang()._eposlovanje_apply_document(document)

    def _move_in_user_lang(self):
        """The linked invoice with the language of its user: the synchronization runs as
        OdooBot, but chatter messages and activities are for the people working on it."""
        self.ensure_one()
        move = self.account_move_id
        return move.with_context(lang=move.invoice_user_id.lang or self.env.user.lang)

    def _notify_customer_rejection(self, old_status):
        """The customer rejected an outgoing eInvoice (process status 6): tell the user
        responsible for the invoice, with the customer's reason."""
        self.ensure_one()
        if self.direction != "outgoing" or self.status != 6 or old_status == 6 or not self.account_move_id:
            return
        move = self._move_in_user_lang()
        _ = move.env._
        reason = next(
            (h.get("note") for h in reversed(self.status_history or []) if h.get("status") == 6 and h.get("note")),
            "-",
        )
        move.message_post(body=_(
            "The customer rejected eInvoice %(number)s. Reason: %(reason)s",
            number=self.document_id, reason=reason,
        ))
        move.activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=(move.invoice_user_id or self.env.user).id,
            summary=_("eInvoice rejected by the customer"),
            note=_("Reason: %s. Check it with the customer and issue a credit note or a corrected invoice if needed.", reason),
        )

    @api.model
    def _cron_sync(self):
        companies = self.env["res.company"].sudo().search([
            ("eposlovanje_enabled", "=", True),
            ("eposlovanje_api_key", "!=", False),
        ])
        for company in companies:
            for direction in ("outgoing", "incoming"):
                try:
                    # Not a savepoint: importing the vendor bills commits.
                    with rollbackable_transaction(self.env.cr):
                        self.with_company(company).sudo()._sync_direction(direction)
                except Exception:
                    _logger.exception(
                        "ePoslovanje: automatic synchronization (%s) failed for %s",
                        direction, company.display_name,
                    )

    # ------------------------------------------------------------------
    # Incoming eInvoices -> vendor bills
    # ------------------------------------------------------------------
    def _auto_import_bills(self):
        """Internal bookkeeping: every new incoming eInvoice becomes a draft vendor bill. The standard
        import commits the transaction, so this must never run inside a savepoint."""
        for document in self:
            if (
                not document.account_move_id
                and not document.rejected
                and not document.company_id._eposlovanje_is_external()
            ):
                try:
                    with rollbackable_transaction(self.env.cr):
                        document._create_vendor_bill()
                except Exception:
                    _logger.exception(
                        "ePoslovanje: automatic vendor bill for document %s failed",
                        document.external_id,
                    )

    def _create_vendor_bill(self):
        self.ensure_one()
        _ = self.env._
        api_client = EPoslovanjeAPI(self.company_id)
        xml = (api_client.get_document(self.external_id) or {}).get("document")
        if not xml:
            raise UserError(_("ePoslovanje returned no XML for document %s.", self.document_id))

        safe_name = "".join(c if c.isalnum() or c in "-_" else "-" for c in self.document_id or "")
        attachment = self.env["ir.attachment"].create({
            "name": f"eRacun_{safe_name or self.external_id}.xml",
            "raw": xml.encode("utf-8"),
            "mimetype": "application/xml",
        })
        moves = (
            self.env["account.journal"]
            .with_company(self.company_id)
            .with_context(default_move_type="in_invoice")
            ._create_document_from_attachment(attachment.ids)
        )
        move = moves[:1]
        if not move:
            raise UserError(_("Odoo could not create a vendor bill from document %s.", self.document_id))
        move.write({"eposlovanje_external_id": self.external_id, "eposlovanje_state": "received"})
        # The import finds or creates the supplier: the document shows it from now on.
        self.write({
            "account_move_id": move.id,
            "partner_id": self.partner_id.id or move.commercial_partner_id.id,
        })
        # The imported XML is the signed eInvoice (and the bill's main attachment): only the PDF is missing.
        move.eposlovanje_archived = True
        try:
            with self.env.cr.savepoint():
                pdf = (api_client.get_visualization(self.external_id) or {}).get("pdf")
                if pdf:
                    move._eposlovanje_attach(f"{move._eposlovanje_file_base()}.pdf",
                                             base64.b64decode(pdf), "application/pdf")
        except Exception as exc:  # noqa: BLE001 - the PDF must never block the vendor bill
            _logger.info("ePoslovanje: PDF of document %s not available: %s", self.external_id, exc)
        return move

    def action_create_vendor_bill(self):
        documents = self.filtered(
            lambda d: d.direction == "incoming" and not d.account_move_id and not d.rejected
        )
        if not documents:
            raise UserError(self.env._("Select incoming eInvoices without a vendor bill that were not rejected."))
        if any(d.company_id._eposlovanje_is_external() for d in documents):
            raise UserError(self.env._(
                "Incoming invoices are processed by the external bookkeeping service "
                "(Settings > Accounting > ePoslovanje > Bookkeeping)."
            ))
        moves = self.env["account.move"]
        for document in documents:
            moves |= document._create_vendor_bill()
        action = self.env["ir.actions.act_window"]._for_xml_id("account.action_move_in_invoice_type")
        action["domain"] = [("id", "in", moves.ids)]
        if len(moves) == 1:
            action.update({"views": [(False, "form")], "res_id": moves.id, "view_mode": "form"})
        return action

    # ------------------------------------------------------------------
    # Incoming eInvoices: rejection
    # ------------------------------------------------------------------
    def action_reject_open(self):
        self.ensure_one()
        _ = self.env._
        if self.direction != "incoming" or self.rejected:
            raise UserError(_("Only received eInvoices that were not rejected yet can be rejected."))
        if self.company_id._eposlovanje_is_external():
            raise UserError(_(
                "Rejections are handled by the external bookkeeping service "
                "(Settings > Accounting > ePoslovanje > Bookkeeping)."
            ))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject eInvoice"),
            "res_model": "eposlovanje.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_document_id": self.id},
        }

    def _report_rejection(self, api_client, rejection_date, rejection_type, reason):
        """eReporting > Rejected. ePoslovanje queues it; the answer of the Tax Authority
        arrives with the synchronization (see _notify_failed_requests)."""
        self.ensure_one()
        api_client.report_rejected(
            self.external_id, fields.Date.to_string(rejection_date), REJECTION_TYPES[rejection_type], reason
        )
        self._refresh_from_api(api_client)

    def _refresh_from_api(self, api_client):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._sync_document(
                    api_client.get_document_status(self.external_id), self.direction, self.company_id
                )
        except Exception as exc:  # noqa: BLE001 - the synchronization catches up later
            _logger.info("ePoslovanje: document %s not refreshed: %s", self.external_id, exc)

    def action_retry_rejection_report(self):
        self.ensure_one()
        _ = self.env._
        if self.direction != "incoming" or not self.rejected or self.company_id._eposlovanje_is_external():
            raise UserError(_("Only the rejection of a rejected incoming eInvoice can be reported again."))
        self._report_rejection(
            EPoslovanjeAPI(self.company_id), fields.Date.context_today(self),
            self.rejection_type, self.rejection_reason,
        )
        return self._sync_notification_message(_("The rejection was reported to the Tax Authority again."))

    def _sync_notification_message(self, message):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "ePoslovanje",
                "message": message,
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    # ------------------------------------------------------------------
    # Answers of the Tax Authority to queued requests (payment, rejection)
    # ------------------------------------------------------------------
    @api.model
    def _failed_request_keys(self, requests):
        return {(r.get("type"), r.get("createdOn")) for r in requests or [] if r.get("success") is False}

    def _notify_failed_requests(self, known_failed):
        """Payment (4) and rejection (5) reports with an ID are only queued by ePoslovanje.
        When the Tax Authority refuses one, tell the user; a refused payment report is
        counted as unreported again, so it is reported again."""
        self.ensure_one()
        move = self._move_in_user_lang()
        _ = move.env._
        own_type = 4 if self.direction == "outgoing" else 5
        for request in self.ereporting_requests or []:
            key = (request.get("type"), request.get("createdOn"))
            if request.get("type") != own_type or request.get("success") is not False or key in known_failed:
                continue
            error = " - ".join(
                part for part in (request.get("errorCode"), request.get("errorDescription")) if part
            ) or _("unknown error")
            _logger.warning("ePoslovanje: eReporting request %s for %s refused: %s", own_type, self.document_id, error)
            if own_type == 4:
                amount = float(request.get("paidAmount") or 0.0)
                if move.l10n_hr_edi_addendum_id:
                    move.l10n_hr_edi_addendum_id.payment_reported_amount -= amount
                body = _(
                    "The Tax Authority refused the payment report of %(amount).2f (%(error)s). "
                    "It counts as unreported again and is reported again (automatically or with Report payment).",
                    amount=amount, error=error,
                )
            else:
                body = _(
                    "The Tax Authority refused the rejection report (%s). Open the incoming eInvoice "
                    "and click Retry rejection report.",
                    error,
                )
            # Without a vendor bill (rejected before one was created) the document itself tells it.
            (move or self).message_post(body=body)
