from rest_framework import serializers
from organizations.models import Organization, OrganizationType
from .models import Client, Vendor, Project, Material, MaterialLot


class ClientSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='organization.name', read_only=True)
    country = serializers.CharField(source='organization.country', read_only=True)
    organization_name = serializers.CharField(write_only=True, required=False)
    organization_country = serializers.CharField(write_only=True, required=False, default='IN')

    class Meta:
        model = Client
        fields = [
            'id', 'organization', 'name', 'country',
            'organization_name', 'organization_country',
            'industry_segment', 'contact_person', 'contact_email', 'created_at',
        ]
        extra_kwargs = {'organization': {'required': False}}

    def create(self, validated_data):
        org_name = validated_data.pop('organization_name', None)
        org_country = validated_data.pop('organization_country', 'IN')
        if not validated_data.get('organization'):
            if not org_name:
                raise serializers.ValidationError({'organization_name': 'Provide either organization or organization_name.'})
            org, _ = Organization.objects.get_or_create(
                name=org_name.strip(),
                defaults={'org_type': OrganizationType.STEELMAKER_CLIENT, 'country': org_country[:2].upper()},
            )
            validated_data['organization'] = org
        return super().create(validated_data)


class VendorSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='organization.name', read_only=True)
    country = serializers.CharField(source='organization.country', read_only=True)
    organization_name = serializers.CharField(write_only=True, required=False)
    organization_country = serializers.CharField(write_only=True, required=False, default='IN')

    class Meta:
        model = Vendor
        fields = [
            'id', 'organization', 'name', 'vendor_code', 'country',
            'organization_name', 'organization_country',
            'status', 'plant_location', 'contact_person', 'contact_email', 'contact_phone',
            'registration_notes', 'iso_certified', 'created_at',
        ]
        extra_kwargs = {'organization': {'required': False}}

    def create(self, validated_data):
        org_name = validated_data.pop('organization_name', None)
        org_country = validated_data.pop('organization_country', 'IN')
        if not validated_data.get('organization'):
            if not org_name:
                raise serializers.ValidationError({'organization_name': 'Provide either organization or organization_name.'})
            org, _ = Organization.objects.get_or_create(
                name=org_name.strip(),
                defaults={'org_type': OrganizationType.REFRACTORY_MANUFACTURER, 'country': org_country[:2].upper()},
            )
            validated_data['organization'] = org
        return super().create(validated_data)


class VendorPublicRegisterSerializer(serializers.Serializer):
    company_name = serializers.CharField(max_length=255)
    vendor_code = serializers.CharField(max_length=50)
    country = serializers.CharField(max_length=2, default='IN')
    plant_location = serializers.CharField(max_length=255)
    contact_person = serializers.CharField(max_length=150)
    contact_email = serializers.EmailField()
    contact_phone = serializers.CharField(max_length=50)
    iso_certified = serializers.BooleanField(default=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class VendorDispatchLotSerializer(serializers.Serializer):
    lot_number = serializers.CharField(max_length=100)
    project_id = serializers.UUIDField()
    material_grade = serializers.CharField(max_length=150)
    quantity_bricks = serializers.IntegerField(default=5)
    transporter_lr = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    kiln_firing_date = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class ProjectSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.organization.name', read_only=True)

    class Meta:
        model = Project
        fields = [
            'id', 'code', 'name', 'client', 'client_name',
            'plant_asset', 'start_date', 'target_completion', 'is_active', 'created_at',
        ]


class MaterialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Material
        fields = [
            'id', 'code', 'name', 'dc_code', 'category',
            'nominal_al2o3_pct', 'nominal_sio2_pct', 'max_service_temp_c',
        ]


class MaterialLotSerializer(serializers.ModelSerializer):
    material_name = serializers.CharField(source='material.name', read_only=True)
    material_code = serializers.CharField(source='material.code', read_only=True)
    material_dc_code = serializers.CharField(source='material.dc_code', read_only=True)
    project_code = serializers.CharField(source='project.code', read_only=True)
    vendor_name = serializers.CharField(source='vendor.organization.name', read_only=True)

    class Meta:
        model = MaterialLot
        fields = [
            'id', 'lot_number', 'project', 'project_code',
            'material', 'material_name', 'material_code', 'material_dc_code',
            'vendor', 'vendor_name', 'quantity_units',
            'manufacturing_date', 'created_at',
        ]
