import uuid
from django.db import models


class TestCategory(models.TextChoices):
    AP = 'AP', 'Apparent Porosity (AP)'
    BD = 'BD', 'Bulk Density (BD)'
    TRUE_DENSITY = 'TRUE_DENSITY', 'True Density'
    TRUE_POROSITY = 'TRUE_POROSITY', 'True Porosity'
    CCS = 'CCS', 'Cold Crushing Strength (CCS)'
    PLC = 'PLC', 'Permanent Linear Change (PLC)'
    TC = 'TC', 'Thermal Conductivity (TC)'
    CREEP = 'CREEP', 'Creep in Compression'
    RUL = 'RUL', 'Refractoriness Under Load (RUL)'
    CHEMICAL_ANALYSIS = 'CHEMICAL_ANALYSIS', 'Chemical Analysis (WD-XRF / Wet)'
    GRAIN_SIZE = 'GRAIN_SIZE', 'Grain Size Distribution'
    FLOW = 'FLOW', 'Flowability of Monolithics'
    ABRASION = 'ABRASION', 'Abrasion Resistance'
    ALKALI_RESISTANCE = 'ALKALI_RESISTANCE', 'Alkali Resistance'
    BONDING_STRENGTH = 'BONDING_STRENGTH', 'Bonding Strength'
    JOINT_STABILITY = 'JOINT_STABILITY', 'Joint Stability'
    MOR = 'MOR', 'Modulus of Rupture (Cold / Hot)'
    REVERSIBLE_THERMAL_EXP = 'REVERSIBLE_THERMAL_EXP', 'Reversible Thermal Expansion'
    ASH_CONTENT = 'ASH_CONTENT', 'Ash Content'
    RESIDUAL_QUARTZ = 'RESIDUAL_QUARTZ', 'Residual Quartz'


class TestDefinition(models.Model):
    """
    Core R-01 test category definition.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=40, choices=TestCategory.choices, unique=True)
    name = models.CharField(max_length=150)
    discipline = models.CharField(
        max_length=40,
        choices=[('PHYSICAL', 'Physical'), ('MECHANICAL', 'Mechanical'), ('THERMAL', 'Thermal'), ('CHEMICAL', 'Chemical')],
    )
    default_unit = models.CharField(max_length=30)
    specimen_requirement_desc = models.CharField(max_length=200, help_text="e.g. 50mm dia x 50mm height cylinder, ground planar")
    standard_turnaround_days = models.PositiveSmallIntegerField(default=5)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['discipline', 'name']

    def __str__(self):
        return f"{self.name} [{self.code}]"


class TestMethod(models.Model):
    """
    Standardized international method (ISO/ASTM/EN/DIN) mapped per product category.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    test_definition = models.ForeignKey(TestDefinition, on_delete=models.CASCADE, related_name='methods')
    standard_code = models.CharField(max_length=50, help_text="e.g. ISO 5017, ISO 10059-1, ISO 3187, ISO 1893, ISO 12677")
    title = models.CharField(max_length=255)
    organization = models.CharField(max_length=20, choices=[('ISO', 'ISO'), ('ASTM', 'ASTM'), ('EN', 'EN'), ('DIN', 'DIN')])
    applicable_product_category = models.CharField(
        max_length=50,
        help_text="e.g. Dense Shaped, Insulating Firebrick, Monolithics, Mortars",
    )
    is_accredited = models.BooleanField(default=True, help_text="Under ISO/IEC 17025 accredited scope")

    class Meta:
        unique_together = ('test_definition', 'standard_code', 'applicable_product_category')
        ordering = ['standard_code']

    def __str__(self):
        return f"{self.standard_code} - {self.test_definition.code} ({self.applicable_product_category})"


class SpecificationSet(models.Model):
    """
    Specification governance package (e.g. DC-SPEC R-01 Rev 01 / DCTS Silica SLC BFS).
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=50, unique=True, help_text="e.g. DC-SPEC R-01")
    title = models.CharField(max_length=200)
    revision = models.CharField(max_length=20, default='Rev 01')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.code} ({self.revision})"


class SpecificationLimit(models.Model):
    """
    Acceptance limits for specific test definitions, sub-parameters (oxides/RUL temperatures),
    and material grades.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    specification_set = models.ForeignKey(SpecificationSet, on_delete=models.CASCADE, related_name='limits')
    test_definition = models.ForeignKey(TestDefinition, on_delete=models.PROTECT)
    material = models.ForeignKey(
        'projects.Material',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='spec_limits',
    )
    material_grade = models.CharField(max_length=150, help_text="e.g. Silica SLC (BFS) or Mullite-Bonded Corundum")
    parameter_code = models.CharField(
        max_length=40,
        blank=True,
        default='',
        help_text="Specific sub-parameter e.g. BD, AP, CCS, PLC, Al2O3, SiO2, Fe2O3, TiO2, CaO, K2O_Na2O, T0.5, T2, T5",
    )
    min_value = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    max_value = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    unit = models.CharField(max_length=30)
    display_spec_text = models.CharField(
        max_length=80,
        blank=True,
        default='',
        help_text="Formatted DC specification text for CRC reports, e.g. '> 1750', '< ± 0.2', '> 95'",
    )
    is_critical = models.BooleanField(default=True, help_text="Failing this metric causes automatic batch rejection")

    class Meta:
        unique_together = ('specification_set', 'test_definition', 'material_grade', 'parameter_code')
        ordering = ['test_definition__discipline', 'parameter_code']

    def save(self, *args, **kwargs):
        if self.material and not self.material_grade:
            self.material_grade = self.material.name
        if not self.parameter_code and self.test_definition_id:
            self.parameter_code = self.test_definition.code
        super().save(*args, **kwargs)

    def __str__(self):
        param = f" [{self.parameter_code}]" if self.parameter_code else ""
        return f"{self.specification_set.code}: {self.test_definition.code}{param} for {self.material_grade}"


class TestPlanTemplate(models.Model):
    """
    Reusable set of required tests mapped to a refractory material grade or product category.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150, help_text="e.g. Silica SLC (BFS) K-Checker Standard Suite")
    description = models.TextField(blank=True)
    material = models.ForeignKey(
        'projects.Material',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='test_plan_templates',
    )
    material_category = models.CharField(max_length=40, blank=True, default='')
    methods = models.ManyToManyField(TestMethod, related_name='templates')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name
