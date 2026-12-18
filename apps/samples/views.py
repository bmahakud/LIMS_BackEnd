from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponse
from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from accounts.operational_access import ScopedOperationalMixin
from accounts.mobile_auth import MobileBearerAuthenticationMixin
from accounts.models import RoleType
from audit.models import AuditEvent, AuditAction
from .models import Sample, Specimen, SamplePhoto, SampleTestChecklist, SampleStatus
from .serializers import (
    SampleSerializer, SampleCreateSerializer, SpecimenSerializer,
    SampleReceiptRequestSerializer, SpecimenPreparationRequestSerializer,
    SampleTestChecklistSerializer, SamplePhotoSerializer,
    AdvanceStatusRequestSerializer, CreateRetestRequestSerializer,
)
from .services import SampleLifecycleService


class SampleViewSet(MobileBearerAuthenticationMixin, ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = Sample.objects.select_related(
        'material_lot__material', 'material_lot__project',
        'material_lot__vendor__organization', 'current_facility',
    ).prefetch_related('specimens', 'photos', 'receipt_record', 'collection_record', 'test_checklist').all()
    facility_lookup = "current_facility_id"
    facility_attr = "current_facility.id"
    write_roles = {
        "create": (RoleType.SAMPLE_CLERK, RoleType.INSPECTOR, RoleType.LAB_MANAGER),
        "update": (RoleType.SAMPLE_CLERK, RoleType.LAB_MANAGER),
        "partial_update": (RoleType.SAMPLE_CLERK, RoleType.LAB_MANAGER),
        "record_receipt": (RoleType.SAMPLE_CLERK, RoleType.LAB_MANAGER),
        "prepare_specimens": (RoleType.LAB_TECHNICIAN, RoleType.LAB_MANAGER),
        "checklist": (RoleType.SAMPLE_CLERK, RoleType.LAB_MANAGER, RoleType.QA_REVIEWER),
        "upload_photo": (RoleType.SAMPLE_CLERK, RoleType.INSPECTOR, RoleType.LAB_TECHNICIAN, RoleType.LAB_MANAGER),
        "advance_status": (RoleType.LAB_TECHNICIAN, RoleType.LAB_MANAGER, RoleType.QA_REVIEWER, RoleType.STORAGE_CUSTODIAN),
        "spawn_retest": (RoleType.QA_REVIEWER, RoleType.LAB_MANAGER, RoleType.AUTHORIZED_APPROVER),
        "mobile_scan": (RoleType.SAMPLE_CLERK, RoleType.INSPECTOR, RoleType.LAB_TECHNICIAN, RoleType.LAB_MANAGER, RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER, RoleType.STORAGE_CUSTODIAN),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['sample_code', 'crc_code', 'qr_code_token', 'material_lot__lot_number', 'material_lot__material__name']
    ordering_fields = ['created_at', 'sample_code', 'status']

    def get_serializer_class(self):
        if self.action == 'create':
            return SampleCreateSerializer
        return SampleSerializer

    @action(detail=False, methods=['get'], url_path='lookup')
    def lookup_by_code(self, request):
        """
        Instant sample lookup by QR token, Sample Code, or CRC Code (for web & mobile scan).
        """
        code = (request.query_params.get('code') or '').strip()
        if not code:
            return Response({"detail": "Query parameter 'code' is required."}, status=status.HTTP_400_BAD_REQUEST)

        # Support scanning full QR payload string "DC-LIMS|SAMPLE:...|TOKEN:..."
        token = code
        if 'TOKEN:' in code:
            token = code.split('TOKEN:')[-1].split('|')[0].strip()

        sample = self.get_queryset().filter(
            Q(qr_code_token__iexact=token) | Q(sample_code__iexact=code) | Q(crc_code__iexact=code)
        ).first()
        if not sample:
            return Response({"detail": f"No sample found matching code '{code}'."}, status=status.HTTP_404_NOT_FOUND)
        return Response(SampleSerializer(sample).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get', 'post'], url_path='mobile-scan')
    def mobile_scan(self, request):
        """
        Shop-Floor Mobile Scanner Lookup (Phase 2 Mobile Module):
        Accepts scanned QR token or barcode string, returns complete
        intake, specimen, and checklist context with permitted mobile actions.
        """
        code = (request.data.get('code') if request.method == 'POST' else None) or request.query_params.get('code') or ''
        code = code.strip()
        if not code:
            return Response({"detail": "Scan code or QR token is required."}, status=status.HTTP_400_BAD_REQUEST)

        token = code
        if 'TOKEN:' in code:
            token = code.split('TOKEN:')[-1].split('|')[0].strip()

        sample = self.get_queryset().filter(
            Q(qr_code_token__iexact=token) | Q(sample_code__iexact=code) | Q(crc_code__iexact=code)
        ).first()

        if not sample:
            return Response({"detail": f"No registered sample found matching code '{code}'."}, status=status.HTTP_404_NOT_FOUND)

        receipt = getattr(sample, 'receipt_record', None)
        checklist = getattr(sample, 'test_checklist', None)

        allowed_actions = []
        if sample.status in (SampleStatus.REGISTERED, SampleStatus.DISPATCHED):
            allowed_actions.append('confirm_receipt')
        if sample.status in (SampleStatus.RECEIVED, SampleStatus.PREPARATION):
            allowed_actions.append('prepare_specimens')
        if sample.status != SampleStatus.STORED:
            allowed_actions.append('upload_photos')
        if not checklist:
            allowed_actions.append('configure_checklist')

        return Response({
            'sample': {
                'id': str(sample.id),
                'sample_code': sample.sample_code,
                'crc_code': sample.crc_code,
                'qr_code_token': sample.qr_code_token,
                'status': sample.status,
                'status_display': sample.get_status_display(),
                'sample_category': sample.sample_category,
                'quantity_bricks': sample.quantity_bricks,
                'sampling_date': sample.sampling_date,
                'sampled_by': sample.sampled_by,
                'material_name': sample.material_lot.material.name,
                'material_code': sample.material_lot.material.code,
                'dc_code': sample.material_lot.material.dc_code,
                'lot_number': sample.material_lot.lot_number,
                'vendor_name': sample.material_lot.vendor.organization.name,
                'project_code': sample.material_lot.project.code,
                'project_name': sample.material_lot.project.name,
                'facility_name': sample.current_facility.name,
                'is_counter_sample': sample.is_counter_sample,
                'is_retest': sample.retest_of is not None,
                'parent_sample_code': sample.retest_of.sample_code if sample.retest_of else None,
            },
            'receipt': {
                'is_received': receipt is not None,
                'packaging_condition': receipt.packaging_condition if receipt else None,
                'moisture_barrier_intact': receipt.moisture_barrier_intact if receipt else True,
                'heat_numbers_verified': receipt.heat_numbers_verified if receipt else True,
                'received_date': receipt.received_date if receipt else None,
            } if receipt else None,
            'checklist': {
                'tests_selected': checklist.tests_selected,
                'count': len(checklist.tests_selected),
            } if checklist else None,
            'specimens_count': sample.specimens.count(),
            'photos_count': sample.photos.count(),
            'allowed_actions': allowed_actions,
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='pending-intakes')
    def pending_intakes(self, request):
        """
        Returns list of samples awaiting intake receipt confirmation on shop floor.
        """
        qs = self.get_queryset().filter(status__in=[SampleStatus.REGISTERED, SampleStatus.DISPATCHED])
        return Response(SampleSerializer(qs, many=True).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='lab-reports')
    def lab_reports(self, request, pk=None):
        """
        Phase 2: per-laboratory reports for this sample, auto-merged into one
        Consolidated Sample Report (read-only, built from recorded results).
        """
        from reports.lab_breakdown import build_lab_breakdown
        sample = self.get_object()
        return Response(build_lab_breakdown(sample), status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='lab-reports/pdf')
    def lab_reports_pdf(self, request, pk=None):
        """
        PDF of one laboratory's report (?laboratory=<id>) or, without the parameter,
        the Consolidated Sample Report.
        """
        from reports.lab_breakdown import build_lab_breakdown, render_breakdown_pdf
        sample = self.get_object()
        lab_id = request.query_params.get('laboratory') or None
        pdf = render_breakdown_pdf(build_lab_breakdown(sample), laboratory_id=lab_id)
        suffix = f"LAB-{lab_id[:8]}" if lab_id else 'CONSOLIDATED'
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{sample.sample_code}_{suffix}.pdf"'
        return response

    @action(detail=True, methods=['get'], url_path='qr-label')
    def qr_label(self, request, pk=None):
        """
        Generates a printable QR code label for the sample.
        Pass ?output=png to receive raw image/png, otherwise returns JSON with base64 PNG & label fields.
        """
        sample = self.get_object()
        if request.query_params.get('output') == 'png':
            png_bytes = SampleLifecycleService.generate_qr_label_png(sample)
            response = HttpResponse(png_bytes, content_type='image/png')
            response['Content-Disposition'] = f'inline; filename="{sample.sample_code}_qr.png"'
            return response
        return Response(SampleLifecycleService.generate_qr_label_data(sample), status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post', 'put'], url_path='checklist')
    def checklist(self, request, pk=None):
        """
        Read or save the digital R-01 Page 5 13-test checklist for this sample.
        """
        sample = self.get_object()
        existing = SampleTestChecklist.objects.filter(sample=sample).first()

        if request.method == 'GET':
            if not existing:
                return Response({"detail": "Checklist not yet configured for this sample."}, status=status.HTTP_404_NOT_FOUND)
            return Response(SampleTestChecklistSerializer(existing).data, status=status.HTTP_200_OK)

        serializer = SampleTestChecklistSerializer(existing, data=request.data, partial=(existing is not None))
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        saved = serializer.save(sample=sample, created_by=existing.created_by if existing else request.user)
        AuditEvent.objects.create(
            actor=request.user,
            action=AuditAction.CHECKLIST,
            entity_type='SampleTestChecklist',
            entity_id=str(saved.id),
            summary=f"Saved R-01 digital checklist for {sample.sample_code} ({len(saved.tests_selected)} tests).",
            changes_json={
                'tests_selected': saved.tests_selected,
                'preset_key': saved.preset_key,
                'additional_tests': saved.additional_tests,
                'additional_tests_reason': saved.additional_tests_reason,
            },
        )
        return Response(
            SampleTestChecklistSerializer(saved).data,
            status=status.HTTP_200_OK if existing else status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['post'], url_path='photos', parser_classes=[MultiPartParser, FormParser, JSONParser])
    def upload_photo(self, request, pk=None):
        """
        Attaches an intake or damage photograph (uploaded file or URL) to the sample.
        """
        sample = self.get_object()
        serializer = SamplePhotoSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        if not serializer.validated_data.get('image') and not serializer.validated_data.get('image_url'):
            return Response({"detail": "Provide either an uploaded 'image' file or 'image_url'."}, status=status.HTTP_400_BAD_REQUEST)

        photo = serializer.save(sample=sample)
        return Response(SamplePhotoSerializer(photo).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='receipt')
    def record_receipt(self, request, pk=None):
        sample = self.get_object()
        req_serializer = SampleReceiptRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = req_serializer.validated_data
        try:
            SampleLifecycleService.record_receipt(
                sample=sample,
                user=request.user,
                packaging_condition=data['packaging_condition'],
                moisture_barrier_intact=data['moisture_barrier_intact'],
                heat_numbers_verified=data['heat_numbers_verified'],
                remarks=data.get('remarks', ''),
            )
            sample.refresh_from_db()
            return Response(SampleSerializer(sample).data, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='prepare-specimens')
    def prepare_specimens(self, request, pk=None):
        sample = self.get_object()
        req_serializer = SpecimenPreparationRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = req_serializer.validated_data
        dims = {
            'length': data.get('length_mm'),
            'width': data.get('width_mm'),
            'height': data.get('height_mm'),
        }
        try:
            specimens = SampleLifecycleService.prepare_child_specimens(
                sample=sample,
                count=data['count'],
                geometry=data['geometry'],
                dimensions=dims,
                actor=request.user,
            )
            return Response(SpecimenSerializer(specimens, many=True).data, status=status.HTTP_201_CREATED)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='advance-status')
    def advance_status(self, request, pk=None):
        sample = self.get_object()
        req_serializer = AdvanceStatusRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            updated = SampleLifecycleService.advance_status(
                sample=sample,
                new_status=req_serializer.validated_data['status'],
                actor=request.user,
            )
            return Response(SampleSerializer(updated).data, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='retest')
    def spawn_retest(self, request, pk=None):
        """
        Creates a linked retest record (e.g. 87563-RT1) preserving original sample history.
        """
        sample = self.get_object()
        req_serializer = CreateRetestRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            retest_sample = SampleLifecycleService.create_retest_sample(
                original_sample=sample,
                actor=request.user,
                reason=req_serializer.validated_data['reason'],
            )
            assigned_tech_id = request.data.get('assigned_technician_id')
            if assigned_tech_id:
                from accounts.models import User
                from communications.models import Notification, NotificationEventType
                tech = User.objects.filter(id=assigned_tech_id, is_active=True).first()
                if tech:
                    Notification.objects.create(
                        recipient=tech,
                        title=f"Re-Test Assigned: {retest_sample.sample_code}",
                        message=(
                            f"QA assigned re-test for {sample.sample_code} ({retest_sample.sample_code}). "
                            f"Reason: {req_serializer.validated_data['reason']}"
                        ),
                        event_type=NotificationEventType.RETEST_SPAWNED,
                        sample=retest_sample,
                    )
            return Response(SampleSerializer(retest_sample).data, status=status.HTTP_201_CREATED)
        except ValidationError as e:
            return Response({"detail": str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)


class SpecimenViewSet(ScopedOperationalMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Specimen.objects.select_related('parent_sample').all()
    serializer_class = SpecimenSerializer
    facility_lookup = 'parent_sample__current_facility_id'
    facility_attr = 'parent_sample.current_facility_id'
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter]
    search_fields = ['specimen_code', 'parent_sample__sample_code']
