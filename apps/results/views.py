from django.utils import timezone
from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError as DRFValidationError
from rest_framework.response import Response
from accounts.operational_access import ScopedOperationalMixin, role_in_facility
from accounts.models import RoleType
from audit.models import AuditEvent, AuditAction
from samples.models import SampleStatus
from .models import TestRun, Measurement, Result, ResultVerification, RetestRequest, VerificationStatus
from .serializers import (
    TestRunSerializer, MeasurementSerializer, ResultSerializer,
    RetestRequestSerializer, CalculateRunRequestSerializer,
)
from decimal import Decimal
from .services import CalculationRegistry, HardwareAdapterService


class TestRunViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = TestRun.objects.select_related(
        'assignment__specimen', 'instrument', 'technician'
    ).prefetch_related('measurements', 'results').all()
    serializer_class = TestRunSerializer
    facility_lookup = "assignment__work_order__laboratory__facility_id"
    facility_attr = "assignment.work_order.laboratory.facility_id"
    cross_facility_attrs = ("instrument.laboratory.facility_id",)
    final_sample_attr = "assignment.specimen.parent_sample"
    write_roles = {
        "create": (RoleType.LAB_TECHNICIAN,),
        "update": (RoleType.LAB_TECHNICIAN,),
        "partial_update": (RoleType.LAB_TECHNICIAN,),
        "calculate": (RoleType.LAB_TECHNICIAN,),
        "xrf_import": (RoleType.LAB_TECHNICIAN,),
        "balance_feed": (RoleType.LAB_TECHNICIAN,),
        "ccs_machine": (RoleType.LAB_TECHNICIAN,),
        "thermal_conductivity": (RoleType.LAB_TECHNICIAN,),
        "rul_creep": (RoleType.LAB_TECHNICIAN,),
        "dilatometer": (RoleType.LAB_TECHNICIAN,),
    }
    permission_classes = ScopedOperationalMixin.permission_classes

    def get_queryset(self):
        from work_orders.list_filters import apply_job_filters
        queryset = apply_job_filters(super().get_queryset(), self.request, prefix='assignment__')
        assignment = self.request.query_params.get('assignment')
        if assignment is not None:
            from work_orders.list_filters import _uuid
            aid = _uuid(assignment)
            queryset = queryset.filter(assignment_id=aid) if aid else queryset.none()
        return queryset

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        assignment = serializer.validated_data['assignment']
        if assignment.assigned_technician_id != self.request.user.id:
            raise PermissionDenied('Test runs must be performed by their assigned technician.')
        instrument = serializer.validated_data['instrument']
        if not instrument.is_operational or not instrument.is_calibration_valid:
            raise DRFValidationError({
                'instrument': (
                    f"Instrument '{instrument.asset_tag}' is unavailable or its calibration expired "
                    f"({instrument.next_calibration_due}). Testing blocked per ISO/IEC 17025."
                )
            })
        existing_runs = TestRun.objects.filter(assignment=assignment).order_by('-run_number')
        next_run_number = (existing_runs.first().run_number + 1) if existing_runs.exists() else 1
        serializer.save(technician=self.request.user, run_number=next_run_number)

    @action(detail=True, methods=['post'], url_path='calculate')
    def calculate(self, request, pk=None):
        """
        Accepts raw bench inputs (m1/m2/m3 for AP_BD, Fmax/Area for CCS, L0/L1 for PLC, etc.),
        saves immutable Measurement records, runs deterministic ISO formulas, and creates Result records.
        """
        test_run = self.get_object()
        if test_run.technician_id != request.user.id:
            raise PermissionDenied('Only the assigned technician can calculate results for this run.')
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')

        req_serializer = CalculateRunRequestSerializer(data=request.data)
        if not req_serializer.is_valid():
            return Response(req_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            results = CalculationRegistry.execute_and_record_calculation(
                test_run=test_run,
                formula=req_serializer.validated_data['formula'],
                inputs=req_serializer.validated_data['inputs'],
                technician=request.user,
            )
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except (ValueError, KeyError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='xrf-import')
    def xrf_import(self, request, pk=None):
        """
        Phase 2 XRF Instrument File / API Adapter:
        Direct ingestion of WD-XRF spectrometer oxide percentages without manual typing.
        """
        test_run = self.get_object()
        if test_run.technician_id != request.user.id:
            raise PermissionDenied('Only the assigned technician can import instrument readings for this run.')
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')

        oxides = request.data.get('oxides')
        if not oxides or not isinstance(oxides, dict):
            return Response(
                {"detail": "Provide an 'oxides' dictionary e.g. {'SiO2': 96.2, 'Al2O3': 0.35, 'Fe2O3': 0.82}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            results = HardwareAdapterService.import_xrf_export(test_run, oxides, request.user)
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='balance-feed')
    def balance_feed(self, request, pk=None):
        """
        Phase 2 Analytical Weighing Balance Serial/USB Adapter:
        Direct ingestion of dry, soaked, and hydrostatic weights for ISO 5017 AP/BD calculations.
        """
        test_run = self.get_object()
        if test_run.technician_id != request.user.id:
            raise PermissionDenied('Only the assigned technician can record balance readings for this run.')
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')

        for field in ['dry_mass_g', 'soaked_mass_g', 'hydrostatic_mass_g']:
            if field not in request.data:
                return Response({"detail": f"Field '{field}' is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            results = HardwareAdapterService.ingest_balance_reading(
                test_run=test_run,
                dry_mass_g=Decimal(str(request.data['dry_mass_g'])),
                soaked_mass_g=Decimal(str(request.data['soaked_mass_g'])),
                hydrostatic_mass_g=Decimal(str(request.data['hydrostatic_mass_g'])),
                water_density=Decimal(str(request.data.get('water_density_g_cm3', '1.000'))),
                bd_unit=request.data.get('bd_unit', 'kg/m3'),
                technician=request.user,
            )
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='ccs-machine')
    def ccs_machine(self, request, pk=None):
        """
        Phase 2 Cold Crushing Strength (CCS) PLC Press Adapter:
        Direct pull of load frame peak force kN and cross-sectional area mm2.
        """
        test_run = self.get_object()
        if test_run.technician_id != request.user.id:
            raise PermissionDenied('Only the assigned technician can record machine data for this run.')
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')

        for field in ['peak_load_kn', 'area_mm2']:
            if field not in request.data:
                return Response({"detail": f"Field '{field}' is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            results = HardwareAdapterService.ingest_ccs_machine_data(
                test_run=test_run,
                peak_load_kn=Decimal(str(request.data['peak_load_kn'])),
                area_mm2=Decimal(str(request.data['area_mm2'])),
                technician=request.user,
                curve=request.data.get('curve'),
            )
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['get'], url_path='curve')
    def curve(self, request, pk=None):
        """The latest machine curve recorded for this run (CCS stress-strain), or 404 if there is none."""
        from .services import CURVE_PARAMETER
        test_run = self.get_object()
        row = test_run.measurements.filter(parameter_name=CURVE_PARAMETER).order_by('-measured_at').first()
        curve = (row.instrument_raw_payload or {}).get('curve') if row else None
        if not curve:
            return Response({"detail": "No curve was recorded for this run."}, status=status.HTTP_404_NOT_FOUND)
        peak = max(curve['points'], key=lambda p: p[1])
        return Response({'run': str(test_run.id), 'recorded_at': row.measured_at, 'peak': peak, **curve})

    @action(detail=True, methods=['post'], url_path='thermal-conductivity')
    def thermal_conductivity(self, request, pk=None):
        """
        Phase 3 Thermal Conductivity Adapter (Sino Steel 04T / ISO 8894-2).
        """
        test_run = self.get_object()
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')
        readings = request.data.get('readings')
        if not readings or not isinstance(readings, list):
            return Response(
                {"detail": "Provide a 'readings' list e.g. [{'temp_c': 400, 'k_w_mk': 1.45}]."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            results = HardwareAdapterService.ingest_thermal_conductivity(test_run, readings, request.user)
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='rul-creep')
    def rul_creep(self, request, pk=None):
        """
        Phase 3 RUL & Creep Adapter (NETZSCH RUL/CIC 421 / ISO 3187).
        """
        test_run = self.get_object()
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')
        try:
            def _opt_dec(key):
                val = request.data.get(key)
                return Decimal(str(val)) if val not in (None, '') else None

            results = HardwareAdapterService.ingest_rul_creep(
                test_run=test_run,
                technician=request.user,
                t05_c=_opt_dec('t05_c'),
                t2_c=_opt_dec('t2_c'),
                t5_c=_opt_dec('t5_c'),
                creep_pct=_opt_dec('creep_pct'),
            )
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='dilatometer')
    def dilatometer(self, request, pk=None):
        """
        Phase 3 Dilatometer Adapter (EN 993-19).
        """
        test_run = self.get_object()
        if test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied('Issued or archived sample records cannot be modified.')
        for field in ['max_temp_c', 'linear_expansion_pct']:
            if field not in request.data:
                return Response({"detail": f"Field '{field}' is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            results = HardwareAdapterService.ingest_dilatometer(
                test_run=test_run,
                max_temp_c=Decimal(str(request.data['max_temp_c'])),
                linear_expansion_pct=Decimal(str(request.data['linear_expansion_pct'])),
                technician=request.user,
            )
            return Response(ResultSerializer(results, many=True).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class MeasurementViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = Measurement.objects.select_related('test_run__assignment__specimen').all()
    serializer_class = MeasurementSerializer
    facility_lookup = "test_run__assignment__work_order__laboratory__facility_id"
    facility_attr = "test_run.assignment.work_order.laboratory.facility_id"
    final_sample_attr = "test_run.assignment.specimen.parent_sample"
    write_roles = {"create": (RoleType.LAB_TECHNICIAN,)}
    permission_classes = ScopedOperationalMixin.permission_classes

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        run = serializer.validated_data['test_run']
        if run.technician_id != self.request.user.id:
            raise PermissionDenied('Only the assigned technician can record measurements for this run.')
        raw_text = serializer.validated_data.get('raw_input_text', '')
        num_val, qual = CalculationRegistry.parse_qualified_input(raw_text)
        serializer.save(numeric_value=num_val, qualifier=qual)


class ResultViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = Result.objects.select_related('test_run__assignment__specimen', 'test_method', 'technician').all()
    serializer_class = ResultSerializer
    facility_lookup = "test_run__assignment__work_order__laboratory__facility_id"
    facility_attr = "test_run.assignment.work_order.laboratory.facility_id"
    final_sample_attr = "test_run.assignment.specimen.parent_sample"
    write_roles = {
        "create": (RoleType.LAB_TECHNICIAN,),
        "verify_result": (RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['parameter_code', 'raw_input_text', 'test_run__assignment__specimen__specimen_code']

    def get_queryset(self):
        from work_orders.list_filters import apply_job_filters, _uuid
        queryset = apply_job_filters(super().get_queryset(), self.request, prefix='test_run__assignment__')
        run = self.request.query_params.get('test_run')
        if run is not None:
            rid = _uuid(run)
            queryset = queryset.filter(test_run_id=rid) if rid else queryset.none()
        return queryset

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        run = serializer.validated_data['test_run']
        if run.technician_id != self.request.user.id:
            raise PermissionDenied('Only the assigned technician can enter results for this run.')
        raw_text = self.request.data.get('raw_input_text', '')
        num_val, qual = CalculationRegistry.parse_qualified_input(raw_text)
        result = serializer.save(
            technician=self.request.user,
            numeric_value=num_val,
            qualifier=qual,
        )
        AuditEvent.objects.create(
            actor=self.request.user,
            action=AuditAction.RECORD_RESULT,
            entity_type='Result',
            entity_id=str(result.id),
            summary=f"Recorded {result.parameter_code}={result.raw_input_text} {result.unit} for {run.assignment.specimen.specimen_code}.",
            changes_json={'parameter_code': result.parameter_code, 'raw_input_text': result.raw_input_text, 'unit': result.unit},
        )

    @action(detail=True, methods=['post'], url_path='verify')
    def verify_result(self, request, pk=None):
        result = self.get_object()
        if result.technician_id == request.user.id and not request.user.is_superuser:
            raise PermissionDenied("Independent reviewer required: the technician cannot verify their own result.")
        if result.test_run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            raise PermissionDenied("Issued results cannot be modified.")

        facility_id = result.test_run.assignment.work_order.laboratory.facility_id
        can_verify = role_in_facility(
            request.user, (RoleType.QA_REVIEWER, RoleType.AUTHORIZED_APPROVER), facility_id
        ) and request.user.memberships.filter(
            is_active=True,
            organization__is_active=True,
            facility_id=facility_id,
            role__can_verify_results=True,
        ).exists()
        if not can_verify:
            return Response(
                {"detail": "Unauthorized: QA Reviewer or Authorized Approver verification clearance in this facility is required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        comments = request.data.get('comments', '')
        ResultVerification.objects.update_or_create(
            result=result,
            defaults={'verified_by': request.user, 'comments': comments, 'verified_at': timezone.now()},
        )
        result.verification_status = VerificationStatus.VERIFIED
        result.save(update_fields=['verification_status'])

        AuditEvent.objects.create(
            actor=request.user,
            action=AuditAction.VERIFY,
            entity_type='Result',
            entity_id=str(result.id),
            summary=f"Verified result {result.parameter_code}={result.raw_input_text} {result.unit}.",
            changes_json={'verification_status': VerificationStatus.VERIFIED, 'comments': comments},
        )
        return Response(ResultSerializer(result).data, status=status.HTTP_200_OK)


class RetestRequestViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = RetestRequest.objects.select_related('original_result', 'requested_by').all()
    serializer_class = RetestRequestSerializer
    facility_lookup = "original_result__test_run__assignment__work_order__laboratory__facility_id"
    facility_attr = "original_result.test_run.assignment.work_order.laboratory.facility_id"
    final_sample_attr = "original_result.test_run.assignment.specimen.parent_sample"
    write_roles = {"create": (RoleType.QA_REVIEWER, RoleType.LAB_MANAGER)}
    permission_classes = ScopedOperationalMixin.permission_classes

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        req = serializer.save(requested_by=self.request.user)
        AuditEvent.objects.create(
            actor=self.request.user,
            action=AuditAction.RETEST,
            entity_type='RetestRequest',
            entity_id=str(req.id),
            summary=f"Requested retest for {req.original_result.parameter_code}: {req.reason[:120]}",
        )
