import uuid
from django.db import models
from django.conf import settings
from organizations.models import Facility
from projects.models import MaterialLot


class SampleStatus(models.TextChoices):
    REGISTERED = 'REGISTERED', 'Registered at Origin'
    DISPATCHED = 'DISPATCHED', 'Dispatched in Transit'
    RECEIVED = 'RECEIVED', 'Received at Laboratory'
    PREPARATION = 'PREPARATION', 'Specimen Preparation / Diamond Cutting'
    TESTING = 'TESTING', 'Active Testing on Benches'
    QA_REVIEW = 'QA_REVIEW', 'QA Outlier & Tolerance Review'
    REPORT_ISSUED = 'REPORT_ISSUED', 'Inspection Certificate Released'
    STORED = 'STORED', 'Archived in Counter-Sample Storage'

    # Exception states
    HELD_DAMAGED = 'HELD_DAMAGED', 'Held: Packaging Damage / Moisture Exposure'
    REJECTED = 'REJECTED', 'Rejected / Non-Compliant Lot'


class SampleCategory(models.TextChoices):
    BRICKS = 'BRICKS', 'Bricks'
    CASTABLE = 'CASTABLE', 'Castable / Monolithic'
    INSULATION = 'INSULATION', 'Insulation'
    MORTAR = 'MORTAR', 'Mortar / Jointing Mix'
    OTHER = 'OTHER', 'Other / Custom Refractory'


class Sample(models.Model):
    """
    Permanent laboratory sample parent entity. Retains single permanent record across facilities.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample_code = models.CharField(max_length=50, unique=True, db_index=True, help_text="e.g. Lot 10 kka/01 or DC-SMP-2026-0842")
    crc_code = models.CharField(max_length=50, unique=True, null=True, blank=True, db_index=True, help_text="CRC Lab Code e.g. 87563")
    qr_code_token = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True, help_text="Unique barcode/QR scan token")
    material_lot = models.ForeignKey(MaterialLot, on_delete=models.PROTECT, related_name='samples')
    current_facility = models.ForeignKey(Facility, on_delete=models.PROTECT, related_name='housed_samples')
    sample_category = models.CharField(max_length=30, choices=SampleCategory.choices, default=SampleCategory.BRICKS)
    status = models.CharField(max_length=30, choices=SampleStatus.choices, default=SampleStatus.REGISTERED)
    quantity_bricks = models.PositiveIntegerField(help_text="Whole refractory brick units in lot delivery")
    sampling_date = models.DateField()
    sampled_by = models.CharField(max_length=150, help_text="Inspector who sampled per ISO 5022 / R-01")
    lead_time_days = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Lead time required for testing (R-01 checklist)")
    expected_start_date = models.DateField(null=True, blank=True, help_text="Expected start date of testing (R-01 checklist)")
    is_counter_sample = models.BooleanField(default=False, help_text="Retained per Procedure R-01 for future reference")
    retest_of = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='retest_samples',
        help_text="Links a retest sample (e.g. 87563-RT1) to its original sample record",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.qr_code_token:
            self.qr_code_token = f"DCQR-{uuid.uuid4().hex[:12].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.sample_code} ({self.material_lot.lot_number}) [{self.get_status_display()}]"


class SampleTestChecklist(models.Model):
    """
    Digital version of Danieli Corus Procedure R-01 Page 5 Checklist.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample = models.OneToOneField(Sample, on_delete=models.CASCADE, related_name='test_checklist')
    tests_selected = models.JSONField(
        default=list,
        blank=True,
        help_text="List of selected TestCategory codes e.g. ['AP', 'BD', 'CCS', 'PLC', 'CREEP', 'RUL', 'CHEMICAL_ANALYSIS']",
    )
    ccs_temp_c = models.PositiveIntegerField(null=True, blank=True)
    ccs_soaking_hours = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    plc_temp_c = models.PositiveIntegerField(null=True, blank=True)
    plc_soaking_hours = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    tc_temperatures_c = models.JSONField(default=list, blank=True, help_text="Thermal Conductivity temperatures [T1, T2, T3, T4]")
    chemical_elements = models.JSONField(
        default=list,
        blank=True,
        help_text="Selected chemical elements e.g. ['Al2O3', 'SiO2', 'Fe2O3', 'TiO2', 'K2O', 'Na2O', 'CaO', 'MgO', 'P2O5']",
    )
    other_tests_description = models.TextField(blank=True)
    # Phase 2 predefined test mapping: which standard set was applied, which tests were
    # added on top of it, and the mandatory reason for those manual add-ons.
    preset_key = models.CharField(max_length=60, blank=True, default='', help_text="Predefined test set applied, e.g. DENSE_SILICA")
    additional_tests = models.JSONField(default=list, blank=True, help_text="Tests manually added beyond the predefined set")
    additional_tests_reason = models.TextField(blank=True, default='', help_text="Reason for the manual add-on tests")
    testing_standards_followed = models.TextField(blank=True, default='DC Procedure R-01 / ISO Standards')
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='created_checklists')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"R-01 Checklist for {self.sample.sample_code} ({len(self.tests_selected)} tests)"


