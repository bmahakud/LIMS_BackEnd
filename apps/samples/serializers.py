from rest_framework import serializers
from .models import (
    Sample, SampleCollection, SampleReceipt, SamplePhoto,
    Specimen, PreparationRecord, SampleTransfer, SampleTestChecklist,
)


class SamplePhotoSerializer(serializers.ModelSerializer):
    resolved_url = serializers.SerializerMethodField()

    class Meta:
        model = SamplePhoto
        fields = ['id', 'image', 'image_url', 'resolved_url', 'caption', 'is_damage_evidence', 'uploaded_at']
        read_only_fields = ['id', 'resolved_url', 'uploaded_at']

    def get_resolved_url(self, obj):
        if obj.image:
            return obj.image.url
        return obj.image_url


class SampleTestChecklistSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True, allow_null=True)

    class Meta:
        model = SampleTestChecklist
        fields = [
            'id', 'sample', 'tests_selected',
            'ccs_temp_c', 'ccs_soaking_hours',
            'plc_temp_c', 'plc_soaking_hours',
            'tc_temperatures_c', 'chemical_elements',
            'other_tests_description', 'testing_standards_followed',
            'preset_key', 'additional_tests', 'additional_tests_reason',
            'remarks', 'created_by', 'created_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'sample', 'created_by', 'created_by_name', 'created_at', 'updated_at']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = getattr(self, 'instance', None)
        additional = attrs.get('additional_tests', getattr(instance, 'additional_tests', []) or [])
        reason = attrs.get('additional_tests_reason', getattr(instance, 'additional_tests_reason', '') or '')
        if additional and len(reason.strip()) < 5:
            raise serializers.ValidationError({
                'additional_tests_reason': 'A reason (min 5 characters) is required for tests added beyond the predefined set.'
            })
        return attrs


class SampleCollectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SampleCollection
        fields = ['id', 'location_description', 'sampling_protocol', 'courier_tracking_no', 'dispatch_date', 'created_at']


class SampleReceiptSerializer(serializers.ModelSerializer):
    received_by_name = serializers.CharField(source='received_by.get_full_name', read_only=True)

    class Meta:
        model = SampleReceipt
        fields = [
            'id', 'received_by', 'received_by_name', 'received_date',
            'packaging_condition', 'moisture_barrier_intact', 'heat_numbers_verified',
            'is_accepted', 'discrepancy_remarks',
        ]


class SpecimenSerializer(serializers.ModelSerializer):
    class Meta:
        model = Specimen
        fields = [
            'id', 'specimen_code', 'sub_index', 'geometry',
            'length_mm', 'width_mm', 'height_mm', 'planarity_checked',
            'status', 'created_at',
        ]


class SampleSerializer(serializers.ModelSerializer):
    material_name = serializers.CharField(source='material_lot.material.name', read_only=True)
    material_dc_code = serializers.CharField(source='material_lot.material.dc_code', read_only=True)
    lot_number = serializers.CharField(source='material_lot.lot_number', read_only=True)
    project_code = serializers.CharField(source='material_lot.project.code', read_only=True)
    vendor_name = serializers.CharField(source='material_lot.vendor.organization.name', read_only=True)
    facility_name = serializers.CharField(source='current_facility.name', read_only=True)
    receipt_record = SampleReceiptSerializer(read_only=True)
    collection_record = SampleCollectionSerializer(read_only=True)
    test_checklist = SampleTestChecklistSerializer(read_only=True)
    photos = SamplePhotoSerializer(many=True, read_only=True)
    specimens = SpecimenSerializer(many=True, read_only=True)

    class Meta:
        model = Sample
        fields = [
            'id', 'sample_code', 'crc_code', 'qr_code_token',
            'material_lot', 'lot_number', 'material_name', 'material_dc_code',
            'project_code', 'vendor_name', 'current_facility', 'facility_name',
            'sample_category', 'status', 'quantity_bricks',
            'sampling_date', 'sampled_by', 'lead_time_days', 'expected_start_date',
            'is_counter_sample', 'retest_of', 'notes',
            'receipt_record', 'collection_record', 'test_checklist',
            'photos', 'specimens', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'qr_code_token', 'status', 'retest_of', 'created_at', 'updated_at']


class SampleCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Sample
        fields = [
            'id', 'sample_code', 'crc_code', 'qr_code_token',
            'material_lot', 'current_facility', 'sample_category',
            'quantity_bricks', 'sampling_date', 'sampled_by',
            'lead_time_days', 'expected_start_date',
            'is_counter_sample', 'notes',
        ]
        read_only_fields = ['id', 'qr_code_token']
        extra_kwargs = {
            # Blank -> generated by the server (unique, sequential). A typed code is kept
            # and must be unique (pallet tag / CRC ledger number).
            'sample_code': {'required': False, 'allow_blank': True},
            'crc_code': {'required': False, 'allow_blank': True, 'allow_null': True},
        }

    def validate(self, attrs):
        attrs = super().validate(attrs)
        attrs['sample_code'] = (attrs.get('sample_code') or '').strip()
        if 'crc_code' in attrs:
            crc = (attrs.get('crc_code') or '').strip()
            # Sent but empty ("") -> auto-generate; explicit null -> keep without CRC code (previous behaviour)
            if crc:
                attrs['crc_code'] = crc
            elif attrs.get('crc_code') is None:
                attrs['crc_code'] = None
            else:
                attrs['crc_code'] = ''
        return attrs

    def create(self, validated_data):
        from django.db import transaction
        from .codes import next_crc_code, next_sample_code

        with transaction.atomic():
            if not validated_data.get('sample_code'):
                validated_data['sample_code'] = next_sample_code()
            if validated_data.get('crc_code') == '':
                validated_data['crc_code'] = next_crc_code()
            return super().create(validated_data)


class SampleReceiptRequestSerializer(serializers.Serializer):
    packaging_condition = serializers.CharField()
    moisture_barrier_intact = serializers.BooleanField(default=True)
    heat_numbers_verified = serializers.BooleanField(default=True)
    remarks = serializers.CharField(required=False, allow_blank=True, default='')


class SpecimenPreparationRequestSerializer(serializers.Serializer):
    count = serializers.IntegerField(min_value=1, max_value=20)
    geometry = serializers.CharField(max_length=100)
    length_mm = serializers.DecimalField(max_digits=6, decimal_places=2, required=False)
    width_mm = serializers.DecimalField(max_digits=6, decimal_places=2, required=False)
    height_mm = serializers.DecimalField(max_digits=6, decimal_places=2, required=False)


class AdvanceStatusRequestSerializer(serializers.Serializer):
    status = serializers.CharField()


class CreateRetestRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5)
