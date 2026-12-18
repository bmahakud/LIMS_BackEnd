"""
Phase 2 — "Per-lab reports + consolidation".

Each laboratory (Physical, Chemical, Mechanical, Thermal ...) gets its own report built
from the results its work orders produced, and all lab reports are merged automatically
into one Consolidated Sample Report keyed by the Sample ID.

Read-only: built live from existing Result / WorkOrder / QAReview / FinalDecision records.
Nothing is stored, so the existing issued LaboratoryReport / CRC certificates are untouched.
"""
from collections import OrderedDict
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from quality.models import FinalDecision, QAReview
from quality.services import SpecificationService
from results.models import Result, VerificationStatus
from .services import _format_limit_spec

UNASSIGNED_LAB = {'id': 'unassigned', 'code': 'N/A', 'name': 'Unassigned Laboratory'}


def _resolve_spec_set(sample, results):
    decision = FinalDecision.objects.filter(sample=sample).select_related('specification_set').first()
    if decision and decision.specification_set_id:
        return decision.specification_set
    review = (
        QAReview.objects.filter(result__in=results)
        .select_related('specification_limit__specification_set')
        .order_by('-reviewed_at')
        .first()
    )
    return review.specification_limit.specification_set if review else None


def build_lab_breakdown(sample) -> dict:
    results = list(
        Result.objects.filter(test_run__assignment__specimen__parent_sample=sample, is_latest=True)
        .select_related(
            'test_method__test_definition', 'technician',
            'test_run__instrument__laboratory', 'test_run__assignment__work_order__laboratory',
        )
        .order_by('recorded_at')
    )
    spec_set = _resolve_spec_set(sample, results)

    latest_review = {}
    for review in QAReview.objects.filter(result__in=results).order_by('reviewed_at'):
        latest_review[review.result_id] = review  # last one wins

    labs = OrderedDict()
    for r in results:
        work_order = r.test_run.assignment.work_order
        lab = getattr(work_order, 'laboratory', None) or getattr(r.test_run.instrument, 'laboratory', None)
        key = str(lab.id) if lab else UNASSIGNED_LAB['id']
        if key not in labs:
            labs[key] = {
                'laboratory_id': key,
                'laboratory_code': lab.code if lab else UNASSIGNED_LAB['code'],
                'laboratory_name': lab.name if lab else UNASSIGNED_LAB['name'],
                'work_orders': [],
                'results': [],
            }
        entry = labs[key]
        if work_order and work_order.order_number not in entry['work_orders']:
            entry['work_orders'].append(work_order.order_number)

        limit = SpecificationService.find_matching_limit(r, spec_set, sample) if spec_set else None
        review = latest_review.get(r.id)
        entry['results'].append({
            'parameter': r.parameter_code,
            'test_name': getattr(r.test_method.test_definition, 'name', '') if r.test_method_id else '',
            'standard': r.test_method.standard_code if r.test_method_id else '',
            'value': r.raw_input_text,
            'unit': r.unit,
            'dc_spec': _format_limit_spec(limit),
            'evaluation': review.evaluation_status if review else 'NOT_EVALUATED',
            'verified': r.verification_status == VerificationStatus.VERIFIED,
            'technician': r.technician.get_full_name() or r.technician.email,
            'instrument': r.test_run.instrument.asset_tag if r.test_run.instrument_id else '',
            'recorded_at': r.recorded_at.isoformat(),
        })

    for entry in labs.values():
        rows = entry['results']
        entry['results_count'] = len(rows)
        entry['all_verified'] = bool(rows) and all(x['verified'] for x in rows)
        entry['status'] = 'COMPLETE' if entry['all_verified'] else 'IN_PROGRESS'

    decision = FinalDecision.objects.filter(sample=sample).select_related('approver').first()
    lot = sample.material_lot
    return {
        'sample': {
            'id': str(sample.id),
            'sample_code': sample.sample_code,
            'crc_code': sample.crc_code or '',
            'status': sample.status,
            'manufacturer': lot.vendor.organization.name,
            'quality': lot.material.name,
            'dc_code': lot.material.dc_code,
            'client': lot.project.client.organization.name,
            'project_code': lot.project.code,
            'lot_number': lot.lot_number,
        },
        'specification': spec_set.code if spec_set else None,
        'laboratories': list(labs.values()),
        'consolidated': {
            'laboratories_count': len(labs),
            'results_count': len(results),
            'all_laboratories_complete': bool(labs) and all(l['status'] == 'COMPLETE' for l in labs.values()),
            'final_decision': {
                'outcome': decision.outcome,
                'outcome_display': decision.get_outcome_display(),
                'approver': decision.approver.get_full_name() or decision.approver.email,
                'notes': decision.decision_notes,
            } if decision else None,
        },
        'generated_at': timezone.now().isoformat(),
    }


