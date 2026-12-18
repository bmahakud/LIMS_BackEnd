from rest_framework import serializers as drf_serializers
from django.utils import timezone
from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from accounts.operational_access import ScopedOperationalMixin, authorized_facility_ids
from accounts.models import RoleType, OrganizationMembership, User
from communications.models import Notification, NotificationEventType
from .models import WorkOrder, TestAssignment
from .serializers import WorkOrderSerializer, WorkOrderCreateSerializer, TestAssignmentSerializer


LAB_TEST_ROUTING = {
    'LAB-PHYS': {
        'defaults': ['BD', 'AP'],
        'tests': ['BD', 'AP', 'TRUE_DENSITY', 'TRUE_POROSITY', 'GRAIN_SIZE', 'FLOW'],
        'area_code': 'AREA-PHYS',
        'instrument_tag': 'EQ-07',
    },
    'LAB-MECH': {
        'defaults': ['CCS'],
        'tests': ['CCS', 'MOR', 'ABRASION', 'BONDING_STRENGTH'],
        'area_code': 'AREA-PHYS',
        'instrument_tag': 'EQ-13',
    },
    'LAB-THERM': {
        'defaults': ['PLC'],
        'tests': ['PLC', 'CREEP', 'RUL', 'TC', 'REVERSIBLE_THERMAL_EXP', 'JOINT_STABILITY'],
        'area_code': 'AREA-THERM',
        'instrument_tag': 'EQ-06',
    },
    'LAB-CHEM': {
        'defaults': ['CHEMICAL_ANALYSIS'],
        'tests': ['CHEMICAL_ANALYSIS', 'ALKALI_RESISTANCE', 'ASH_CONTENT', 'RESIDUAL_QUARTZ'],
        'area_code': 'AREA-CHEM',
        'instrument_tag': 'EQ-08',
    },
    'KHD-PHYS': {
        'defaults': ['BD', 'AP'],
        'tests': ['BD', 'AP', 'TRUE_DENSITY', 'TRUE_POROSITY', 'GRAIN_SIZE', 'FLOW'],
        'area_code': 'AREA-PHYS',
        'instrument_tag': 'EQ-07',
    },
    'KHD-MECH': {
        'defaults': ['CCS'],
        'tests': ['CCS', 'MOR', 'ABRASION', 'BONDING_STRENGTH'],
        'area_code': 'AREA-PHYS',
        'instrument_tag': 'EQ-13',
    },
    'KHD-THERM': {
        'defaults': ['PLC'],
        'tests': ['PLC', 'CREEP', 'RUL', 'TC', 'REVERSIBLE_THERMAL_EXP', 'JOINT_STABILITY'],
        'area_code': 'AREA-THERM',
        'instrument_tag': 'EQ-06',
    },
    'KHD-CHEM': {
        'defaults': ['CHEMICAL_ANALYSIS'],
        'tests': ['CHEMICAL_ANALYSIS', 'ALKALI_RESISTANCE', 'ASH_CONTENT', 'RESIDUAL_QUARTZ'],
        'area_code': 'AREA-CHEM',
        'instrument_tag': 'EQ-08',
    },
}


class WorkOrderViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = WorkOrder.objects.select_related('laboratory__facility', 'created_by').prefetch_related(
        'assignments__specimen', 'assignments__test_method'
    ).all()
    facility_lookup = "laboratory__facility_id"
    facility_attr = "laboratory.facility_id"
    write_roles = {
        "create": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
        "update": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
        "partial_update": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
        "auto_dispatch": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SAMPLE_CLERK, RoleType.SUPER_ADMIN),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['order_number', 'laboratory__name']
    ordering_fields = ['created_at', 'target_completion_date']

    def get_serializer_class(self):
        if self.action == 'create':
            return WorkOrderCreateSerializer
        return WorkOrderSerializer

    def _resolve_technician(self, facility_id, area_code, explicit_tech_id=None):
        if explicit_tech_id:
            explicit = User.objects.filter(id=explicit_tech_id, is_active=True).first()
            if explicit:
                return explicit
        if area_code:
            area_member = OrganizationMembership.objects.filter(
                facility_id=facility_id,
                role__role_type=RoleType.LAB_TECHNICIAN,
                laboratory_area__code=area_code,
                is_active=True,
                user__is_active=True,
            ).select_related('user').first()
            if area_member:
                return area_member.user
        any_tech = OrganizationMembership.objects.filter(
            facility_id=facility_id,
            role__role_type=RoleType.LAB_TECHNICIAN,
            is_active=True,
            user__is_active=True,
        ).select_related('user').first()
        return any_tech.user if any_tech else self.request.user

    def _dispatch_specimens_to_work_order(self, work_order, specimens, assigned_tech):
        from laboratory.models import Instrument
        from test_catalogue.models import TestMethod

        cfg = LAB_TEST_ROUTING.get(work_order.laboratory.code)
        if not cfg or not work_order.laboratory:
            return 0

        instrument = Instrument.objects.filter(
            asset_tag=cfg['instrument_tag'],
            laboratory=work_order.laboratory,
        ).first() or work_order.laboratory.instruments.filter(is_operational=True).first()
        if not instrument:
            return 0

        allowed_codes = set(cfg['tests'])
        all_methods = {
            m.test_definition.code: m
            for m in TestMethod.objects.select_related('test_definition').filter(
                test_definition__code__in=allowed_codes
            )
        }

        created_count = 0
        for sp in specimens:
            checklist = getattr(sp.parent_sample, 'test_checklist', None)
            if checklist and checklist.tests_selected:
                target_codes = [c for c in checklist.tests_selected if c in allowed_codes]
            else:
                target_codes = list(cfg['defaults'])

            for code in target_codes:
                method = all_methods.get(code)
                if not method:
                    continue
                _, created = TestAssignment.objects.get_or_create(
                    work_order=work_order,
                    specimen=sp,
                    test_method=method,
                    defaults={
                        'instrument': instrument,
                        'assigned_technician': assigned_tech,
                    },
                )
                if created:
                    created_count += 1
        return created_count

    def _notify_department_technicians(self, work_order, assigned_tech, assignment_count, area_code):
        recipients = {assigned_tech}
        if area_code:
            area_members = OrganizationMembership.objects.filter(
                facility_id=work_order.laboratory.facility_id,
                role__role_type=RoleType.LAB_TECHNICIAN,
                laboratory_area__code=area_code,
                is_active=True,
                user__is_active=True,
            ).select_related('user')
            for m in area_members:
                recipients.add(m.user)

        for recipient in recipients:
            Notification.objects.create(
                recipient=recipient,
                title=f"New Work Order {work_order.order_number} — {work_order.laboratory.name}",
                message=(
                    f"{assignment_count} test assignment(s) routed to {work_order.laboratory.name}. "
                    f"Priority: {work_order.priority}. Due: {work_order.target_completion_date}."
                ),
                event_type=NotificationEventType.WORK_ORDER_ASSIGNED,
                work_order=work_order,
            )

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        explicit_tech_id = serializer.validated_data.pop('assigned_technician', None)
        sample_id = serializer.validated_data.pop('sample', None)

        from samples.models import Specimen, Sample

        chosen_sample = None
        if sample_id:
            laboratory = serializer.validated_data.get('laboratory')
            chosen_sample = Sample.objects.filter(
                id=sample_id,
                current_facility_id__in=authorized_facility_ids(self.request.user),
            ).first()
            if not chosen_sample:
                raise drf_serializers.ValidationError({'sample': 'Sample not found in your authorized facility.'})
            if laboratory and chosen_sample.current_facility_id != laboratory.facility_id:
                raise drf_serializers.ValidationError({'sample': 'This sample is not at the selected laboratory\'s facility.'})

        work_order = serializer.save(created_by=self.request.user)

        cfg = LAB_TEST_ROUTING.get(work_order.laboratory.code, {})
        assigned_tech = self._resolve_technician(
            work_order.laboratory.facility_id,
            cfg.get('area_code'),
            explicit_tech_id,
        )
        if chosen_sample is not None:
            # Only the chosen sample's specimens (never another sample's).
            prepared_specimens = Specimen.objects.filter(
                parent_sample=chosen_sample
            ).select_related('parent_sample__test_checklist').exclude(status='TESTED')
        else:
            # Older behaviour, kept for API clients that don't send a sample.
            prepared_specimens = Specimen.objects.filter(
                parent_sample__current_facility=work_order.laboratory.facility
            ).select_related('parent_sample__test_checklist').exclude(status='TESTED')[:6]

        created_count = self._dispatch_specimens_to_work_order(work_order, prepared_specimens, assigned_tech)
        self._notify_department_technicians(work_order, assigned_tech, created_count, cfg.get('area_code'))

    @action(detail=False, methods=['get'], url_path='technicians')
    def technicians(self, request):
        facilities = authorized_facility_ids(request.user)
        memberships = OrganizationMembership.objects.filter(
            facility_id__in=facilities,
            role__role_type=RoleType.LAB_TECHNICIAN,
            is_active=True,
            user__is_active=True,
        ).select_related('user', 'laboratory_area', 'facility')
        data = []
        seen = set()
        for m in memberships:
            key = (str(m.user_id), str(m.laboratory_area_id or ''))
            if key in seen:
                continue
            seen.add(key)
            data.append({
                'id': str(m.user.id),
                'name': m.user.get_full_name() or m.user.email,
                'email': m.user.email,
                'laboratory_area_id': str(m.laboratory_area.id) if m.laboratory_area else None,
                'laboratory_area_code': m.laboratory_area.code if m.laboratory_area else None,
                'laboratory_area_name': m.laboratory_area.name if m.laboratory_area else 'General Lab Technician',
            })
        return Response(data)

    @action(detail=False, methods=['post'], url_path='auto-dispatch')
    def auto_dispatch(self, request):
        """
        Automatically routes a sample's prepared specimens across all required laboratory
        departments based on its saved Testing Requirements Checklist.
        """
        from samples.models import Sample, Specimen
        from laboratory.models import Laboratory

        sample_id = request.data.get('sample_id')
        priority = request.data.get('priority', 'ROUTINE')
        target_date = request.data.get('target_completion_date') or (
            timezone.localdate() + timezone.timedelta(days=7)
        )

        facilities = authorized_facility_ids(request.user)
        sample = Sample.objects.select_related('test_checklist', 'current_facility').filter(
            id=sample_id,
            current_facility_id__in=facilities,
        ).first()
        if not sample:
            return Response({'detail': 'Sample not found in your authorized facility.'}, status=status.HTTP_404_NOT_FOUND)

        specimens = list(Specimen.objects.filter(parent_sample=sample).select_related('parent_sample__test_checklist'))
        if not specimens:
            return Response({'detail': 'No cut specimens found for this sample. Cut specimens first.'}, status=status.HTTP_400_BAD_REQUEST)

        checklist_codes = (
            list(sample.test_checklist.tests_selected)
            if getattr(sample, 'test_checklist', None) and sample.test_checklist.tests_selected
            else ['BD', 'AP', 'CCS', 'PLC', 'CHEMICAL_ANALYSIS']
        )

        created_orders = []
        labs = Laboratory.objects.filter(facility=sample.current_facility, is_operational=True)
        for lab in labs:
            cfg = LAB_TEST_ROUTING.get(lab.code)
            if not cfg:
                continue
            matching_tests = [c for c in checklist_codes if c in cfg['tests']]
            if not matching_tests:
                continue

            short_sample = sample.sample_code.replace(' ', '')[:10]
            short_lab = lab.code.split('-')[-1]
            order_num = f"WO-{short_sample}-{short_lab}"
            counter = 1
            while WorkOrder.objects.filter(order_number=order_num).exists():
                counter += 1
                order_num = f"WO-{short_sample}-{short_lab}-{counter}"

            wo = WorkOrder.objects.create(
                order_number=order_num,
                laboratory=lab,
                created_by=request.user,
                priority=priority,
                target_completion_date=target_date,
            )
            assigned_tech = self._resolve_technician(sample.current_facility_id, cfg.get('area_code'))
            count = self._dispatch_specimens_to_work_order(wo, specimens, assigned_tech)
            self._notify_department_technicians(wo, assigned_tech, count, cfg.get('area_code'))
            created_orders.append({
                'order_number': wo.order_number,
                'laboratory_name': lab.name,
                'assignments_count': count,
                'assigned_technician': assigned_tech.get_full_name() or assigned_tech.email,
            })

        return Response({
            'message': f"Auto-routed {sample.sample_code} across {len(created_orders)} department(s).",
            'work_orders': created_orders,
        }, status=status.HTTP_201_CREATED)


class TestAssignmentViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = TestAssignment.objects.select_related(
        'work_order', 'specimen', 'test_method__test_definition', 'instrument', 'assigned_technician'
    ).all()
    serializer_class = TestAssignmentSerializer
    facility_lookup = "work_order__laboratory__facility_id"
    facility_attr = "work_order.laboratory.facility_id"
    cross_facility_attrs = ("specimen.parent_sample.current_facility_id", "instrument.laboratory.facility_id")
    write_roles = {
        "create": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
        "update": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
        "partial_update": (RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN, RoleType.SUPER_ADMIN),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['specimen__specimen_code', 'test_method__standard_code', 'work_order__order_number']

    def get_queryset(self):
        from .list_filters import apply_job_filters
        queryset = super().get_queryset().select_related('work_order__laboratory', 'specimen__parent_sample')
        return apply_job_filters(queryset, self.request)

    @staticmethod
    def _validate_instrument_calibration(instrument):
        if not instrument.is_operational:
            raise DRFValidationError({
                'instrument': f"Instrument '{instrument.asset_tag}' is marked non-operational and cannot be assigned."
            })
        if not instrument.is_calibration_valid:
            raise DRFValidationError({
                'instrument': (
                    f"Calibration Lapsed: Instrument '{instrument.asset_tag}' expired on "
                    f"{instrument.next_calibration_due}. Testing is blocked per ISO/IEC 17025."
                )
            })

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        self._validate_instrument_calibration(serializer.validated_data['instrument'])
        serializer.save()

    def perform_update(self, serializer):
        self.ensure_write_scope(serializer)
        instrument = serializer.validated_data.get('instrument', serializer.instance.instrument)
        self._validate_instrument_calibration(instrument)
        serializer.save()
