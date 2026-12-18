from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import Laboratory, Instrument, EquipmentTimer, InstrumentMaintenance
from accounts.operational_access import ScopedOperationalMixin
from accounts.models import RoleType
from .serializers import (
    LaboratorySerializer, InstrumentSerializer, EquipmentTimerSerializer, InstrumentMaintenanceSerializer,
)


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


TIMER_ROLES = (RoleType.SAMPLE_CLERK, RoleType.LAB_TECHNICIAN, RoleType.LAB_MANAGER, RoleType.FACILITY_MANAGER)


class EquipmentTimerViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    """
    Drying / firing / mixing timers. Start one (POST), list them (?active=1 for running ones),
    and mark the material as taken out with POST /{id}/stop/. Timers are kept as records.
    """
    queryset = EquipmentTimer.objects.select_related('instrument__laboratory', 'sample', 'started_by', 'stopped_by').all()
    serializer_class = EquipmentTimerSerializer
    facility_lookup = 'instrument__laboratory__facility_id'
    facility_attr = 'instrument.laboratory.facility_id'
    write_roles = {'create': TIMER_ROLES, 'stop': TIMER_ROLES}
    permission_classes = ScopedOperationalMixin.permission_classes
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        from django.db.models import Q
        from django.utils import timezone
        from datetime import timedelta
        from .models import TimerStatus
        qs = super().get_queryset()
        if self.request.query_params.get('active') in ('1', 'true'):
            # Running, or reached but not yet unloaded, plus anything stopped in the last 12 hours.
            qs = qs.filter(Q(status__in=[TimerStatus.RUNNING, TimerStatus.FINISHED])
                           | Q(stopped_at__gte=timezone.now() - timedelta(hours=12)))
        instrument = self.request.query_params.get('instrument')
        if instrument:
            qs = qs.filter(instrument_id=instrument) if _is_uuid(instrument) else qs.none()
        return qs.order_by('-started_at')

    def list(self, request, *args, **kwargs):
        from .timers import fire_due_timers_safely
        fire_due_timers_safely()  # so a time reached while nobody was looking shows as reached
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        instrument = serializer.validated_data['instrument']
        if not instrument.is_operational:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'instrument': f'{instrument.asset_tag} is marked as not operational.'})
        timer = serializer.save(started_by=self.request.user)
        from audit.models import AuditEvent, AuditAction
        AuditEvent.objects.create(
            actor=self.request.user, action=AuditAction.CREATE, entity_type='EquipmentTimer', entity_id=str(timer.id),
            summary=(f"Started {timer.get_purpose_display().lower()} on {instrument.asset_tag} for "
                     f"{timer.duration_minutes} min (until {timer.ends_at:%Y-%m-%d %H:%M} UTC)"
                     + (f", sample {timer.sample.sample_code}" if timer.sample_id else '') + '.'),
            changes_json={'instrument': instrument.asset_tag, 'purpose': timer.purpose,
                          'duration_minutes': timer.duration_minutes, 'started_at': timer.started_at.isoformat(),
                          'set_temperature_c': timer.set_temperature_c, 'label': timer.label},
        )

    @action(detail=True, methods=['post'], url_path='stop')
    def stop(self, request, pk=None):
        from django.utils import timezone
        from .models import TimerStatus
        timer = self.get_object()
        if timer.status == TimerStatus.STOPPED:
            return Response({'detail': 'This timer was already stopped.'}, status=status.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        early = now < timer.ends_at
        notes = str(request.data.get('notes', '')).strip()[:1000]
        if early and not notes:
            return Response({'detail': 'The time is not over yet. Give a reason for taking it out early.'},
                            status=status.HTTP_400_BAD_REQUEST)
        timer.status = TimerStatus.STOPPED
        timer.stopped_at = now
        timer.stopped_by = request.user
        if notes:
            timer.notes = notes
        timer.save(update_fields=['status', 'stopped_at', 'stopped_by', 'notes'])
        actual = int((now - timer.started_at).total_seconds() // 60)
        from audit.models import AuditEvent, AuditAction
        AuditEvent.objects.create(
            actor=request.user, action=AuditAction.UPDATE, entity_type='EquipmentTimer', entity_id=str(timer.id),
            summary=(f"Unloaded {timer.instrument.asset_tag} after {actual} min (planned {timer.duration_minutes} min)"
                     + (f": {notes}" if notes else '') + '.'),
            changes_json={'actual_minutes': actual, 'planned_minutes': timer.duration_minutes, 'early': early, 'notes': notes},
        )
        return Response(EquipmentTimerSerializer(timer).data)


class InstrumentMaintenanceViewSet(ScopedOperationalMixin, viewsets.ModelViewSet):
    """Maintenance log per instrument (?instrument=<id>). Records can be added, never edited or deleted."""
    queryset = InstrumentMaintenance.objects.select_related('instrument__laboratory', 'recorded_by').all()
    serializer_class = InstrumentMaintenanceSerializer
    facility_lookup = 'instrument__laboratory__facility_id'
    facility_attr = 'instrument.laboratory.facility_id'
    write_roles = {'create': (RoleType.FACILITY_MANAGER, RoleType.LAB_MANAGER, RoleType.LAB_TECHNICIAN)}
    permission_classes = ScopedOperationalMixin.permission_classes
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        qs = super().get_queryset()
        instrument = self.request.query_params.get('instrument')
        if instrument:
            qs = qs.filter(instrument_id=instrument) if _is_uuid(instrument) else qs.none()
        return qs

    def perform_create(self, serializer):
        self.ensure_write_scope(serializer)
        record = serializer.save(recorded_by=self.request.user)
        from audit.models import AuditEvent, AuditAction
        AuditEvent.objects.create(
            actor=self.request.user, action=AuditAction.CREATE, entity_type='InstrumentMaintenance',
            entity_id=str(record.id),
            summary=f"{record.get_maintenance_type_display()} recorded for {record.instrument.asset_tag} on {record.performed_on}.",
            changes_json={'instrument': record.instrument.asset_tag, 'type': record.maintenance_type,
                          'performed_on': str(record.performed_on), 'next_due': str(record.next_due or '')},
        )


def _is_uuid(value):
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False
