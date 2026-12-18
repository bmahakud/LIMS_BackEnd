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


class InstrumentBridgeKey(models.Model):
    """
    Key that lets the Instrument Bridge program on a lab PC send one instrument's readings to
    the LIMS (hardware integration). Only a SHA-256 hash of the key is stored; the key itself
    is shown once when it is created (manage.py create_bridge_key). A key works for exactly
    one instrument and can be switched off at any time.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name='bridge_keys')
    name = models.CharField(max_length=100, help_text="e.g. 'XRF lab PC'")
    key_prefix = models.CharField(max_length=16, help_text="First characters of the key, to recognise it")
    key_hash = models.CharField(max_length=64, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Instrument Bridge Key'
        verbose_name_plural = 'Instrument Bridge Keys'

    def __str__(self):
        return f"{self.name} → {self.instrument.asset_tag} ({'active' if self.is_active else 'off'})"


class TimerPurpose(models.TextChoices):
    DRYING = 'DRYING', 'Drying (oven)'
    FIRING = 'FIRING', 'Firing (furnace)'
    MIXING = 'MIXING', 'Mixing (castable mixer)'
    OTHER = 'OTHER', 'Other timed step'


class TimerStatus(models.TextChoices):
    RUNNING = 'RUNNING', 'Running'
    FINISHED = 'FINISHED', 'Time reached'
    STOPPED = 'STOPPED', 'Stopped / unloaded'


class EquipmentTimer(models.Model):
    """
    A timed step on a machine without a data connection (drying oven, firing furnace, castable mixer).
    The person enters the load time and the duration; the LIMS works out the finish time, alerts the
    person (web bell + phone) when it is reached, and records when the material was actually taken out.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instrument = models.ForeignKey(Instrument, on_delete=models.PROTECT, related_name='timers')
    purpose = models.CharField(max_length=20, choices=TimerPurpose.choices, default=TimerPurpose.OTHER)
    sample = models.ForeignKey('samples.Sample', on_delete=models.SET_NULL, null=True, blank=True, related_name='equipment_timers')
    label = models.CharField(max_length=200, blank=True, help_text="What is inside, e.g. specimen codes or tray number")
    set_temperature_c = models.PositiveIntegerField(null=True, blank=True)
    duration_minutes = models.PositiveIntegerField()
    started_at = models.DateTimeField()
    ends_at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=20, choices=TimerStatus.choices, default=TimerStatus.RUNNING, db_index=True)
    started_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT, related_name='started_timers')
    notified_at = models.DateTimeField(null=True, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT, null=True, blank=True, related_name='stopped_timers')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['ends_at']

    def __str__(self):
        return f"{self.instrument.asset_tag} {self.get_purpose_display()} until {self.ends_at:%Y-%m-%d %H:%M}"


class MaintenanceType(models.TextChoices):
    PREVENTIVE = 'PREVENTIVE', 'Preventive maintenance'
    BREAKDOWN = 'BREAKDOWN', 'Breakdown'
    REPAIR = 'REPAIR', 'Repair'
    SERVICE = 'SERVICE', 'Service visit'
    OTHER = 'OTHER', 'Other'


class InstrumentMaintenance(models.Model):
    """Maintenance history of an instrument (ISO/IEC 17025 equipment records). Entries are never deleted."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instrument = models.ForeignKey(Instrument, on_delete=models.PROTECT, related_name='maintenance_records')
    maintenance_type = models.CharField(max_length=20, choices=MaintenanceType.choices, default=MaintenanceType.PREVENTIVE)
    performed_on = models.DateField()
    description = models.TextField()
    performed_by = models.CharField(max_length=150, blank=True, help_text="Engineer or service company")
    downtime_hours = models.DecimalField(max_digits=7, decimal_places=1, null=True, blank=True)
    next_due = models.DateField(null=True, blank=True, help_text="Next planned maintenance")
    recorded_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT, related_name='maintenance_records')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-performed_on', '-created_at']

    def __str__(self):
        return f"{self.instrument.asset_tag} {self.get_maintenance_type_display()} {self.performed_on}"
