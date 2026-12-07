from rest_framework import serializers
from .models import Inquiry, Notification, DevicePushToken


class InquiryCreateSerializer(serializers.ModelSerializer):
    testRequirements = serializers.ListField(
        child=serializers.CharField(max_length=150),
        required=False,
        source='test_requirements'
    )
    sampleType = serializers.CharField(max_length=150, required=False, allow_blank=True, source='sample_type')

    class Meta:
        model = Inquiry
        fields = [
            'id', 'name', 'organization', 'email', 'phone',
            'sampleType', 'timeline', 'message', 'testRequirements',
            'created_at'
        ]
        read_only_fields = ['id', 'created_at']

    def validate_name(self, value):
        if len(value.strip()) < 2:
            raise serializers.ValidationError("Name must be at least 2 characters long.")
        return value.strip()

    def validate_message(self, value):
        if len(value.strip()) < 10:
            raise serializers.ValidationError("Please provide at least 10 characters detailing your request.")
        return value.strip()


class NotificationSerializer(serializers.ModelSerializer):
    sample_code = serializers.CharField(source='sample.sample_code', read_only=True)
    work_order_number = serializers.CharField(source='work_order.order_number', read_only=True)
    instrument_name = serializers.CharField(source='instrument.name', read_only=True)

    class Meta:
        model = Notification
        fields = [
            'id', 'title', 'message', 'event_type',
            'sample', 'sample_code',
            'work_order', 'work_order_number',
            'instrument', 'instrument_name',
            'is_read', 'read_at', 'created_at'
        ]
        read_only_fields = ['id', 'title', 'message', 'event_type', 'sample', 'work_order', 'instrument', 'created_at']


class DevicePushTokenSerializer(serializers.ModelSerializer):
    class Meta:
        model = DevicePushToken
        fields = ['id', 'token', 'platform', 'is_active', 'updated_at', 'created_at']
        read_only_fields = ['id', 'is_active', 'updated_at', 'created_at']