def render_breakdown_pdf(breakdown: dict, laboratory_id: str | None = None) -> bytes:
    """laboratory_id given -> that lab's report; otherwise the Consolidated Sample Report."""
    labs = breakdown['laboratories']
    if laboratory_id:
        labs = [l for l in labs if l['laboratory_id'] == str(laboratory_id)]
    s = breakdown['sample']

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    styles = getSampleStyleSheet()
    small = ParagraphStyle('small', parent=styles['Normal'], fontSize=8, leading=10)
    story = []

    title = (
        f"Laboratory Report — {labs[0]['laboratory_name']}" if laboratory_id and labs
        else 'Consolidated Sample Report'
    )
    story.append(Paragraph('DANIELI CORUS — Refractory Testing Laboratory', styles['Heading2']))
    story.append(Paragraph(title, styles['Heading3']))
    header = [
        ['Manufacturer', s['manufacturer'], 'Quality', s['quality']],
        ['DC Code', s['dc_code'] or '', 'Client', s['client']],
        ['Project Number', s['project_code'], 'Lot', s['lot_number']],
        ['Sample Code', s['sample_code'], 'CRC Code', s['crc_code']],
        ['Specification', breakdown['specification'] or '—', 'Date', timezone.now().strftime('%d/%b/%Y')],
    ]
    t = Table(header, colWidths=[85, 175, 70, 175])
    t.setStyle(TableStyle([
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#F2F2F2')),
        ('BACKGROUND', (2, 0), (2, -1), colors.HexColor('#F2F2F2')),
    ]))
    story += [t, Spacer(1, 10)]

    if not labs:
        story.append(Paragraph('No results recorded for this laboratory yet.', styles['Normal']))
    for lab in labs:
        story.append(Paragraph(
            f"<b>{lab['laboratory_name']}</b> ({lab['laboratory_code']}) — {lab['status'].replace('_', ' ').title()}"
            f" — Work orders: {', '.join(lab['work_orders']) or '—'}",
            small,
        ))
        rows = [['Parameter', 'Standard', 'Result', 'Unit', 'DC Spec', 'QA', 'Verified', 'Instrument']]
        for r in lab['results']:
            rows.append([
                r['parameter'], r['standard'], r['value'], r['unit'], r['dc_spec'],
                r['evaluation'].replace('_', ' ').title(), 'Yes' if r['verified'] else 'No', r['instrument'],
            ])
        rt = Table(rows, repeatRows=1, colWidths=[60, 70, 55, 45, 70, 75, 45, 85])
        rt.setStyle(TableStyle([
            ('FONTSIZE', (0, 0), (-1, -1), 7.5),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#171717')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ]))
        story += [Spacer(1, 3), rt, Spacer(1, 10)]

    if not laboratory_id:
        fd = breakdown['consolidated']['final_decision']
        story.append(Paragraph(
            f"<b>Final decision:</b> {fd['outcome_display']} — Approver: {fd['approver']}" if fd
            else '<b>Final decision:</b> pending QA approval',
            styles['Normal'],
        ))
    story.append(Spacer(1, 8))
    story.append(Paragraph(
        'Generated from LIMS records. This working report is not a test certificate; '
        'the issued CRC report remains the controlled document.',
        small,
    ))
    doc.build(story)
    return buf.getvalue()
