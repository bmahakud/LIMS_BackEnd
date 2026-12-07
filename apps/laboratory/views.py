from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import Laboratory, Instrument
from accounts.operational_access import ScopedOperationalMixin
from accounts.models import RoleType
from .serializers import LaboratorySerializer, InstrumentSerializer


class LaboratoryViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = Laboratory.objects.select_related('facility').prefetch_related('instruments').all()
    serializer_class = LaboratorySerializer
    facility_lookup = 'facility_id'
    facility_attr = 'facility.id'
    write_roles = {
        'create': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER, RoleType.SUPER_ADMIN),
        'update': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER, RoleType.SUPER_ADMIN),
        'partial_update': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER, RoleType.SUPER_ADMIN),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['code', 'name', 'lab_type']

    @action(detail=True, methods=['get'], url_path='queue')
    def queue(self, request, pk=None):
        """
        Phase 2 Multi-Lab Structure:
        Returns active work orders, pending test assignments, assigned instruments,
        and current queue depth for this specific laboratory division.
        """
        lab = self.get_object()
        active_wos = lab.work_orders.exclude(status='COMPLETED')

        instruments_data = []
        for inst in lab.instruments.all():
            instruments_data.append({
                'id': str(inst.id),
                'asset_tag': inst.asset_tag,
                'name': inst.name,
                'model_number': inst.model_number,
                'is_operational': inst.is_operational,
                'is_calibration_valid': inst.is_calibration_valid,
                'next_calibration_due': inst.next_calibration_due,
            })

        from work_orders.models import TestAssignment, AssignmentStatus
        pending_assignments = TestAssignment.objects.filter(
            work_order__laboratory=lab,
            status__in=[AssignmentStatus.QUEUED, AssignmentStatus.RUNNING],
        ).select_related('specimen__parent_sample', 'test_method__test_definition', 'instrument', 'assigned_technician')

        assignments_data = []
        for a in pending_assignments:
            assignments_data.append({
                'assignment_id': str(a.id),
                'work_order_number': a.work_order.order_number,
                'sample_code': a.specimen.parent_sample.sample_code,
                'specimen_code': a.specimen.specimen_code,
                'test_code': a.test_method.test_definition.code,
                'test_name': a.test_method.test_definition.name,
                'instrument_tag': a.instrument.asset_tag,
                'technician_email': a.assigned_technician.email,
                'status': a.status,
                'is_addon': a.is_addon,
            })

        return Response({
            'laboratory': {
                'id': str(lab.id),
                'name': lab.name,
                'code': lab.code,
                'lab_type': lab.lab_type,
                'accreditation_scope': lab.accreditation_scope,
                'facility_code': lab.facility.code,
            },
            'queue_summary': {
                'active_work_orders_count': active_wos.count(),
                'pending_assignments_count': len(assignments_data),
                'operational_instruments_count': sum(1 for i in instruments_data if i['is_operational'] and i['is_calibration_valid']),
            },
            'instruments': instruments_data,
            'queued_assignments': assignments_data,
        }, status=status.HTTP_200_OK)


class InstrumentViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    queryset = Instrument.objects.select_related('laboratory__facility', 'area').all()
    serializer_class = InstrumentSerializer
    facility_lookup = 'laboratory__facility_id'
    facility_attr = 'laboratory.facility_id'
    cross_facility_attrs = ('area.facility_id',)
    write_roles = {
        'create': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER),
        'update': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER),
        'partial_update': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER),
    }
    permission_classes = ScopedOperationalMixin.permission_classes
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['asset_tag', 'name', 'manufacturer', 'serial_number']
    ordering_fields = ['asset_tag', 'machine_sl_no', 'next_calibration_due']
