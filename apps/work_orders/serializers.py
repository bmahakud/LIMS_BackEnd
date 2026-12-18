from rest_framework import serializers
from .models import WorkOrder, TestAssignment


class TestAssignmentSerializer(serializers.ModelSerializer):
    specimen_code = serializers.CharField(source='specimen.specimen_code', read_only=True)
    standard_code = serializers.CharField(source='test_method.standard_code', read_only=True)
    test_name = serializers.CharField(source='test_method.test_definition.name', read_only=True)
    instrument_name = serializers.CharField(source='instrument.name', read_only=True)
    technician_name = serializers.CharField(source='assigned_technician.get_full_name', read_only=True)
    sample_id = serializers.UUIDField(source='specimen.parent_sample_id', read_only=True)
    sample_code = serializers.CharField(source='specimen.parent_sample.sample_code', read_only=True)
    laboratory_id = serializers.UUIDField(source='work_order.laboratory_id', read_only=True)
    laboratory_name = serializers.CharField(source='work_order.laboratory.name', read_only=True)
    order_number = serializers.CharField(source='work_order.order_number', read_only=True)

    class Meta:
        model = TestAssignment
        fields = [
            'id', 'work_order', 'order_number', 'laboratory_id', 'laboratory_name',
            'sample_id', 'sample_code', 'specimen', 'specimen_code',
            'test_method', 'standard_code', 'test_name',
            'instrument', 'instrument_name', 'assigned_technician',
            'technician_name', 'test_temperature_c', 'soaking_time_hours',
            'applied_load_mpa', 'tc_temperatures_c', 'is_addon', 'addon_reason',
            'status', 'started_at', 'completed_at',
        ]


class WorkOrderSerializer(serializers.ModelSerializer):
    laboratory_name = serializers.CharField(source='laboratory.name', read_only=True)
    laboratory_code = serializers.CharField(source='laboratory.code', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    assignments = TestAssignmentSerializer(many=True, read_only=True)

    class Meta:
        model = WorkOrder
        fields = [
            'id', 'order_number', 'laboratory', 'laboratory_name', 'laboratory_code',
            'created_by', 'created_by_name', 'status', 'priority',
            'target_completion_date', 'assignments', 'created_at', 'updated_at',
        ]


class WorkOrderCreateSerializer(serializers.ModelSerializer):
    assigned_technician = serializers.UUIDField(required=False, allow_null=True, write_only=True)
    # Sample whose prepared specimens this work order covers (only that sample's specimens are dispatched).
    sample = serializers.UUIDField(required=False, allow_null=True, write_only=True)

    class Meta:
        model = WorkOrder
        fields = [
            'id', 'order_number', 'laboratory', 'priority',
            'target_completion_date', 'assigned_technician', 'sample',
        ]
