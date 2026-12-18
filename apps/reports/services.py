import hashlib
import json
import re
import uuid
from io import BytesIO
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

from .models import LaboratoryReport, ConsolidatedReport, ReportStatus
from quality.models import FinalDecision, FinalDecisionOutcome
from quality.services import SpecificationService
from samples.models import Sample, SampleStatus
from results.models import Result, VerificationStatus
from audit.models import AuditEvent, AuditAction
from accounts.operational_access import role_in_facility
from accounts.models import RoleType


CHEMICAL_OXIDE_ORDER = ['Al2O3', 'SiO2', 'Fe2O3', 'TiO2', 'K2O', 'Na2O', 'CaO', 'MgO', 'P2O5']
CHEMICAL_OXIDE_SET = {c.upper() for c in CHEMICAL_OXIDE_ORDER} | {'K2O_NA2O', 'ALKALIES', 'LOI', 'SIC', 'C'}


def _format_limit_spec(limit) -> str:
    if not limit:
        return ''
    if limit.display_spec_text:
        return limit.display_spec_text
    if limit.min_value is not None and limit.max_value is not None:
        if limit.min_value == -limit.max_value:
            return f"< ± {limit.max_value.normalize()}"
        return f"{limit.min_value.normalize()} - {limit.max_value.normalize()}"
    if limit.min_value is not None:
        return f"> {limit.min_value.normalize()}"
    if limit.max_value is not None:
        return f"< {limit.max_value.normalize()}"
    return ''


def _sanitize_code(code: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9]+', '-', (code or '').strip()).strip('-')
    return cleaned[-16:] if cleaned else uuid.uuid4().hex[:6].upper()