class SampleCollection(models.Model):
    """
    On-site representative sampling record per ISO 5022.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample = models.OneToOneField(Sample, on_delete=models.CASCADE, related_name='collection_record')
    location_description = models.CharField(max_length=200, help_text="Pallet numbers, kiln car IDs, or warehouse bay")
    sampling_protocol = models.CharField(max_length=100, default='ISO 5022 / Procedure R-01 §1')
    courier_tracking_no = models.CharField(max_length=100, blank=True)
    dispatch_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PackagingCondition(models.TextChoices):
    INTACT = 'INTACT', 'Intact Pallet & Moisture Barrier'
    DAMAGED_CRUSHED = 'DAMAGED_CRUSHED', 'Physical Pallet Damage / Crushed'
    DAMAGED_MOISTURE = 'DAMAGED_MOISTURE', 'Moisture Wrap Compromised'
    DAMAGED_CHIPPED = 'DAMAGED_CHIPPED', 'Excessive Corner Chipping'


class SampleReceipt(models.Model):
    """
    Formal receipt and intake checklist verification at testing facility.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample = models.OneToOneField(Sample, on_delete=models.CASCADE, related_name='receipt_record')
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='received_samples')
    received_date = models.DateTimeField(auto_now_add=True)
    packaging_condition = models.CharField(max_length=40, choices=PackagingCondition.choices, default=PackagingCondition.INTACT)
    moisture_barrier_intact = models.BooleanField(default=True)
    heat_numbers_verified = models.BooleanField(default=True)
    is_accepted = models.BooleanField(default=True)
    discrepancy_remarks = models.TextField(blank=True)

    def __str__(self):
        return f"Receipt for {self.sample.sample_code} (Accepted={self.is_accepted})"


class SamplePhoto(models.Model):
    """
    Photographic evidence of intake pallets, damage, or witness core sections.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample = models.ForeignKey(Sample, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='sample_photos/', null=True, blank=True)
    image_url = models.CharField(max_length=500, blank=True, default='', help_text="Stored asset URL")
    caption = models.CharField(max_length=255)
    is_damage_evidence = models.BooleanField(default=False)
    uploaded_at = models.DateTimeField(auto_now_add=True)


class SpecimenStatus(models.TextChoices):
    PREPARED = 'PREPARED', 'Prepared & Ground Planar'
    ASSIGNED = 'ASSIGNED', 'Assigned to Work Order'
    TESTING = 'TESTING', 'Under Active Test'
    TESTED = 'TESTED', 'Tested (Destructive)'
    REJECTED = 'REJECTED', 'Specimen Rejected (Cutting Defect / Microcrack)'


class Specimen(models.Model):
    """
    Sub-sampled physical testing specimen prepared from parent brick (Child specimen).
    Tracks parent-child genealogy.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    specimen_code = models.CharField(max_length=60, unique=True, db_index=True, help_text="e.g. DC-SMP-2026-0842-SP01")
    parent_sample = models.ForeignKey(Sample, on_delete=models.CASCADE, related_name='specimens')
    sub_index = models.PositiveSmallIntegerField(help_text="Specimen index #1, #2, #3...")
    geometry = models.CharField(max_length=100, help_text="e.g. Cylinder 50mm dia x 50mm h or Prism 150x25x25mm")
    length_mm = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    width_mm = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    height_mm = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    planarity_checked = models.BooleanField(default=True, help_text="Ground planar to ±0.05 mm per ISO norms")
    status = models.CharField(max_length=30, choices=SpecimenStatus.choices, default=SpecimenStatus.PREPARED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('parent_sample', 'sub_index')
        ordering = ['parent_sample', 'sub_index']

    def __str__(self):
        return f"{self.specimen_code} ({self.geometry})"


class PreparationRecord(models.Model):
    """
    Record of diamond saw cutting and planar grinding before testing.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    specimen = models.OneToOneField(Specimen, on_delete=models.CASCADE, related_name='preparation_record')
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='prepared_specimens')
    cutting_tool_used = models.CharField(max_length=100, default='Diamond Wet Saw')
    grinding_surface_dry = models.BooleanField(default=True)
    drying_oven_temp_c = models.PositiveIntegerField(default=110, help_text="Drying temperature (110°C) per ISO norms")
    drying_duration_hours = models.DecimalField(max_digits=4, decimal_places=1, default=12.0)
    completed_at = models.DateTimeField(auto_now_add=True)


class SampleTransfer(models.Model):
    """
    Chain-of-custody transfer between testing bays or external sister laboratories.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample = models.ForeignKey(Sample, on_delete=models.CASCADE, related_name='transfers')
    from_facility = models.ForeignKey(Facility, on_delete=models.PROTECT, related_name='outbound_transfers')
    to_facility = models.ForeignKey(Facility, on_delete=models.PROTECT, related_name='inbound_transfers')
    transferred_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=200, help_text="Specialized high-temp creep or WD-XRF testing")
    transferred_at = models.DateTimeField(auto_now_add=True)
