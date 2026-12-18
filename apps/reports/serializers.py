from rest_framework import serializers
from .models import LaboratoryReport, ConsolidatedReport, ReportRevision


class LaboratoryReportSerializer(serializers.ModelSerializer):
    sample_code = serializers.CharField(source='sample.sample_code', read_only=True)
    crc_code = serializers.CharField(source='sample.crc_code', read_only=True, allow_null=True)
    issued_by_name = serializers.CharField(source='issued_by.get_full_name', read_only=True)
    outcome = serializers.CharField(source='final_decision.outcome', read_only=True, default=None)
    outcome_label = serializers.CharField(source='final_decision.get_outcome_display', read_only=True, default=None)
    withdrawn_by_name = serializers.CharField(source='withdrawn_by.get_full_name', read_only=True, default=None)

    class Meta:
        model = LaboratoryReport
        fields = [
            'id', 'report_number', 'sample', 'sample_code', 'crc_code',
            'status', 'revision_number', 'report_snapshot_json',
            'sha256_hash', 'issued_by', 'issued_by_name',
            'issued_at', 'created_at', 'outcome', 'outcome_label',
            'withdrawn_at', 'withdrawn_by_name', 'withdrawal_reason',
        ]


class ConsolidatedReportSerializer(serializers.ModelSerializer):
    project_code = serializers.CharField(source='project.code', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.get_full_name', read_only=True)

    class Meta:
        model = ConsolidatedReport
        fields = [
            'id', 'crc_number', 'project', 'project_code', 'title',
            'status', 'samples', 'report_snapshot_json', 'sha256_hash',
            'approved_by', 'approved_by_name', 'approved_at', 'created_at',
        ]


class IssueReportRequestSerializer(serializers.Serializer):
    sample_id = serializers.UUIDField()
    specification_set_id = serializers.UUIDField()
    outcome = serializers.CharField()
    decision_notes = serializers.CharField(allow_blank=True, default='')


class IssueConsolidatedCRCRequestSerializer(serializers.Serializer):
    project_id = serializers.UUIDField()
    sample_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1)
    specification_set_id = serializers.UUIDField()
    outcome = serializers.CharField()
    decision_notes = serializers.CharField(allow_blank=True, default='')
    title = serializers.CharField(required=False, default='Ceramics Research Centre — Registration Form for Physical and Chemical Test Results')
