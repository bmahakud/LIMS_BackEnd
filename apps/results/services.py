from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple
from django.db import transaction
from audit.models import AuditEvent, AuditAction
from .models import ComparisonQualifier, Measurement, Result, TestRun


class CalculationRegistry:
    """
    Deterministic server-side calculation engine for Danieli Corus refractory testing
    (ISO 5017, ISO 10059-1, ISO 2478, ISO 5013, ISO 1927-3).
    Enforces physical sanity constraints so impossible readings can never produce corrupt data.
    """

    @staticmethod
    def parse_qualified_input(raw_text: str) -> Tuple[Optional[Decimal], str]:
        """
        Parses text like '>1680', '<0.05', '>=85.0', '-0.02', or '2.89' into (numeric_value, qualifier).
        Never treats an observation such as '>1600' as an exact value of 1600.
        """
        raw = str(raw_text).strip()
        if not raw:
            return None, ComparisonQualifier.NONE

        if raw.startswith('>='):
            val_str = raw[2:].strip()
            qual = ComparisonQualifier.GREATER_THAN_OR_EQUAL
        elif raw.startswith('<='):
            val_str = raw[2:].strip()
            qual = ComparisonQualifier.LESS_THAN_OR_EQUAL
        elif raw.startswith('>'):
            val_str = raw[1:].strip()
            qual = ComparisonQualifier.GREATER_THAN
        elif raw.startswith('<'):
            val_str = raw[1:].strip()
            qual = ComparisonQualifier.LESS_THAN
        elif raw.startswith('~'):
            val_str = raw[1:].strip()
            qual = ComparisonQualifier.APPROX
        else:
            val_str = raw
            qual = ComparisonQualifier.NONE

        try:
            num = Decimal(val_str)
            return num, qual
        except Exception:
            return None, qual

    @classmethod
    def calculate_cold_crushing_strength(cls, peak_load_n: Decimal, area_mm2: Decimal) -> Decimal:
        """
        ISO 10059-1: CCS (MPa) = F_max (N) / A (mm²).
        1 N/mm² = 1 MPa.
        """
        if peak_load_n < Decimal('0'):
            raise ValueError("Peak crushing load cannot be negative.")
        if area_mm2 <= Decimal('0'):
            raise ValueError("Cross-sectional area must be positive.")
        return (peak_load_n / area_mm2).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)

    @classmethod
    def _validate_archimedes_masses(
        cls,
        dry_mass_g: Decimal,
        soaked_mass_g: Decimal,
        hydrostatic_mass_g: Decimal,
    ) -> Decimal:
        if dry_mass_g <= Decimal('0'):
            raise ValueError("Dry mass (m1) must be positive.")
        if soaked_mass_g < dry_mass_g:
            raise ValueError("Saturated mass (m3) cannot be less than dry mass (m1).")
        denom = soaked_mass_g - hydrostatic_mass_g
        if denom <= Decimal('0'):
            raise ValueError("Bulk volume (soaked mass - hydrostatic mass) must be positive.")
        return denom

    @classmethod
    def calculate_bulk_density(
        cls,
        dry_mass_g: Decimal,
        soaked_mass_g: Decimal,
        hydrostatic_mass_g: Decimal,
        water_density_g_cm3: Decimal = Decimal('1.000'),
        unit: str = 'kg/m3',
    ) -> Decimal:
        """
        ISO 5017: Bulk Density = [m1 / (m3 - m2)] * rho_liq.
        Returns kg/m3 by default (matching Danieli Corus CRC certificate format, e.g. 1859 kg/m3),
        or g/cm3 when unit='g/cm3'.
        """
        if water_density_g_cm3 <= Decimal('0'):
            raise ValueError("Immersion liquid density must be positive.")
        denom = cls._validate_archimedes_masses(dry_mass_g, soaked_mass_g, hydrostatic_mass_g)
        bd_g_cm3 = (dry_mass_g / denom) * water_density_g_cm3
        if unit == 'g/cm3':
            return bd_g_cm3.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if unit == 'kg/m3':
            return (bd_g_cm3 * Decimal('1000')).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        raise ValueError(f"Unsupported bulk density unit '{unit}'. Use 'kg/m3' or 'g/cm3'.")

    @classmethod
    def calculate_apparent_porosity(
        cls,
        dry_mass_g: Decimal,
        soaked_mass_g: Decimal,
        hydrostatic_mass_g: Decimal,
    ) -> Decimal:
        """
        ISO 5017: Apparent Porosity (%) = [(m3 - m1) / (m3 - m2)] * 100.
        """
        denom = cls._validate_archimedes_masses(dry_mass_g, soaked_mass_g, hydrostatic_mass_g)
        return (((soaked_mass_g - dry_mass_g) / denom) * Decimal('100.0')).quantize(
            Decimal('0.1'), rounding=ROUND_HALF_UP
        )

    @classmethod
    def calculate_permanent_linear_change(
        cls,
        initial_length_mm: Decimal,
        final_length_mm: Decimal,
    ) -> Decimal:
        """
        ISO 2478 / ISO 2477: PLC (%) = [(L1 - L0) / L0] * 100.
        Positive indicates permanent expansion; negative indicates shrinkage.
        """
        if initial_length_mm <= Decimal('0') or final_length_mm <= Decimal('0'):
            raise ValueError("Initial and final lengths must be positive.")
        return (((final_length_mm - initial_length_mm) / initial_length_mm) * Decimal('100.0')).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )

    @classmethod
    def calculate_modulus_of_rupture(
        cls,
        peak_load_n: Decimal,
        span_mm: Decimal,
        width_mm: Decimal,
        height_mm: Decimal,
    ) -> Decimal:
        """
        ISO 5013: MOR (MPa) = (3 * F_max * L_span) / (2 * b * h^2).
        """
        if peak_load_n < Decimal('0'):
            raise ValueError("Peak load cannot be negative.")
        if span_mm <= Decimal('0') or width_mm <= Decimal('0') or height_mm <= Decimal('0'):
            raise ValueError("Span, width, and height dimensions must be positive.")
        mor = (Decimal('3') * peak_load_n * span_mm) / (Decimal('2') * width_mm * (height_mm ** 2))
        return mor.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)

    @classmethod
    def calculate_sieve_distribution(
        cls,
        total_feed_g: Decimal,
        sieve_weights_g: Dict[str, Decimal],
    ) -> Dict[str, object]:
        """
        ISO 1927-3: Grain Size Distribution across descending sieve meshes.
        """
        if total_feed_g <= Decimal('0'):
            raise ValueError("Total feed mass must be positive.")
        if not sieve_weights_g:
            raise ValueError("At least one sieve weight is required.")

        fractions = []
        cumulative_mass = Decimal('0')
        for mesh, weight in sieve_weights_g.items():
            w = Decimal(str(weight))
            if w < Decimal('0'):
                raise ValueError(f"Sieve weight for mesh '{mesh}' cannot be negative.")
            cumulative_mass += w
            retained_pct = ((w / total_feed_g) * Decimal('100')).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
            cum_pct = ((cumulative_mass / total_feed_g) * Decimal('100')).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
            fractions.append({
                'mesh': mesh,
                'retained_g': str(w),
                'retained_pct': str(retained_pct),
                'cumulative_retained_pct': str(cum_pct),
            })

        recovery_pct = ((cumulative_mass / total_feed_g) * Decimal('100')).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
        return {
            'total_feed_g': str(total_feed_g),
            'total_recovered_g': str(cumulative_mass),
            'mass_recovery_pct': str(recovery_pct),
            'fractions': fractions,
        }

    @classmethod
    def calculate_alkalies_total(cls, k2o_pct: Decimal, na2o_pct: Decimal) -> Decimal:
        if k2o_pct < Decimal('0') or na2o_pct < Decimal('0'):
            raise ValueError("Oxide percentages cannot be negative.")
        return (k2o_pct + na2o_pct).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    @classmethod
    @transaction.atomic
    def execute_and_record_calculation(
        cls,
        *,
        test_run: TestRun,
        formula: str,
        inputs: dict,
        technician,
    ) -> List[Result]:
        """
        Persists raw Measurement records, executes the deterministic ISO formula,
        records synthesized Result row(s), and writes an ISO 17025 AuditEvent.
        """
        formula_key = formula.strip().upper()
        method = test_run.assignment.test_method
        created_results: List[Result] = []
        raw_log: dict = {}

        if formula_key == 'AP_BD':
            m1 = Decimal(str(inputs['dry_mass_g']))
            m3 = Decimal(str(inputs['soaked_mass_g']))
            m2 = Decimal(str(inputs['hydrostatic_mass_g']))
            rho = Decimal(str(inputs.get('water_density_g_cm3', '1.000')))
            bd_unit = inputs.get('bd_unit', 'kg/m3')

            bd_val = cls.calculate_bulk_density(m1, m3, m2, water_density_g_cm3=rho, unit=bd_unit)
            ap_val = cls.calculate_apparent_porosity(m1, m3, m2)

            Measurement.objects.create(test_run=test_run, parameter_name='Dry Mass (m1)', raw_input_text=str(m1), numeric_value=m1, unit='g')
            Measurement.objects.create(test_run=test_run, parameter_name='Saturated Mass (m3)', raw_input_text=str(m3), numeric_value=m3, unit='g')
            Measurement.objects.create(test_run=test_run, parameter_name='Hydrostatic Mass (m2)', raw_input_text=str(m2), numeric_value=m2, unit='g')

            created_results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code='BD',
                raw_input_text=str(bd_val), numeric_value=bd_val,
                qualifier=ComparisonQualifier.NONE, unit=bd_unit,
                is_manual_entry=False, technician=technician,
            ))
            created_results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code='AP',
                raw_input_text=str(ap_val), numeric_value=ap_val,
                qualifier=ComparisonQualifier.NONE, unit='%',
                is_manual_entry=False, technician=technician,
            ))
            raw_log = {'m1_g': str(m1), 'm2_g': str(m2), 'm3_g': str(m3), 'BD': str(bd_val), 'AP': str(ap_val)}

        elif formula_key == 'CCS':
            peak_load_n = Decimal(str(inputs['peak_load_n']))
            area_mm2 = Decimal(str(inputs['area_mm2']))
            ccs_val = cls.calculate_cold_crushing_strength(peak_load_n, area_mm2)

            Measurement.objects.create(test_run=test_run, parameter_name='Peak Load (Fmax)', raw_input_text=str(peak_load_n), numeric_value=peak_load_n, unit='N')
            Measurement.objects.create(test_run=test_run, parameter_name='Cross-Sectional Area (A0)', raw_input_text=str(area_mm2), numeric_value=area_mm2, unit='mm2')

            created_results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code='CCS',
                raw_input_text=str(ccs_val), numeric_value=ccs_val,
                qualifier=ComparisonQualifier.NONE, unit='MPa',
                is_manual_entry=False, technician=technician,
            ))
            raw_log = {'peak_load_n': str(peak_load_n), 'area_mm2': str(area_mm2), 'CCS_MPa': str(ccs_val)}

        elif formula_key == 'PLC':
            l0 = Decimal(str(inputs['initial_length_mm']))
            l1 = Decimal(str(inputs['final_length_mm']))
            plc_val = cls.calculate_permanent_linear_change(l0, l1)

            Measurement.objects.create(test_run=test_run, parameter_name='Initial Length (L0)', raw_input_text=str(l0), numeric_value=l0, unit='mm')
            Measurement.objects.create(test_run=test_run, parameter_name='Fired Length (L1)', raw_input_text=str(l1), numeric_value=l1, unit='mm')

            created_results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code='PLC',
                raw_input_text=str(plc_val), numeric_value=plc_val,
                qualifier=ComparisonQualifier.NONE, unit='%',
                is_manual_entry=False, technician=technician,
            ))
            raw_log = {'L0_mm': str(l0), 'L1_mm': str(l1), 'PLC_pct': str(plc_val)}

        elif formula_key == 'MOR':
            peak_load_n = Decimal(str(inputs['peak_load_n']))
            span_mm = Decimal(str(inputs['span_mm']))
            width_mm = Decimal(str(inputs['width_mm']))
            height_mm = Decimal(str(inputs['height_mm']))
            mor_val = cls.calculate_modulus_of_rupture(peak_load_n, span_mm, width_mm, height_mm)

            Measurement.objects.create(test_run=test_run, parameter_name='Peak Load (Fmax)', raw_input_text=str(peak_load_n), numeric_value=peak_load_n, unit='N')
            Measurement.objects.create(test_run=test_run, parameter_name='Support Span (L)', raw_input_text=str(span_mm), numeric_value=span_mm, unit='mm')

            created_results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code='MOR',
                raw_input_text=str(mor_val), numeric_value=mor_val,
                qualifier=ComparisonQualifier.NONE, unit='MPa',
                is_manual_entry=False, technician=technician,
            ))
            raw_log = {'peak_load_n': str(peak_load_n), 'MOR_MPa': str(mor_val)}

        else:
            raise ValueError(f"Unsupported calculation formula '{formula}'. Allowed: AP_BD, CCS, PLC, MOR.")

        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"Auto-calculated {formula_key} for specimen {test_run.assignment.specimen.specimen_code}.",
            changes_json=raw_log,
        )

        # Phase 2 Event-driven notification for completed test run
        try:
            from communications.services import NotificationService
            from communications.models import NotificationEventType
            from accounts.models import RoleType

            sample = test_run.assignment.specimen.parent_sample
            facility_id = sample.current_facility_id
            NotificationService.notify_role(
                role_type=RoleType.QA_REVIEWER,
                title=f"Test Run Completed: {test_run.assignment.specimen.specimen_code} ({formula_key})",
                message=f"Auto-calculated {formula_key} values recorded by {technician.email}. Awaiting QA review.",
                event_type=NotificationEventType.TEST_COMPLETED,
                facility_id=facility_id,
                sample=sample,
                work_order=test_run.assignment.work_order,
                instrument=test_run.instrument,
            )
        except Exception:
            pass

        return created_results



