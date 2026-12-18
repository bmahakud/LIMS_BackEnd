from uuid import UUID
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from accounts.operational_access import authorized_facility_ids
from rest_framework.views import APIView
from rest_framework.response import Response
from accounts.models import User, RoleType
from accounts.permissions import HasActiveLimsAccess
from laboratory.models import Instrument
from samples.models import Sample, SampleStatus
from work_orders.models import WorkOrder, WorkOrderStatus
from quality.models import FinalDecision, FinalDecisionOutcome, QAReview, Deviation, SpecificationEvaluationStatus
from reports.models import LaboratoryReport, ReportStatus
from results.models import TestRun
from audit.models import AuditEvent


class DashboardStatsView(APIView):
    """
    Returns authentic database-calculated statistics for active LIMS operations
    tailored to the caller's authorized role and facility context.
    Zero fabricated metrics.
    """
    permission_classes = [HasActiveLimsAccess]

    TREND_MONTHS = 6

    @classmethod
    def _monthly_trends(cls, sample_qs, decisions_qs, allowed_facilities):
        """
        Phase 3 KPI trends: per calendar month (last 6) — samples registered, certificates
        issued, average TAT and QA rejection rate. Months without data report None, never
        a placeholder value.
        """
        from datetime import datetime
        from django.utils import timezone

        now = timezone.localtime()
        months = []
        year, month = now.year, now.month
        for _ in range(cls.TREND_MONTHS):
            months.append((year, month))
            month -= 1
            if month == 0:
                year, month = year - 1, 12
        months.reverse()

        tz = timezone.get_current_timezone()
        trends = []
        for y, m in months:
            start = timezone.make_aware(datetime(y, m, 1), tz)
            end = timezone.make_aware(datetime(y + (m // 12), (m % 12) + 1, 1), tz)

            issued = LaboratoryReport.objects.filter(
                status=ReportStatus.ISSUED,
                sample__current_facility_id__in=allowed_facilities,
                issued_at__gte=start, issued_at__lt=end,
            ).select_related('sample')
            tat_days = [max((r.issued_at.date() - r.sample.created_at.date()).days, 1) for r in issued]

            month_decisions = decisions_qs.filter(decided_at__gte=start, decided_at__lt=end)
            decided = month_decisions.count()
            rejected = month_decisions.filter(outcome=FinalDecisionOutcome.DEVIATION_NOT_ACCEPTABLE).count()

            trends.append({
                'month': f"{y:04d}-{m:02d}",
                'label': start.strftime('%b %Y'),
                'samples_registered': sample_qs.filter(created_at__gte=start, created_at__lt=end).count(),
                'certificates_issued': len(tat_days),
                'average_tat_days': round(sum(tat_days) / len(tat_days), 1) if tat_days else None,
                'decisions': decided,
                'rejected': rejected,
                'rejection_rate_pct': round(rejected / decided * 100, 1) if decided else None,
            })
        return trends

    def get(self, request, *args, **kwargs):
        user = request.user
        facility_id = request.query_params.get('facility_id')
        allowed_facilities = authorized_facility_ids(user)
        if not allowed_facilities:
            raise PermissionDenied("An active facility membership is required.")
        if facility_id:
            try:
                selected = str(UUID(facility_id))
            except (TypeError, ValueError):
                raise ValidationError({"facility_id": "Invalid facility identifier."})
            if selected not in allowed_facilities:
                raise PermissionDenied("Facility is outside your authorized scope.")
            allowed_facilities = {selected}

        sample_qs = Sample.objects.filter(current_facility_id__in=allowed_facilities)
        wo_qs = WorkOrder.objects.filter(laboratory__facility_id__in=allowed_facilities)

        # Operational metrics
        total_samples = sample_qs.count()
        samples_received = sample_qs.filter(status=SampleStatus.RECEIVED).count()
        samples_testing = sample_qs.filter(status__in=[SampleStatus.PREPARATION, SampleStatus.TESTING]).count()
        samples_held = sample_qs.filter(status=SampleStatus.HELD_DAMAGED).count()
        samples_approved = sample_qs.filter(status=SampleStatus.REPORT_ISSUED).count()
        samples_stored = sample_qs.filter(status=SampleStatus.STORED).count()
        samples_registered = sample_qs.filter(status=SampleStatus.REGISTERED).count()

        active_work_orders = wo_qs.exclude(status=WorkOrderStatus.COMPLETED).count()
        reports_issued = LaboratoryReport.objects.filter(status=ReportStatus.ISSUED, sample__current_facility_id__in=allowed_facilities).count()
        deviations_count = Deviation.objects.filter(qa_review__result__test_run__assignment__work_order__laboratory__facility_id__in=allowed_facilities).count()

        # Role-specific real query stats
        today = timezone.localdate()
        expired_instruments = Instrument.objects.filter(
            laboratory__facility_id__in=allowed_facilities,
            next_calibration_due__lt=today,
        ).count()
        role_stats = {
            "users_total": 0,
            "users_active": 0,
            "audit_events_recent": 0,
            "results_pending_qa": QAReview.objects.filter(evaluation_status=SpecificationEvaluationStatus.NEEDS_REVIEW, result__test_run__assignment__work_order__laboratory__facility_id__in=allowed_facilities).count(),
            "decisions_pending_approver": sample_qs.filter(final_qa_decision__isnull=True, status=SampleStatus.QA_REVIEW).count(),
            "draft_reports": LaboratoryReport.objects.filter(status=ReportStatus.DRAFT, sample__current_facility_id__in=allowed_facilities).count(),
            "samples_in_storage": samples_stored,
            "instruments_calibration_expired": expired_instruments,
            "technician_assigned_wos": wo_qs.filter(assignments__assigned_technician=user).distinct().exclude(status=WorkOrderStatus.COMPLETED).count(),
        }

        if user.memberships.filter(is_active=True, role__role_type=RoleType.SUPER_ADMIN, organization__is_active=True, facility_id__in=allowed_facilities).exists():
            orgs = user.memberships.filter(is_active=True, role__role_type=RoleType.SUPER_ADMIN).values_list('organization_id', flat=True)
            role_stats["users_total"] = User.objects.filter(memberships__organization_id__in=orgs).distinct().count()
            role_stats["users_active"] = User.objects.filter(is_active=True, memberships__organization_id__in=orgs).distinct().count()
            role_stats["audit_events_recent"] = AuditEvent.objects.filter(actor__memberships__organization_id__in=orgs).distinct().count()

        # Phase 2 Turnaround Time (TAT) Metrics
        issued_reports = LaboratoryReport.objects.filter(
            status=ReportStatus.ISSUED,
            sample__current_facility_id__in=allowed_facilities,
            issued_at__isnull=False,
        ).select_related('sample')

        tat_days_list = []
        for rep in issued_reports[:100]:
            delta = (rep.issued_at.date() - rep.sample.created_at.date()).days
            tat_days_list.append(max(delta, 1))

        # None = no certificate issued yet (shown as "No data" instead of a placeholder value)
        avg_tat = round(sum(tat_days_list) / len(tat_days_list), 1) if tat_days_list else None
        sla_target = 7.0
        on_time = sum(1 for d in tat_days_list if d <= sla_target)
        sla_compliance = round((on_time / len(tat_days_list)) * 100, 1) if tat_days_list else None

        # Phase 3 KPI Analytics: Rejection Rate, Vendor Scorecard, Instrument Utilisation
        decisions_qs = FinalDecision.objects.filter(sample__current_facility_id__in=allowed_facilities)
        total_decisions = decisions_qs.count()
        rejected_decisions = decisions_qs.filter(outcome=FinalDecisionOutcome.DEVIATION_NOT_ACCEPTABLE).count()
        rejection_rate_pct = round((rejected_decisions / total_decisions) * 100, 1) if total_decisions else 0.0

        vendor_rows = (
            sample_qs.values('material_lot__vendor__organization__name')
            .annotate(
                total=Count('id'),
                approved=Count(
                    'id',
                    filter=Q(
                        final_qa_decision__outcome__in=[
                            FinalDecisionOutcome.ACCORDING_TO_SPEC,
                            FinalDecisionOutcome.DEVIATION_ACCEPTABLE,
                        ]
                    ),
                ),
            )
            .order_by('-total')[:5]
        )
        vendor_scorecard = [
            {
                'vendor_name': row['material_lot__vendor__organization__name'] or 'Unknown Vendor',
                'total_samples': row['total'],
                'approved_samples': row['approved'],
                'pass_rate_pct': round((row['approved'] / row['total']) * 100, 1) if row['total'] else 0.0,
            }
            for row in vendor_rows
        ]

        inst_rows = (
            Instrument.objects.filter(laboratory__facility_id__in=allowed_facilities)
            .annotate(runs_count=Count('runs'))
            .order_by('-runs_count', 'asset_tag')[:5]
        )
        instrument_utilization = [
            {
                'asset_tag': inst.asset_tag,
                'name': inst.name,
                'runs_count': inst.runs_count,
                'is_operational': inst.is_operational,
            }
            for inst in inst_rows
        ]

        monthly_trends = self._monthly_trends(sample_qs, decisions_qs, allowed_facilities)

        return Response({
            "samples": {
                "total": total_samples,
                "awaiting_receipt": samples_registered,
                "received": samples_received,
                "in_testing": samples_testing,
                "held_damaged": samples_held,
                "approved": samples_approved,
                "archived": samples_stored
            },
            "work_orders": {
                "active": active_work_orders,
                "total": wo_qs.count()
            },
            "quality": {
                "deviations_recorded": deviations_count,
                "reports_issued": reports_issued
            },
            "turnaround_time": {
                "average_tat_days": avg_tat,
                "sla_target_days": sla_target,
                "sla_compliance_pct": sla_compliance,
                "reports_measured": len(tat_days_list),
            },
            "phase3_kpis": {
                "rejection_rate_pct": rejection_rate_pct,
                "total_decisions": total_decisions,
                "rejected_decisions": rejected_decisions,
                "vendor_scorecard": vendor_scorecard,
                "instrument_utilization": instrument_utilization,
                "monthly_trends": monthly_trends,
            },
            "role_stats": role_stats
        })
