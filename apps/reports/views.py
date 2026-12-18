from django.core.exceptions import ValidationError
from .esignature import ESignatureError, check_signature, record_signature
from django.http import HttpResponse
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from accounts.operational_access import ScopedOperationalMixin, authorized_facility_ids
from accounts.models import RoleType
from organizations.models import Facility
from projects.models import Project
from samples.models import Sample
from test_catalogue.models import SpecificationSet
from .models import LaboratoryReport, ConsolidatedReport
from .serializers import (
    LaboratoryReportSerializer, ConsolidatedReportSerializer,
    IssueReportRequestSerializer, IssueConsolidatedCRCRequestSerializer,
)
from .services import ReportingService


class LaboratoryReportViewSet(ScopedOperationalMixin, viewsets.ReadOnlyModelViewSet):
    queryset = LaboratoryReport.objects.select_related('sample', 'issued_by').all()
    serializer_class = LaboratoryReportSerializer
    facility_lookup = "sample__current_facility_id"
    facility_attr = "sample.current_facility_id"
    write_roles = {
        "issue_report": (RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER, RoleType.SUPER_ADMIN),
        "withdraw": (RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER, RoleType.SUPER_ADMIN),
    }
    permission_classes = ScopedOperationalMixin.permission_classes

    @action(detail=False, methods=['post'], url_path='issue')
    def issue_report(self, request):
        req_serializer = IssueReportRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = req_serializer.validated_data
        try:
            sample = Sample.objects.get(id=data['sample_id'])
            spec_set = SpecificationSet.objects.get(id=data['specification_set_id'])
        except Exception:
            return Response({"detail": "Sample or SpecificationSet not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            signed = check_signature(request)
        except ESignatureError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            report = ReportingService.issue_laboratory_report(
                sample=sample,
                approver=request.user,
                outcome=data['outcome'],
                decision_notes=data['decision_notes'],
                specification_set=spec_set,
            )
            if signed:
                record_signature(
                    request,
                    meaning=f"Final decision {data['outcome']} — issue of report {report.report_number}",
                    entity_type='LaboratoryReport', entity_id=report.id,
                    summary=f"{data['outcome']} for {sample.sample_code} ({report.report_number})",
                )
            return Response(LaboratoryReportSerializer(report).data, status=status.HTTP_201_CREATED)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='withdraw')
    def withdraw(self, request, pk=None):
        """Withdraw an issued certificate (reason + e-signature). The sealed record is kept for audit."""
        report = self.get_object()
        if not request.data.get('signature_password'):
            return Response({"detail": "E-signature required: re-enter your password to withdraw the certificate."},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            check_signature(request)
        except ESignatureError as e:
            return Response({"detail": str(e).replace('Nothing was issued.', 'Nothing was changed.')},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            report = ReportingService.withdraw_laboratory_report(report, request.user, request.data.get('reason', ''))
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)
        record_signature(
            request,
            meaning=f"Withdrawal of certificate {report.report_number}",
            entity_type='LaboratoryReport', entity_id=report.id,
            summary=f"Withdrew {report.report_number}: {report.withdrawal_reason}",
        )
        return Response(LaboratoryReportSerializer(report).data)

    @action(detail=True, methods=['get'], url_path='pdf')
    def download_pdf(self, request, pk=None):
        report = self.get_object()
        buffer = ReportingService.generate_pdf_buffer(report.report_snapshot_json, sha256_hash=report.sha256_hash)
        response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{report.report_number}.pdf"'
        return response


class ConsolidatedReportViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ConsolidatedReport.objects.select_related('project', 'approved_by').prefetch_related('samples').all()
    serializer_class = ConsolidatedReportSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        ids = authorized_facility_ids(self.request.user)
        queryset = super().get_queryset()
        if not ids:
            return queryset.none()
        foreign_facilities = Facility.objects.exclude(id__in=ids).values_list('id', flat=True)
        return queryset.filter(samples__current_facility_id__in=ids).exclude(
            samples__current_facility_id__in=foreign_facilities
        ).distinct()

    @action(detail=False, methods=['post'], url_path='issue')
    def issue_crc(self, request):
        req_serializer = IssueConsolidatedCRCRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = req_serializer.validated_data
        try:
            project = Project.objects.select_related('client__organization').get(id=data['project_id'])
            spec_set = SpecificationSet.objects.get(id=data['specification_set_id'])
        except Exception:
            return Response({"detail": "Project or SpecificationSet not found."}, status=status.HTTP_404_NOT_FOUND)

        samples = list(
            Sample.objects.filter(id__in=data['sample_ids']).select_related(
                'material_lot__material', 'material_lot__vendor__organization', 'material_lot__project'
            )
        )
        if len(samples) != len(set(data['sample_ids'])):
            return Response({"detail": "One or more requested samples were not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            signed = check_signature(request)
        except ESignatureError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            crc = ReportingService.issue_consolidated_crc_report(
                project=project,
                samples=samples,
                approver=request.user,
                specification_set=spec_set,
                outcome=data['outcome'],
                decision_notes=data['decision_notes'],
                title=data['title'],
            )
            if signed:
                record_signature(
                    request,
                    meaning=f"Final decision {data['outcome']} — issue of consolidated CRC {crc.crc_number}",
                    entity_type='ConsolidatedReport', entity_id=crc.id,
                    summary=f"{data['outcome']} for {len(samples)} sample(s) ({crc.crc_number})",
                )
            return Response(ConsolidatedReportSerializer(crc).data, status=status.HTTP_201_CREATED)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['get'], url_path='pdf')
    def download_pdf(self, request, pk=None):
        crc = self.get_object()
        buffer = ReportingService.generate_pdf_buffer(crc.report_snapshot_json, sha256_hash=crc.sha256_hash)
        response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{crc.crc_number}.pdf"'
        return response

    @action(detail=True, methods=['get', 'post'], url_path='erp-sync')
    def erp_sync(self, request, pk=None):
        """
        Phase 3 ERP/SAP Integration Hook:
        Builds standardized ERP material-lot release payload for an issued CRC certificate
        and dispatches it to ERP_WEBHOOK_URL if configured.
        """
        import json
        import urllib.request
        from django.conf import settings
        from audit.models import AuditEvent, AuditAction

        crc = self.get_object()
        snap = crc.report_snapshot_json or {}
        outcome = snap.get('outcome') or 'APPROVED'
        release_status = 'UNRESTRICTED_RELEASE' if outcome in ('APPROVED', 'ACCORDING_TO_SPEC') else (
            'CONDITIONAL_RELEASE' if outcome == 'DEVIATION_ACCEPTABLE' else 'BLOCKED_RETURN'
        )
        payload = {
            'erp_event': 'LIMS_CRC_QUALITY_DECISION',
            'crc_number': crc.crc_number,
            'project_code': crc.project.code,
            'project_name': crc.project.name,
            'client_name': crc.project.client.organization.name if crc.project.client else '',
            'outcome': outcome,
            'erp_release_status': release_status,
            'issued_at': crc.issued_at.isoformat() if crc.issued_at else None,
            'sha256_hash': crc.sha256_hash,
            'samples': [
                {
                    'sample_code': s.sample_code,
                    'crc_code': s.crc_code,
                    'lot_number': s.material_lot.lot_number,
                    'material_code': s.material_lot.material.code,
                    'dc_code': s.material_lot.material.dc_code,
                }
                for s in crc.samples.select_related('material_lot__material').all()
            ],
        }

        dispatched = False
        webhook_url = getattr(settings, 'ERP_WEBHOOK_URL', None)
        if request.method == 'POST' and webhook_url:
            req = urllib.request.Request(
                webhook_url,
                data=json.dumps(payload).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            try:
                with urllib.request.urlopen(req, timeout=8):
                    dispatched = True
            except Exception as exc:
                return Response(
                    {'detail': f'ERP webhook dispatch failed: {exc}', 'payload': payload},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

        if request.method == 'POST':
            AuditEvent.objects.create(
                actor=request.user,
                action=AuditAction.UPDATE,
                entity_type='ConsolidatedReport',
                entity_id=str(crc.id),
                after_json={'erp_sync': release_status, 'webhook_dispatched': dispatched},
            )

        return Response({
            'dispatched_to_webhook': dispatched,
            'webhook_configured': bool(webhook_url),
            'payload': payload,
        }, status=status.HTTP_200_OK)