class ReportingService:
    """
    Orchestrates atomic report issuance, snapshot freezing, and CRC-format PDF rendering.
    Enforces four-eyes approval and prevents report issuance when tests remain unverified.
    """

    @classmethod
    def _verify_approver(cls, approver, facility_id):
        if approver.is_superuser:
            return
        is_authorized = role_in_facility(approver, (RoleType.AUTHORIZED_APPROVER,), facility_id) and approver.memberships.filter(
            is_active=True,
            role__role_type=RoleType.AUTHORIZED_APPROVER,
            role__can_sign_certificates=True,
            facility_id=facility_id,
        ).exists()
        if not is_authorized:
            raise ValidationError("Unauthorized: Only designated Authorized Approvers can finalize QA decisions and issue reports.")

    @classmethod
    def _build_sample_results_block(cls, sample: Sample, sample_results, specification_set):
        results_data = []
        physical_results = []
        chemical_results = {}
        chemical_specs = {}

        for r in sample_results:
            matched_limit = SpecificationService.find_matching_limit(r, specification_set, sample)
            spec_str = _format_limit_spec(matched_limit)
            entry = {
                'parameter': r.parameter_code,
                'standard': r.test_method.standard_code,
                'raw_value': r.raw_input_text,
                'numeric_value': str(r.numeric_value) if r.numeric_value is not None else None,
                'qualifier': r.qualifier,
                'unit': r.unit,
                'dc_spec': spec_str,
                'technician': r.technician.get_full_name(),
                'verified': r.verification_status == VerificationStatus.VERIFIED,
            }
            results_data.append(entry)

            if r.parameter_code.upper() in CHEMICAL_OXIDE_SET:
                chemical_results[r.parameter_code] = r.raw_input_text
                if spec_str:
                    chemical_specs[r.parameter_code] = spec_str
            else:
                physical_results.append(entry)

        return results_data, physical_results, chemical_results, chemical_specs

    @classmethod
    @transaction.atomic
    def issue_laboratory_report(
        cls,
        sample: Sample,
        approver,
        outcome: FinalDecisionOutcome,
        decision_notes: str,
        specification_set,
    ) -> LaboratoryReport:
        cls._verify_approver(approver, sample.current_facility_id)

        if outcome in [FinalDecisionOutcome.DEVIATION_ACCEPTABLE, FinalDecisionOutcome.DEVIATION_NOT_ACCEPTABLE]:
            if not decision_notes or len(decision_notes.strip()) < 10:
                raise ValidationError("Mandatory justification required for technical deviations or rejection decisions.")

        sample_results = Result.objects.filter(
            test_run__assignment__specimen__parent_sample=sample,
            is_latest=True,
        ).select_related('test_method__test_definition', 'technician')
        if not sample_results.exists():
            raise ValidationError("Cannot issue report: No scientific results recorded for this sample.")

        unverified = sample_results.exclude(verification_status=VerificationStatus.VERIFIED)
        if unverified.exists():
            raise ValidationError(f"Cannot issue report: {unverified.count()} test results have not been verified by a Lead Metallurgist.")

        if sample_results.filter(technician_id=approver.id).exists() and not approver.is_superuser:
            raise ValidationError('The recording technician cannot approve their own scientific results.')

        # The chosen DC Specification Set must actually hold limits for this sample's
        # material. Otherwise nothing is compared and an out-of-spec sample could be
        # certified against the wrong rulebook (e.g. an HA-70 sample against Silica).
        if specification_set is not None and not any(
            SpecificationService.find_matching_limit(res, specification_set, sample)
            for res in sample_results
        ):
            material = getattr(getattr(sample.material_lot, 'material', None), 'name', '') or 'this sample'
            raise ValidationError(
                f"Specification set {specification_set.code} has no limits for {material}, so no "
                "result could be checked. Choose the DC Specification Set for this sample's material."
            )

        # Values outside their DC limit (meeting of 2026-11-30, "workflow handling for quality
        # deviations"):
        # - "According to Specification" is refused; "Deviation Acceptable" or "Not Approved" is needed.
        # - Each such value must first be handled with "Resolve Deviation" on the QA page, so it has
        #   its own logged deviation comment and decision before the report is released.
        # Checked from the results themselves, so it holds even if QA never pressed "Evaluate DC Specs".
        if specification_set is not None:
            from quality.models import QAReview, SpecificationEvaluationStatus
            out_of_spec = []
            for res in sample_results:
                limit = SpecificationService.find_matching_limit(res, specification_set, sample)
                if not limit:
                    continue
                status, _, _ = SpecificationService.evaluate_result(res, limit)
                if status in (SpecificationEvaluationStatus.DEVIATION, SpecificationEvaluationStatus.FAIL):
                    out_of_spec.append(res)

            def _names(items):
                labels = [f"{r.parameter_code} {r.raw_input_text}" for r in items]
                return ", ".join(labels[:6]) + (" …" if len(labels) > 6 else "")

            if out_of_spec and outcome == FinalDecisionOutcome.ACCORDING_TO_SPEC:
                raise ValidationError(
                    "Cannot approve as 'According to Specification': outside DC limits: "
                    + _names(out_of_spec)
                    + ". Choose 'Deviation Acceptable' or 'Not Approved' with a justification."
                )
            unresolved = [
                r for r in out_of_spec
                if not QAReview.objects.filter(
                    result=r,
                    specification_limit__specification_set=specification_set,
                    deviation__isnull=False,
                ).exists()
            ]
            if unresolved:
                raise ValidationError(
                    "Deviation not resolved for: " + _names(unresolved)
                    + ". Click Evaluate DC Specs, then Resolve Deviation to log a comment and decision"
                    " (re-test, accept or reject) before releasing the report."
                )

        sample = Sample.objects.select_for_update().select_related(
            'material_lot__material', 'material_lot__project__client__organization',
            'material_lot__vendor__organization',
        ).get(id=sample.id)
        if LaboratoryReport.objects.filter(sample=sample, status=ReportStatus.ISSUED).exists():
            raise ValidationError('An issued report is immutable; use the controlled revision process.')
        if LaboratoryReport.objects.filter(sample=sample, status=ReportStatus.WITHDRAWN).exists():
            raise ValidationError(
                'The certificate for this sample was withdrawn. Issue the corrected certificate on a linked '
                'retest of this sample (Sample page → Initiate Linked Retest).'
            )

        final_decision, _ = FinalDecision.objects.update_or_create(
            sample=sample,
            defaults={
                'specification_set': specification_set,
                'outcome': outcome,
                'approver': approver,
                'decision_notes': decision_notes,
            },
        )

        token = _sanitize_code(sample.crc_code or sample.sample_code)
        short_uid = uuid.uuid4().hex[:6].upper()
        report_number = f"DC-REP-{timezone.now().year}-{token}-{short_uid}"

        results_data, physical_results, chemical_results, chemical_specs = cls._build_sample_results_block(
            sample, sample_results, specification_set
        )

        snapshot = {
            'report_number': report_number,
            'issue_date': timezone.now().strftime('%d/%b/%Y'),
            'manufacturer_name': sample.material_lot.vendor.organization.name,
            'quality': sample.material_lot.material.name,
            'material_name': sample.material_lot.material.name,
            'dc_code': sample.material_lot.material.dc_code,
            'client_name': sample.material_lot.project.client.organization.name,
            'project_code': sample.material_lot.project.code,
            'lot_number': sample.material_lot.lot_number,
            'sample_code': sample.sample_code,
            'crc_code': sample.crc_code or '',
            'specification': specification_set.code,
            'outcome': outcome,
            'approver_name': approver.get_full_name(),
            'approver_email': approver.email,
            'decision_notes': decision_notes,
            'results': results_data,
            'samples_columns': [
                {
                    'sample_code': sample.sample_code,
                    'crc_code': sample.crc_code or '',
                    'physical_results': physical_results,
                    'chemical_results': chemical_results,
                }
            ],
            'chemical_specs': chemical_specs,
        }

        snapshot_bytes = json.dumps(snapshot, sort_keys=True).encode('utf-8')
        sha256 = hashlib.sha256(snapshot_bytes).hexdigest()
        snapshot['sha256_hash'] = sha256

        lab_report, _ = LaboratoryReport.objects.update_or_create(
            sample=sample,
            defaults={
                'report_number': report_number,
                'final_decision': final_decision,
                'status': ReportStatus.ISSUED,
                'report_snapshot_json': snapshot,
                'sha256_hash': sha256,
                'issued_by': approver,
                'issued_at': timezone.now(),
            },
        )

        sample.status = SampleStatus.REPORT_ISSUED
        sample.save(update_fields=['status', 'updated_at'])

        AuditEvent.objects.create(
            actor=approver,
            action=AuditAction.ISSUE_REPORT,
            entity_type='LaboratoryReport',
            entity_id=str(lab_report.id),
            summary=f"Issued Inspection Certificate {report_number} with verdict {outcome}.",
            changes_json={'report_number': report_number, 'outcome': outcome, 'sha256_hash': sha256},
        )
        from projects.vendor_notify import notify_vendor
        notify_vendor(
            sample=sample,
            title=f"Certificate released: {sample.sample_code}",
            message=f"Certificate {report_number} has been issued ({final_decision.get_outcome_display()}). "
                    "You can download it from your shipments list.",
        )
        return lab_report

    @classmethod
    @transaction.atomic
    def withdraw_laboratory_report(cls, report: LaboratoryReport, user, reason: str) -> LaboratoryReport:
        """Marks an issued certificate as withdrawn. The sealed snapshot is kept unchanged for the audit trail."""
        report = LaboratoryReport.objects.select_for_update().select_related('sample').get(id=report.id)
        if report.status != ReportStatus.ISSUED:
            raise ValidationError(f"Only an issued certificate can be withdrawn (this one is {report.status}).")
        reason = (reason or '').strip()
        if len(reason) < 10:
            raise ValidationError("Give a reason of at least 10 characters for withdrawing the certificate.")
        allowed = [RoleType.AUTHORIZED_APPROVER, RoleType.QA_REVIEWER]
        if not (getattr(user, 'is_superuser', False)
                or role_in_facility(user, allowed, report.sample.current_facility_id)):
            raise ValidationError("Only QA, an Authorized Approver or the Super Admin can withdraw a certificate.")

        report.status = ReportStatus.WITHDRAWN
        report.withdrawn_by = user
        report.withdrawn_at = timezone.now()
        report.withdrawal_reason = reason
        report.save(update_fields=['status', 'withdrawn_by', 'withdrawn_at', 'withdrawal_reason'])

        AuditEvent.objects.create(
            actor=user,
            action=AuditAction.ISSUE_REPORT,
            entity_type='LaboratoryReport',
            entity_id=str(report.id),
            summary=f"Withdrew certificate {report.report_number}: {reason}",
            changes_json={'report_number': report.report_number, 'status': 'WITHDRAWN', 'reason': reason},
        )

        from communications.services import NotificationService
        from communications.models import NotificationEventType
        for role in (RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER):
            NotificationService.notify_role(
                role,
                title=f"Certificate withdrawn: {report.report_number}",
                message=f"{report.sample.sample_code}: {reason}",
                event_type=NotificationEventType.CERTIFICATE_WITHDRAWN,
                facility_id=report.sample.current_facility_id,
                sample=report.sample,
            )
        from projects.vendor_notify import notify_vendor
        notify_vendor(
            sample=report.sample,
            title=f"Certificate withdrawn: {report.sample.sample_code}",
            message=f"Certificate {report.report_number} has been withdrawn by Danieli Corus and is no longer valid. "
                    f"Reason: {reason}",
        )
        return report

    @classmethod
    @transaction.atomic
    def issue_consolidated_crc_report(
        cls,
        *,
        project,
        samples: list,
        approver,
        specification_set,
        outcome: FinalDecisionOutcome,
        decision_notes: str,
        title: str = 'Ceramics Research Centre — Registration Form for Physical and Chemical Test Results',
    ) -> ConsolidatedReport:
        """
        Generates a multi-sample consolidated CRC certificate matching Danieli Corus's
        P004934 layout (side-by-side sample columns + DC Specifications + Chemical Analysis table).
        """
        if not samples:
            raise ValidationError("At least one sample is required to issue a Consolidated CRC Report.")

        if outcome in [FinalDecisionOutcome.DEVIATION_ACCEPTABLE, FinalDecisionOutcome.DEVIATION_NOT_ACCEPTABLE]:
            if not decision_notes or len(decision_notes.strip()) < 10:
                raise ValidationError("Mandatory justification required for technical deviations or rejections.")

        sample_columns = []
        merged_chem_specs = {}
        all_results_flat = []

        first_sample = samples[0]
        for s in samples:
            cls._verify_approver(approver, s.current_facility_id)
            if s.material_lot.project_id != project.id:
                raise ValidationError(f"Sample '{s.sample_code}' does not belong to project '{project.code}'.")

            s_results = Result.objects.filter(
                test_run__assignment__specimen__parent_sample=s,
                is_latest=True,
            ).select_related('test_method__test_definition', 'technician')
            if not s_results.exists():
                raise ValidationError(f"Sample '{s.sample_code}' has no recorded results.")
            unverified = s_results.exclude(verification_status=VerificationStatus.VERIFIED)
            if unverified.exists():
                raise ValidationError(f"Sample '{s.sample_code}' still has {unverified.count()} unverified result(s).")
            if s_results.filter(technician_id=approver.id).exists() and not approver.is_superuser:
                raise ValidationError("Approver cannot sign results they recorded themselves.")

            res_data, phys_res, chem_res, chem_specs = cls._build_sample_results_block(s, s_results, specification_set)
            merged_chem_specs.update(chem_specs)
            all_results_flat.extend(res_data)
            sample_columns.append({
                'sample_code': s.sample_code,
                'crc_code': s.crc_code or '',
                'physical_results': phys_res,
                'chemical_results': chem_res,
            })

        crc_number = f"DC-CRC-{timezone.now().year}-{_sanitize_code(project.code)}-{uuid.uuid4().hex[:6].upper()}"
        snapshot = {
            'report_number': crc_number,
            'issue_date': timezone.now().strftime('%d/%b/%Y'),
            'manufacturer_name': first_sample.material_lot.vendor.organization.name,
            'quality': first_sample.material_lot.material.name,
            'material_name': first_sample.material_lot.material.name,
            'dc_code': first_sample.material_lot.material.dc_code,
            'client_name': project.client.organization.name,
            'project_code': project.code,
            'lot_number': first_sample.material_lot.lot_number,
            'sample_code': ', '.join(s.sample_code for s in samples),
            'crc_code': ', '.join(s.crc_code or '' for s in samples),
            'specification': specification_set.code,
            'outcome': outcome,
            'approver_name': approver.get_full_name(),
            'approver_email': approver.email,
            'decision_notes': decision_notes,
            'results': all_results_flat,
            'samples_columns': sample_columns,
            'chemical_specs': merged_chem_specs,
        }

        sha256 = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode('utf-8')).hexdigest()
        snapshot['sha256_hash'] = sha256

        crc_report = ConsolidatedReport.objects.create(
            crc_number=crc_number,
            project=project,
            title=title,
            status=ReportStatus.ISSUED,
            report_snapshot_json=snapshot,
            sha256_hash=sha256,
            approved_by=approver,
            approved_at=timezone.now(),
        )
        crc_report.samples.set(samples)

        AuditEvent.objects.create(
            actor=approver,
            action=AuditAction.ISSUE_REPORT,
            entity_type='ConsolidatedReport',
            entity_id=str(crc_report.id),
            summary=f"Issued Consolidated CRC Report {crc_number} covering {len(samples)} sample(s).",
            changes_json={'crc_number': crc_number, 'sample_codes': [s.sample_code for s in samples], 'outcome': outcome},
        )
        return crc_report

    @classmethod
    def generate_pdf_buffer(cls, report_snapshot: dict, sha256_hash: str = None) -> BytesIO:
        """
        Renders an official Danieli Corus CRC-format A4 PDF certificate via ReportLab:
        - Manufacturer, Quality, DC Code, Client, Project Number, Date
        - Multi-sample Physical & Thermal properties matrix with DC Specifications column
        - Horizontal Chemical Analysis mini-table (Al2O3..P2O5) with DCTS Spec row
        - 3-Outcome Approval Tick-Boxes & SHA-256 verification seal
        """
        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=30,
            rightMargin=30,
            topMargin=30,
            bottomMargin=30,
        )

        styles = getSampleStyleSheet()
        header_style = ParagraphStyle(
            'HeaderTitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=14,
            leading=18,
            textColor=colors.HexColor('#11161d'),
        )
        sub_style = ParagraphStyle(
            'SubTitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=10,
            leading=13,
            textColor=colors.HexColor('#1f2937'),
        )
        meta_style = ParagraphStyle(
            'MetaText',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=8.5,
            leading=11.5,
            textColor=colors.HexColor('#374151'),
        )

        story = []
        story.append(Paragraph("<b>CERAMICS RESEARCH CENTRE — DANIELI CORUS INDIA</b>", header_style))
        story.append(Paragraph("Registration Form for Physical and Chemical Test Results (Procedure R-01 • ISO/IEC 17025)", meta_style))
        story.append(Spacer(1, 10))

        # CRC Header Block (Matches P004934 layout)
        overview_data = [
            ["Manufacturer Name:", report_snapshot.get('manufacturer_name', '-'), "Client:", report_snapshot.get('client_name', '-')],
            ["Quality:", report_snapshot.get('quality') or report_snapshot.get('material_name', '-'), "Project Number:", report_snapshot.get('project_code', '-')],
            ["DC Code:", report_snapshot.get('dc_code', '-') or '-', "Date:", report_snapshot.get('issue_date', '-')],
            ["Report / CRC No.:", report_snapshot.get('report_number', '-'), "Specification:", report_snapshot.get('specification', '-')],
        ]
        overview_table = Table(overview_data, colWidths=[105, 165, 95, 170])
        overview_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
            ('TEXTCOLOR', (0, 0), (-1, -1), colors.HexColor('#111827')),
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTNAME', (2, 0), (2, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ]))
        story.append(overview_table)
        story.append(Spacer(1, 12))

        # Build Physical / Mechanical / Thermal Properties Matrix (supports 1 or multiple samples side-by-side)
        samples_cols = report_snapshot.get('samples_columns') or []
        if not samples_cols:
            samples_cols = [{
                'sample_code': report_snapshot.get('sample_code', ''),
                'crc_code': report_snapshot.get('crc_code', ''),
                'physical_results': report_snapshot.get('results', []),
                'chemical_results': {},
            }]

        # Collect ordered physical parameters across all sample columns
        param_order = []
        param_meta = {}
        for col in samples_cols:
            for item in col.get('physical_results', []):
                p = item.get('parameter', '')
                if p not in param_meta:
                    param_order.append(p)
                    param_meta[p] = {
                        'unit': item.get('unit', ''),
                        'standard': item.get('standard', ''),
                        'dc_spec': item.get('dc_spec', ''),
                    }

        num_samples = len(samples_cols)
        header_row_1 = ["Sample Code", "Unit"] + [c.get('sample_code', '') for c in samples_cols] + ["DC Specifications"]
        header_row_2 = ["CRC Code", ""] + [c.get('crc_code', '') or '-' for c in samples_cols] + [""]
        phys_rows = [header_row_1, header_row_2]

        for p in param_order:
            meta = param_meta[p]
            row = [f"{p} ({meta['standard']})" if meta['standard'] else p, f"[{meta['unit']}]" if meta['unit'] else ""]
            for col in samples_cols:
                val = next((x.get('raw_value', '') for x in col.get('physical_results', []) if x.get('parameter') == p), '-')
                row.append(val)
            row.append(meta['dc_spec'] or '-')
            phys_rows.append(row)

        prop_w, unit_w, spec_w = 175, 50, 95
        sample_w = max(55, int((535 - prop_w - unit_w - spec_w) / max(1, num_samples)))
        phys_table = Table(phys_rows, colWidths=[prop_w, unit_w] + [sample_w] * num_samples + [spec_w])
        phys_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a5f')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#e2e8f0')),
            ('FONTNAME', (0, 0), (-1, 1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#94a3b8')),
            ('ROWBACKGROUNDS', (0, 2), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(phys_table)
        story.append(Spacer(1, 12))

        # Chemical Analysis Horizontal Mini-Table (if any chemical oxides are present)
        has_chem = any(col.get('chemical_results') for col in samples_cols)
        if has_chem:
            story.append(Paragraph("<b>Chemical Analysis [%]</b>", sub_style))
            story.append(Spacer(1, 4))
            chem_specs = report_snapshot.get('chemical_specs', {})
            chem_headers = ["Sample / Spec"] + CHEMICAL_OXIDE_ORDER
            spec_row = ["DCTS Spec."] + [chem_specs.get(ox, '-') for ox in CHEMICAL_OXIDE_ORDER]
            chem_rows = [chem_headers, spec_row]
            for col in samples_cols:
                chem_map = {k.upper(): v for k, v in (col.get('chemical_results') or {}).items()}
                if chem_map:
                    label = col.get('crc_code') or col.get('sample_code')
                    chem_rows.append([label] + [chem_map.get(ox.upper(), '-') for ox in CHEMICAL_OXIDE_ORDER])

            chem_col_w = [85] + [50] * len(CHEMICAL_OXIDE_ORDER)
            chem_table = Table(chem_rows, colWidths=chem_col_w)
            chem_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a5f')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#f1f5f9')),
                ('FONTNAME', (0, 0), (-1, 1), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 7.5),
                ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#94a3b8')),
                ('TOPPADDING', (0, 0), (-1, -1), 3),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ]))
            story.append(chem_table)
            story.append(Spacer(1, 12))

        # 3-Outcome CRC Approval Tick-Box Block
        outcome = report_snapshot.get('outcome', '')
        chk_spec = "[X]" if outcome == FinalDecisionOutcome.ACCORDING_TO_SPEC else "[ ]"
        chk_dev = "[X]" if outcome == FinalDecisionOutcome.DEVIATION_ACCEPTABLE else "[ ]"
        chk_rej = "[X]" if outcome == FinalDecisionOutcome.DEVIATION_NOT_ACCEPTABLE else "[ ]"

        decision_rows = [
            [f"{chk_spec}  According to specification", "APPROVED"],
            [f"{chk_dev}  Deviation acceptable", "APPROVED"],
            [f"{chk_rej}  Deviation not acceptable", "NOT APPROVED"],
        ]
        decision_table = Table(decision_rows, colWidths=[375, 160])
        decision_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(decision_table)
        story.append(Spacer(1, 10))

        effective_hash = sha256_hash or report_snapshot.get('sha256_hash') or 'PENDING'
        notes_html = (
            f"<b>Authorized Approver:</b> {report_snapshot.get('approver_name', '-')} "
            f"({report_snapshot.get('approver_email', '-')})<br/>"
            f"<b>Engineering Notes:</b> {report_snapshot.get('decision_notes', 'N/A')}<br/><br/>"
            f"<b>Digital Cryptographic Seal (SHA-256):</b><br/>{effective_hash}"
        )
        story.append(Paragraph(notes_html, meta_style))

        doc.build(story)
        buffer.seek(0)
        return buffer
