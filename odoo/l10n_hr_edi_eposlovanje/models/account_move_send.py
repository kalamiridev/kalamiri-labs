import logging

from odoo import api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

METHOD = "eposlovanje"


class AccountMoveSend(models.AbstractModel):
    """ePoslovanje as a sending method of the standard "Send" wizard.

    The user always clicks *Send*. For a Croatian customer the method
    ePoslovanje is preselected: customers registered for eInvoices (AMS)
    receive an eInvoice, the others are fiscalized without an eInvoice (IR)
    and e-mail is preselected as well, so the invoice is delivered.
    """

    _inherit = "account.move.send"

    # -------------------------------------------------------------------------
    # DEFAULTS
    # -------------------------------------------------------------------------
    @api.model
    def _get_default_sending_methods(self, move) -> set:
        methods = set(super()._get_default_sending_methods(move))
        if not move._eposlovanje_is_applicable():
            methods.discard(METHOD)
            return methods or {"email"}
        published = move.commercial_partner_id._eposlovanje_ams_published(move.company_id)
        if published:
            return {METHOD}
        # Not registered (or unknown): fiscalize through ePoslovanje and also
        # deliver the invoice with the partner's usual method (e-mail by default).
        methods.discard(METHOD)
        return (methods or {"email"}) | {METHOD}

    @api.model
    def _get_default_invoice_edi_format(self, move, **kwargs) -> str:
        if METHOD in kwargs.get("sending_methods", []):
            return "ubl_hr"
        return super()._get_default_invoice_edi_format(move, **kwargs)

    # -------------------------------------------------------------------------
    # SENDING METHODS
    # -------------------------------------------------------------------------
    @api.model
    def _is_applicable_to_company(self, method, company):
        if method == METHOD:
            return bool(company.eposlovanje_enabled and company.country_code == "HR")
        return super()._is_applicable_to_company(method, company)

    @api.model
    def _is_applicable_to_move(self, method, move, **move_data):
        if method == METHOD:
            return move._eposlovanje_is_applicable()
        return super()._is_applicable_to_move(method, move, **move_data)

    # -------------------------------------------------------------------------
    # E-MAIL: PDF only
    # -------------------------------------------------------------------------
    @api.model
    def _eposlovanje_mail_without_xml(self, move):
        """The eInvoice goes through ePoslovanje: the e-mail to the customer has the PDF only.
        The XML would be redundant, and a customer importing it next to the eInvoice
        received from its intermediary would get the invoice twice."""
        return bool(move.eposlovanje_state or move._eposlovanje_is_applicable())

    @api.model
    def _get_placeholder_mail_attachments_data(self, move, invoice_edi_format=None, extra_edis=None, pdf_report=None):
        results = super()._get_placeholder_mail_attachments_data(
            move, invoice_edi_format=invoice_edi_format, extra_edis=extra_edis, pdf_report=pdf_report)
        if self._eposlovanje_mail_without_xml(move):
            results = [r for r in results if r.get("mimetype") != "application/xml"]
        return results

    @api.model
    def _get_mail_params(self, move, move_data):
        params = super()._get_mail_params(move, move_data)
        xml = move.ubl_cii_xml_id
        if xml and self._eposlovanje_mail_without_xml(move):
            params["attachments"] = [a for a in params.get("attachments", []) if a[0] != xml.name]
        return params

    # -------------------------------------------------------------------------
    # ALERTS
    # -------------------------------------------------------------------------
    @api.model
    def _get_alerts(self, moves, moves_data):
        alerts = super()._get_alerts(moves, moves_data)
        _ = self.env._
        ep_moves = moves.filtered(lambda m: METHOD in (moves_data[m]["sending_methods"] or []))
        if not ep_moves:
            return alerts

        not_applicable = ep_moves.filtered(lambda m: not m._eposlovanje_is_applicable())
        if not_applicable:
            alerts["eposlovanje_not_applicable"] = {
                "level": "warning",
                "message": _(
                    "ePoslovanje is used only once per invoice, for confirmed customer invoices "
                    "and credit notes to Croatian companies (contact type Company, with OIB). "
                    "It will be skipped for: %s",
                    ", ".join(not_applicable.mapped("name")),
                ),
            }

        no_ams = (ep_moves - not_applicable).filtered(
            lambda m: m.commercial_partner_id.eposlovanje_ams_status == "no"
            and "email" not in (moves_data[m]["sending_methods"] or [])
        )
        if no_ams:
            alerts["eposlovanje_not_in_ams"] = {
                "level": "warning",
                "message": _(
                    "Not registered for eInvoices (%s): the invoice will be fiscalized without "
                    "an eInvoice (IR). Also select e-mail to deliver it to the customer.",
                    ", ".join(no_ams.commercial_partner_id.mapped("display_name")),
                ),
            }
        return alerts

    # -------------------------------------------------------------------------
    # BUSINESS ACTIONS
    # -------------------------------------------------------------------------
    @api.model
    def _hook_invoice_document_before_pdf_report_render(self, invoice, invoice_data):
        # On the first sending through ePoslovanje, rebuild the XML and the PDF:
        # files made earlier (printing, a previous e-mail) lack the fiscal
        # number and the issue time set by l10n_hr_edi right before sending.
        if METHOD in invoice_data["sending_methods"] and invoice._eposlovanje_is_applicable():
            stale = invoice.ubl_cii_xml_id | invoice.invoice_pdf_report_id
            if stale:
                stale.sudo().unlink()
                invoice.invalidate_recordset(fnames=[
                    "ubl_cii_xml_id", "ubl_cii_xml_file",
                    "invoice_pdf_report_id", "invoice_pdf_report_file",
                ])
        super()._hook_invoice_document_before_pdf_report_render(invoice, invoice_data)

    @api.model
    def _needs_ubl_postprocessing(self, invoice_data):
        """The invoice PDF is embedded in the eInvoice unless turned off in the settings."""
        needs = super()._needs_ubl_postprocessing(invoice_data)
        if needs and METHOD in invoice_data.get("sending_methods", []):
            move_id = invoice_data["ubl_cii_xml_attachment_values"].get("res_id")
            move = self.env["account.move"].browse(move_id)
            if move and not move.company_id.eposlovanje_embed_pdf:
                return False
        return needs

    @api.model
    def _call_web_service_after_invoice_pdf_render(self, invoices_data):
        super()._call_web_service_after_invoice_pdf_render(invoices_data)
        _ = self.env._
        for invoice, invoice_data in invoices_data.items():
            if METHOD not in invoice_data["sending_methods"] or invoice_data.get("error"):
                continue
            if not invoice._eposlovanje_is_applicable():
                # Already sent or not a Croatian customer: nothing to do (see alerts).
                continue

            xml = (invoice_data.get("ubl_cii_xml_attachment_values") or {}).get("raw")
            if not xml:
                invoice_data["error"] = {
                    "error_title": _("ePoslovanje: invoice %s was not sent.", invoice.name),
                    "errors": [_(
                        "Odoo did not create the eInvoice XML (CIUS HR), so nothing was sent to ePoslovanje "
                        "and the invoice is not fiscalized yet. Click Send again; if this repeats, contact "
                        "your Odoo administrator (another module may change the eInvoice format).",
                    )],
                }
                continue

            # Batch sending runs as OdooBot: write the chatter in the language of the invoice's user.
            lang = invoice.invoice_user_id.lang or self.env.user.lang
            try:
                invoice.with_context(lang=lang)._eposlovanje_submit(
                    xml, deliver_by_email="email" in invoice_data["sending_methods"]
                )
            except UserError as exc:
                invoice_data["error"] = {
                    "error_title": _("ePoslovanje: invoice %s was not sent.", invoice.name),
                    "errors": [exc.args[0]],
                }
                continue

            # The invoice is now with the Tax Authority: keep that even if a later step fails.
            if self._can_commit():
                self.env.cr.commit()
