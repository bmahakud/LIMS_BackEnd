from rest_framework import serializers
from organizations.models import Organization, OrganizationType
from .models import Client, Vendor, Project, Material, MaterialLot




def portal_password_problem(password: str, vendor_code: str = '') -> str:
    """Vendor portal password rule. Returns an error message, or '' if the password is acceptable."""
    if len(password) < 8:
        return 'The portal password must have at least 8 characters.'
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        return 'The portal password must contain at least one letter and one number.'
    if vendor_code and vendor_code.strip() and vendor_code.strip().lower() in password.lower():
        return 'The portal password must not contain the vendor code.'
    return ''


def _taken(model, instance, **lookup) -> bool:
    qs = model.objects.filter(**lookup)
    return (qs.exclude(pk=instance.pk) if instance else qs).exists()


def _refuse(message):
    raise serializers.ValidationError({'detail': message})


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
    has_portal_password = serializers.BooleanField(read_only=True)
    portal_password_must_change = serializers.BooleanField(read_only=True)
    portal_password_changed_at = serializers.DateTimeField(read_only=True)

    class Meta:
        model = Vendor
        fields = [
            'id', 'organization', 'name', 'vendor_code', 'country',
            'organization_name', 'organization_country',
            'status', 'plant_location', 'contact_person', 'contact_email', 'contact_phone',
            'registration_notes', 'iso_certified', 'created_at', 'has_portal_password',
            'portal_password_must_change', 'portal_password_changed_at',
        ]
        extra_kwargs = {'organization': {'required': False}, 'vendor_code': {'validators': []}}

    def validate(self, attrs):
        code, email = attrs.get('vendor_code'), attrs.get('contact_email')
        if code and _taken(Vendor, self.instance, vendor_code__iexact=code):
            _refuse(f'Vendor code {code} is already used by another vendor.')
        if email and _taken(Vendor, self.instance, contact_email__iexact=email):
            _refuse(f'The email {email} is already used by another vendor.')
        name = (attrs.get('organization_name') or '').strip()
        if name and _taken(Vendor, self.instance, organization__name__iexact=name):
            _refuse(f'{name} is already registered as a vendor.')
        return attrs

    def create(self, validated_data):
        org_name = validated_data.pop('organization_name', None)
        org_country = validated_data.pop('organization_country', 'IN')
        if not validated_data.get('organization'):
            if not org_name:
                raise serializers.ValidationError({'organization_name': 'Provide either organization or organization_name.'})
            org = Organization.objects.filter(name__iexact=org_name.strip()).first() or Organization.objects.create(
                name=org_name.strip(), org_type=OrganizationType.REFRACTORY_MANUFACTURER,
                country=org_country[:2].upper(),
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
    portal_password = serializers.CharField(required=False, allow_blank=True, write_only=True, default='')

    def validate_portal_password(self, value):
        if value:
            problem = portal_password_problem(value, self.initial_data.get('vendor_code', ''))
            if problem:
                raise serializers.ValidationError(problem)
        return value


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
        extra_kwargs = {'code': {'validators': []}}

    def validate(self, attrs):
        code = attrs.get('code')
        if code and _taken(Project, self.instance, code__iexact=code):
            _refuse(f'Project code {code} already exists.')
        return attrs


class MaterialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Material
        fields = [
            'id', 'code', 'name', 'dc_code', 'category',
            'nominal_al2o3_pct', 'nominal_sio2_pct', 'max_service_temp_c',
        ]
        extra_kwargs = {'code': {'validators': []}}

    def validate(self, attrs):
        code, name = attrs.get('code'), attrs.get('name')
        if code and _taken(Material, self.instance, code__iexact=code):
            _refuse(f'Material code {code} already exists.')
        if name and _taken(Material, self.instance, name__iexact=name):
            _refuse(f'Material grade {name} already exists.')
        return attrs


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
        validators = []  # replaced by validate() below: ignores upper/lower case and gives a clear message

    def validate(self, attrs):
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        lot_number = attrs.get('lot_number') or getattr(self.instance, 'lot_number', '')
        if _taken(MaterialLot, self.instance, project=project, lot_number__iexact=lot_number):
            _refuse(f'Lot number {lot_number} already exists in project {project.code}.')
        return attrs