class HardwareAdapterService:
    """
    Phase 2 & 3 Direct Instrument Integration Layer:
    Ingests readings automatically from laboratory instruments (XRF file export,
    digital analytical balance serial feed, and CCS PLC load cell output).
    Eliminates manual transcription errors.
    """

    @classmethod
    @transaction.atomic
    def import_xrf_export(
        cls,
        test_run: TestRun,
        oxides: dict,
        technician,
    ) -> List[Result]:
        """
        Parses chemical composition from WD-XRF Spectrometer file export.
        Auto-generates oxide measurement rows and synthesized results.
        """
        method = test_run.assignment.test_method
        created_results = []
        raw_log = {}

        total_sum = Decimal('0')
        for oxide, val in oxides.items():
            oxide_code = oxide.strip()
            num_val = Decimal(str(val))
            total_sum += num_val

            Measurement.objects.create(
                test_run=test_run,
                parameter_name=f"Oxide {oxide_code}",
                raw_input_text=str(num_val),
                numeric_value=num_val,
                unit='%',
            )
            created_results.append(Result.objects.create(
                test_run=test_run,
                test_method=method,
                parameter_code=oxide_code,
                raw_input_text=str(num_val),
                numeric_value=num_val,
                qualifier=ComparisonQualifier.NONE,
                unit='%',
                is_manual_entry=False,
                technician=technician,
            ))
            raw_log[oxide_code] = str(num_val)

        raw_log['total_oxides_pct'] = str(total_sum)

        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"Automated XRF file ingestion: recorded {len(created_results)} oxides (total {total_sum}%).",
            changes_json=raw_log,
        )

        try:
            from communications.services import NotificationService
            from communications.models import NotificationEventType
            from accounts.models import RoleType

            sample = test_run.assignment.specimen.parent_sample
            NotificationService.notify_role(
                role_type=RoleType.QA_REVIEWER,
                title=f"XRF Ingestion Completed: {test_run.assignment.specimen.specimen_code}",
                message=f"Spectrometer data ingested automatically by {technician.email}. Total oxides: {total_sum}%.",
                event_type=NotificationEventType.TEST_COMPLETED,
                facility_id=sample.current_facility_id,
                sample=sample,
                work_order=test_run.assignment.work_order,
                instrument=test_run.instrument,
            )
        except Exception:
            pass

        return created_results

    @classmethod
    @transaction.atomic
    def ingest_balance_reading(
        cls,
        test_run: TestRun,
        dry_mass_g: Decimal,
        soaked_mass_g: Decimal,
        hydrostatic_mass_g: Decimal,
        technician,
        water_density: Decimal = Decimal('1.000'),
        bd_unit: str = 'kg/m3',
    ) -> List[Result]:
        """
        Direct digital weighing balance feed for Bulk Density & Apparent Porosity (ISO 5017).
        """
        inputs = {
            'dry_mass_g': dry_mass_g,
            'soaked_mass_g': soaked_mass_g,
            'hydrostatic_mass_g': hydrostatic_mass_g,
            'water_density_g_cm3': water_density,
            'bd_unit': bd_unit,
        }
        return CalculationRegistry.execute_and_record_calculation(
            test_run=test_run,
            formula='AP_BD',
            inputs=inputs,
            technician=technician,
        )

    @classmethod
    @transaction.atomic
    def ingest_ccs_machine_data(
        cls,
        test_run: TestRun,
        peak_load_kn: Decimal,
        area_mm2: Decimal,
        technician,
    ) -> List[Result]:
        """
        Direct CCS PLC load-cell data pull (ISO 10059-1).
        Converts kN to N and computes peak crushing strength in MPa.
        """
        peak_load_n = (peak_load_kn * Decimal('1000')).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        inputs = {
            'peak_load_n': peak_load_n,
            'area_mm2': area_mm2,
        }
        return CalculationRegistry.execute_and_record_calculation(
            test_run=test_run,
            formula='CCS',
            inputs=inputs,
            technician=technician,
        )

    @classmethod
    @transaction.atomic
    def ingest_thermal_conductivity(
        cls,
        test_run: TestRun,
        readings: List[dict],
        technician,
    ) -> List[Result]:
        """
        Phase 3 Thermal Conductivity (Hot-Wire / Sino Steel 04T) Adapter:
        Ingests temperature vs thermal conductivity (W/mK) curve readings.
        """
        method = test_run.assignment.test_method
        created_results = []
        for point in readings:
            temp_c = int(Decimal(str(point['temp_c'])))
            k_val = Decimal(str(point['k_w_mk'])).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
            param_code = f"TC_{temp_c}C"
            Measurement.objects.create(
                test_run=test_run,
                parameter_name=f"Thermal Conductivity @ {temp_c}°C",
                raw_input_text=str(k_val),
                numeric_value=k_val,
                unit='W/mK',
                instrument_raw_payload={'temp_c': temp_c, 'k_w_mk': str(k_val), 'source': 'TC_ADAPTER'},
            )
            res = Result.objects.create(
                test_run=test_run,
                test_method=method,
                parameter_code=param_code,
                raw_input_text=str(k_val),
                numeric_value=k_val,
                unit='W/mK',
                technician=technician,
            )
            created_results.append(res)

        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.UPDATE,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            after_json={'adapter': 'THERMAL_CONDUCTIVITY', 'points_count': len(created_results)},
        )
        return created_results

    @classmethod
    @transaction.atomic
    def ingest_rul_creep(
        cls,
        test_run: TestRun,
        technician,
        t05_c: Optional[Decimal] = None,
        t2_c: Optional[Decimal] = None,
        t5_c: Optional[Decimal] = None,
        creep_pct: Optional[Decimal] = None,
    ) -> List[Result]:
        """
        Phase 3 RUL & Creep (NETZSCH RUL/CIC 421) Adapter:
        Ingests T0.5, T2, T5 softening temperatures (°C) and 50h Creep (%).
        """
        method = test_run.assignment.test_method
        created_results = []
        mapping = [
            ('RUL_T0.5', 'RUL T(0.5%)', t05_c, '°C'),
            ('RUL_T2', 'RUL T(2%)', t2_c, '°C'),
            ('RUL_T5', 'RUL T(5%)', t5_c, '°C'),
            ('CREEP', 'Creep in Compression', creep_pct, '%'),
        ]
        for code, label, val, unit in mapping:
            if val is None:
                continue
            num_val = Decimal(str(val))
            Measurement.objects.create(
                test_run=test_run,
                parameter_name=label,
                raw_input_text=str(num_val),
                numeric_value=num_val,
                unit=unit,
                instrument_raw_payload={'parameter': code, 'value': str(num_val), 'source': 'RUL_CREEP_ADAPTER'},
            )
            res = Result.objects.create(
                test_run=test_run,
                test_method=method,
                parameter_code=code,
                raw_input_text=str(num_val),
                numeric_value=num_val,
                unit=unit,
                technician=technician,
            )
            created_results.append(res)

        if not created_results:
            raise ValueError("Provide at least one RUL or Creep reading.")

        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.UPDATE,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            after_json={'adapter': 'RUL_CREEP', 'results_count': len(created_results)},
        )
        return created_results

    @classmethod
    @transaction.atomic
    def ingest_dilatometer(
        cls,
        test_run: TestRun,
        max_temp_c: Decimal,
        linear_expansion_pct: Decimal,
        technician,
    ) -> List[Result]:
        """
        Phase 3 Dilatometer (EN 993-19) Adapter:
        Ingests reversible thermal expansion (%) at target temperature.
        """
        method = test_run.assignment.test_method
        exp_val = Decimal(str(linear_expansion_pct)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        Measurement.objects.create(
            test_run=test_run,
            parameter_name=f"Reversible Thermal Expansion @ {max_temp_c}°C",
            raw_input_text=str(exp_val),
            numeric_value=exp_val,
            unit='%',
            instrument_raw_payload={
                'max_temp_c': str(max_temp_c),
                'linear_expansion_pct': str(exp_val),
                'source': 'DILATOMETER_ADAPTER',
            },
        )
        res = Result.objects.create(
            test_run=test_run,
            test_method=method,
            parameter_code='THERMAL_EXPANSION',
            raw_input_text=str(exp_val),
            numeric_value=exp_val,
            unit='%',
            technician=technician,
        )
        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.UPDATE,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            after_json={'adapter': 'DILATOMETER', 'max_temp_c': str(max_temp_c), 'expansion_pct': str(exp_val)},
        )
        return [res]
