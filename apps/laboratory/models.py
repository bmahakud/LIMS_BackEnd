import uuid
from django.db import models
from django.utils import timezone
from organizations.models import Facility, LaboratoryArea


class LabType(models.TextChoices):
    GENERAL = 'GENERAL', 'General Refractory Laboratory'
    PHYSICAL = 'PHYSICAL', 'Physical Properties Laboratory (AP/BD/Sieve)'
    CHEMICAL = 'CHEMICAL', 'Chemical Analysis Laboratory (XRF/Wet)'
    MECHANICAL = 'MECHANICAL', 'Mechanical Testing Laboratory (CCS/MOR)'
    THERMAL = 'THERMAL', 'High-Temperature Thermal Laboratory (PLC/Creep/RUL/TC)'


class InstrumentInterfaceType(models.TextChoices):
    MANUAL = 'MANUAL', 'Manual Entry'
    SERIAL_USB = 'SERIAL_USB', 'Serial / USB COM (Balance / Caliper)'
    FILE_WATCH = 'FILE_WATCH', 'PC File Export Watcher (XRF / Thermal)'
    PLC_MODBUS = 'PLC_MODBUS', 'Industrial PLC (Modbus-TCP / OPC-UA)'
    PC_SOFTWARE = 'PC_SOFTWARE', 'Connected PC Software (Creep / RUL)'


class Laboratory(models.Model):
    """
    Accredited testing laboratory division hosted at a physical Facility.
    Supports multi-lab structures per facility (Physical, Chemical, Thermal, Mechanical).
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='laboratories')
    code = models.CharField(max_length=50, blank=True, default='', help_text="e.g. LAB-PHYS, LAB-CHEM, LAB-THERM")
    name = models.CharField(max_length=200)
    lab_type = models.CharField(max_length=30, choices=LabType.choices, default=LabType.GENERAL)
    accreditation_scope = models.CharField(max_length=150, default='ISO/IEC 17025:2017 Accredited')
    is_operational = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['facility', 'name']

    def __str__(self):
        return f"{self.name} [{self.facility.code}]"


class Instrument(models.Model):
    """
    Calibrated laboratory apparatus (high-temperature furnace, load frame, XRF spectrometer, balances).
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset_tag = models.CharField(max_length=50, unique=True, help_text="e.g. EQ-FURN-01")
    machine_sl_no = models.PositiveSmallIntegerField(null=True, blank=True, help_text="DCRS instrument inventory serial # (1-15)")
    name = models.CharField(max_length=150)
    laboratory = models.ForeignKey(Laboratory, on_delete=models.CASCADE, related_name='instruments')
    area = models.ForeignKey(LaboratoryArea, on_delete=models.SET_NULL, null=True, blank=True, related_name='instruments')
    manufacturer = models.CharField(max_length=100)
    model_number = models.CharField(max_length=100)
    serial_number = models.CharField(max_length=100, unique=True)
    interface_type = models.CharField(
        max_length=30,
        choices=InstrumentInterfaceType.choices,
        default=InstrumentInterfaceType.MANUAL,
    )
    max_temperature_c = models.PositiveIntegerField(null=True, blank=True)
    max_load_kn = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    is_operational = models.BooleanField(default=True)
    next_calibration_due = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['asset_tag']

    @property
    def is_calibration_valid(self) -> bool:
        if not self.is_operational:
            return False
        if self.next_calibration_due is None:
            return True
        return self.next_calibration_due >= timezone.localdate()

    def __str__(self):
        return f"{self.asset_tag} - {self.name} ({self.laboratory.facility.code})"
