import uuid
from django.db import models
from django.db.models.functions import Lower
from organizations.models import Organization


class Client(models.Model):
    """
    Steelmaker, EPC contractor, or plant owner entity.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name='client_profile')
    industry_segment = models.CharField(max_length=100, default='Integrated Blast Furnace Steelmaking')
    contact_person = models.CharField(max_length=150, blank=True)
    contact_email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Client: {self.organization.name}"


class VendorStatus(models.TextChoices):
    PENDING_APPROVAL = 'PENDING_APPROVAL', 'Pending Admin Approval'
    APPROVED = 'APPROVED', 'Danieli Corus Approved'
    REJECTED = 'REJECTED', 'Rejected / Inactive'


class Vendor(models.Model):
    """
    Refractory manufacturer or material supplier.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name='vendor_profile')
    vendor_code = models.CharField(max_length=50, unique=True, help_text="e.g. VEND-RHIMAG-01")
    status = models.CharField(max_length=30, choices=VendorStatus.choices, default=VendorStatus.APPROVED)
    plant_location = models.CharField(max_length=255, blank=True)
    contact_person = models.CharField(max_length=150, blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=50, blank=True)
    registration_notes = models.TextField(blank=True)
    iso_certified = models.BooleanField(default=True)
    # Hashed vendor-portal password (django.contrib.auth.hashers); empty until set.
    portal_password = models.CharField(max_length=128, blank=True, default='')
    # Set when DC staff reset the password: the vendor must choose their own at next sign-in.
    portal_password_must_change = models.BooleanField(default=False)
    portal_password_changed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Vendors sign in with either of these, so each must point to exactly one vendor (upper/lower case ignored).
        constraints = [
            models.UniqueConstraint(Lower('vendor_code'), name='vendor_code_unique_ci'),
            models.UniqueConstraint(Lower('contact_email'), condition=~models.Q(contact_email=''),
                                    name='vendor_contact_email_unique_ci'),
        ]

    def __str__(self):
        return f"Vendor: {self.organization.name} [{self.vendor_code}] ({self.status})"

    @property
    def has_portal_password(self) -> bool:
        return bool(self.portal_password)

    def set_portal_password(self, raw: str) -> None:
        from django.contrib.auth.hashers import make_password
        self.portal_password = make_password(raw)

    @property
    def portal_password_fingerprint(self) -> str:
        """Short HMAC of the stored hash: changes whenever the password changes, so old sessions end."""
        from django.utils.crypto import salted_hmac
        return salted_hmac('lims.vendor-portal-pw', self.portal_password or '-').hexdigest()[:16]

    def check_portal_password(self, raw: str) -> bool:
        from django.contrib.auth.hashers import check_password
        return bool(self.portal_password) and check_password(raw, self.portal_password)


class VendorNotification(models.Model):
    """Updates shown to a vendor inside their portal (sample received, certificate released, ...)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='portal_notifications')
    sample = models.ForeignKey('samples.Sample', on_delete=models.CASCADE, null=True, blank=True, related_name='vendor_notifications')
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.vendor.vendor_code}: {self.title}"


class Project(models.Model):
    """
    Relining campaign or construction milestone (e.g. Tata Steel IJmuiden BF-6 Campaign 2026).
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=50, unique=True, db_index=True, help_text="e.g. BF6-RELINING-2026")
    name = models.CharField(max_length=255)
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name='projects')
    plant_asset = models.CharField(max_length=150, help_text="Blast Furnace 6 / Stove 61")
    start_date = models.DateField()
    target_completion = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return f"{self.code} - {self.name}"


class MaterialType(models.TextChoices):
    SHAPED_DENSE = 'SHAPED_DENSE', 'Dense Shaped Refractory Bricks'
    INSULATING_FIREBRICK = 'INSULATING_FIREBRICK', 'Insulating Firebricks (IFB)'
    UNSHAPED_CASTABLE = 'UNSHAPED_CASTABLE', 'Unshaped Monolithics & Castables'
    MORTARS = 'MORTARS', 'Refractory Mortars & Jointing Mixes'
    CARBON_MICROPOROUS = 'CARBON_MICROPOROUS', 'Carbon & Microporous Blocks'
    SILICA_CHECKERS = 'SILICA_CHECKERS', 'Silica / Andalusite Stove Checkers'


class Material(models.Model):
    """
    Catalogued refractory material grade / formula.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, help_text="e.g. Silica SLC (BFS) or Mullite-Bonded Corundum Brick")
    code = models.CharField(max_length=50, unique=True, help_text="e.g. MAT-SLC-01")
    dc_code = models.CharField(max_length=80, blank=True, default='', help_text="Danieli Corus shape/product code, e.g. K (checker)")
    category = models.CharField(max_length=40, choices=MaterialType.choices)
    nominal_al2o3_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    nominal_sio2_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    max_service_temp_c = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.code})"


class MaterialLot(models.Model):
    """
    Specific manufactured lot or production delivery under a Project.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lot_number = models.CharField(max_length=100, db_index=True, help_text="e.g. Lot #P004934-M2")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='material_lots')
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name='lots')
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name='supplied_lots')
    quantity_units = models.PositiveIntegerField(help_text="Total number of whole refractory units produced")
    manufacturing_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('project', 'lot_number')
        constraints = [
            models.UniqueConstraint('project', Lower('lot_number'), name='material_lot_number_unique_ci'),
        ]
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.lot_number} ({self.material.name})"
