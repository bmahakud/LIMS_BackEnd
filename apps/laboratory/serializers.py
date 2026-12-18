from rest_framework import serializers
from .models import Laboratory, Instrument, EquipmentTimer, InstrumentMaintenance


class InstrumentSerializer(serializers.ModelSerializer):
    laboratory_name = serializers.CharField(source='laboratory.name', read_only=True)
    area_name = serializers.CharField(source='area.name', read_only=True, allow_null=True)
    is_calibration_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = Instrument
        fields = [
            'id', 'asset_tag', 'machine_sl_no', 'name', 'laboratory', 'laboratory_name',
            'area', 'area_name', 'manufacturer', 'model_number',
            'serial_number', 'interface_type', 'max_temperature_c', 'max_load_kn',
            'is_operational', 'next_calibration_due', 'is_calibration_valid', 'created_at',
        ]


class LaboratorySerializer(serializers.ModelSerializer):
    facility_name = serializers.CharField(source='facility.name', read_only=True)
    facility_code = serializers.CharField(source='facility.code', read_only=True)
    instruments = InstrumentSerializer(many=True, read_only=True)

    class Meta:
        model = Laboratory
        fields = [
            'id', 'facility', 'facility_name', 'facility_code',
            'code', 'name', 'lab_type', 'accreditation_scope',
            'is_operational', 'instruments', 'created_at',
        ]


class EquipmentTimerSerializer(serializers.ModelSerializer):
    instrument_tag = serializers.CharField(source='instrument.asset_tag', read_only=True)
    instrument_name = serializers.CharField(source='instrument.name', read_only=True)
    sample_code = serializers.CharField(source='sample.sample_code', read_only=True, allow_null=True)
    purpose_label = serializers.CharField(source='get_purpose_display', read_only=True)
    started_by_name = serializers.SerializerMethodField()
    stopped_by_name = serializers.SerializerMethodField()
    # Optional on start: when the material went in (default now). Must not be in the future.
    started_at = serializers.DateTimeField(required=False)

    class Meta:
        model = EquipmentTimer
        fields = [
            'id', 'instrument', 'instrument_tag', 'instrument_name', 'purpose', 'purpose_label',
            'sample', 'sample_code', 'label', 'set_temperature_c', 'duration_minutes',
            'started_at', 'ends_at', 'status', 'started_by', 'started_by_name', 'notified_at',
            'stopped_at', 'stopped_by', 'stopped_by_name', 'notes', 'created_at',
        ]
        read_only_fields = ['id', 'ends_at', 'status', 'started_by', 'notified_at', 'stopped_at', 'stopped_by', 'created_at']

    def get_started_by_name(self, obj):
        return obj.started_by.get_full_name() or obj.started_by.email

    def get_stopped_by_name(self, obj):
        return (obj.stopped_by.get_full_name() or obj.stopped_by.email) if obj.stopped_by_id else None

    def validate_duration_minutes(self, value):
        if value < 1 or value > 30 * 24 * 60:
            raise serializers.ValidationError('Enter a time between 1 minute and 30 days.')
        return value

    def validate(self, attrs):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        started = attrs.get('started_at') or now
        if started > now + timedelta(minutes=2):
            raise serializers.ValidationError({'started_at': 'The load time cannot be in the future.'})
        if started < now - timedelta(days=30):
            raise serializers.ValidationError({'started_at': 'The load time is more than 30 days ago.'})
        sample = attrs.get('sample')
        instrument = attrs.get('instrument')
        if sample and instrument and sample.current_facility_id and \
                str(sample.current_facility_id) != str(instrument.laboratory.facility_id):
            raise serializers.ValidationError({'sample': 'This sample is at a different facility.'})
        attrs['started_at'] = started
        attrs['ends_at'] = started + timedelta(minutes=attrs['duration_minutes'])
        return attrs


class InstrumentMaintenanceSerializer(serializers.ModelSerializer):
    instrument_tag = serializers.CharField(source='instrument.asset_tag', read_only=True)
    type_label = serializers.CharField(source='get_maintenance_type_display', read_only=True)
    recorded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InstrumentMaintenance
        fields = [
            'id', 'instrument', 'instrument_tag', 'maintenance_type', 'type_label', 'performed_on',
            'description', 'performed_by', 'downtime_hours', 'next_due', 'recorded_by', 'recorded_by_name',
            'created_at',
        ]
        read_only_fields = ['id', 'recorded_by', 'created_at']

    def get_recorded_by_name(self, obj):
        return obj.recorded_by.get_full_name() or obj.recorded_by.email

    def validate(self, attrs):
        from django.utils import timezone
        today = timezone.localdate()
        if attrs.get('performed_on') and attrs['performed_on'] > today:
            raise serializers.ValidationError({'performed_on': 'Record maintenance once it has been done.'})
        if attrs.get('next_due') and attrs.get('performed_on') and attrs['next_due'] <= attrs['performed_on']:
            raise serializers.ValidationError({'next_due': 'The next maintenance must be after this one.'})
        if attrs.get('downtime_hours') is not None and attrs['downtime_hours'] < 0:
            raise serializers.ValidationError({'downtime_hours': 'Downtime cannot be negative.'})
        if not str(attrs.get('description', '')).strip():
            raise serializers.ValidationError({'description': 'Describe what was done.'})
        return attrs
