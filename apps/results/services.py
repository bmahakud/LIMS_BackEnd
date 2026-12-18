import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple
from django.db import transaction
from audit.models import AuditEvent, AuditAction
from .models import ComparisonQualifier, Measurement, Result, TestRun


def _notify_qa_of_results(test_run, technician, what: str) -> None:
    """Tells QA that results are waiting for review. Never blocks saving the results."""
    try:
        from communications.services import NotificationService
        from communications.models import NotificationEventType
        from accounts.models import RoleType

        sample = test_run.assignment.specimen.parent_sample
        NotificationService.notify_role(
            role_type=RoleType.QA_REVIEWER,
            title=f"Test Run Completed: {test_run.assignment.specimen.specimen_code} ({what})",
            message=f"Auto-calculated {what} values recorded by {technician.email}. Awaiting QA review.",
            event_type=NotificationEventType.TEST_COMPLETED,
            facility_id=sample.current_facility_id,
            sample=sample,
            work_order=test_run.assignment.work_order,
            instrument=test_run.instrument,
        )
    except Exception:
        pass


MAX_CURVE_POINTS = 600


def clean_curve(curve) -> Optional[dict]:
    """
    Checks a machine curve {x_label, y_label, points: [[x, y], ...]} and thins it to at most
    MAX_CURVE_POINTS points, always keeping the first, the last and the peak point.
    """
    if curve in (None, '', {}):
        return None
    if not isinstance(curve, dict) or not isinstance(curve.get('points'), list):
        raise ValueError("'curve' must be {'x_label': ..., 'y_label': ..., 'points': [[x, y], ...]}.")
    points = []
    for p in curve['points'][:200000]:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            raise ValueError("Every curve point must be a pair [x, y].")
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError):
            raise ValueError("Curve points must be numbers.")
        if x != x or y != y or abs(x) > 1e9 or abs(y) > 1e9:
            raise ValueError("Curve points must be real numbers.")
        points.append([round(x, 6), round(y, 6)])
    if len(points) < 2:
        raise ValueError("A curve needs at least 2 points.")
    if len(points) > MAX_CURVE_POINTS:
        peak = max(range(len(points)), key=lambda i: points[i][1])
        step = len(points) / (MAX_CURVE_POINTS - 2)
        keep = {0, len(points) - 1, peak} | {int(i * step) for i in range(MAX_CURVE_POINTS - 2)}
        points = [points[i] for i in sorted(keep)]
    label = lambda v, d: (str(v).strip()[:40] or d) if v not in (None, '') else d
    return {'x_label': label(curve.get('x_label'), 'x'), 'y_label': label(curve.get('y_label'), 'y'), 'points': points}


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

    @staticmethod
    def _positive(inputs: dict, key: str, label: str, allow_zero: bool = False) -> Decimal:
        raw = inputs.get(key)
        if raw in (None, ''):
            raise ValueError(f"{label} is required.")
        try:
            value = Decimal(str(raw).strip().replace(',', '.'))
        except Exception:
            raise ValueError(f"{label} must be a number.")
        if value < 0 or (value == 0 and not allow_zero):
            raise ValueError(f"{label} must be {'zero or more' if allow_zero else 'greater than zero'}.")
        return value

    @classmethod
    def _record_sieve(cls, test_run, method, inputs, technician):
        """Grain size (ISO 1927-3 style): % retained on each sieve, from the weights on each sieve."""
        total = cls._positive(inputs, 'total_feed_g', 'Feed weight')
        sieves = inputs.get('sieves')
        if not isinstance(sieves, list) or not sieves:
            raise ValueError("Enter the weight retained on at least one sieve.")
        weights = {}
        for row in sieves:
            mesh = str((row or {}).get('mesh', '')).strip()
            if not mesh:
                raise ValueError("Every sieve needs its size (e.g. 2 mm).")
            if mesh in weights:
                raise ValueError(f"Sieve '{mesh}' is entered twice.")
            weights[mesh] = cls._positive(row, 'retained_g', f"Weight on sieve {mesh}", allow_zero=True)
        pan = inputs.get('pan_g')
        if pan not in (None, ''):
            weights['Pan'] = cls._positive(inputs, 'pan_g', 'Weight in the pan', allow_zero=True)
        if sum(weights.values()) > total * Decimal('1.02'):
            raise ValueError("The sieve weights add up to more than the feed weight. Check the entries.")

        dist = cls.calculate_sieve_distribution(total, weights)
        Measurement.objects.create(test_run=test_run, parameter_name='Feed Weight', raw_input_text=str(total),
                                   numeric_value=total, unit='g')
        results = []
        for frac in dist['fractions']:
            grams = Decimal(frac['retained_g'])
            Measurement.objects.create(test_run=test_run, parameter_name=f"Retained on {frac['mesh']}",
                                       raw_input_text=str(grams), numeric_value=grams, unit='g')
            code = 'GS_' + re.sub(r'[^A-Z0-9.]+', '', frac['mesh'].upper())[:30]
            pct = Decimal(frac['retained_pct'])
            results.append(Result.objects.create(
                test_run=test_run, test_method=method, parameter_code=code,
                raw_input_text=str(pct), numeric_value=pct, qualifier=ComparisonQualifier.NONE, unit='%',
                is_manual_entry=False, technician=technician,
            ))
        return results, dist

    @classmethod
    def calculate_wet_chemistry(cls, inputs: dict) -> Tuple[Decimal, dict]:
        """
        Manual (wet) chemical analysis, % of the analyte in the sample.
          Gravimetric: % = (residue - blank) x gravimetric factor / sample mass x 100
          Titration:   % = (titre - blank titre) x titre factor (mg analyte per mL) / (sample mass x 1000 x aliquot) x 100
        The factors are entered per analysis, so DC's own method constants apply unchanged.
        """
        method = str(inputs.get('method', '')).strip().upper()
        sample_g = cls._positive(inputs, 'sample_mass_g', 'Sample mass')
        if method == 'GRAVIMETRIC':
            residue = cls._positive(inputs, 'residue_mass_g', 'Residue mass', allow_zero=True)
            blank = cls._positive(inputs, 'blank_mass_g', 'Blank residue', allow_zero=True) if inputs.get('blank_mass_g') not in (None, '') else Decimal('0')
            factor = cls._positive(inputs, 'gravimetric_factor', 'Gravimetric factor') if inputs.get('gravimetric_factor') not in (None, '') else Decimal('1')
            pct = (residue - blank) * factor / sample_g * Decimal('100')
            log = {'method': method, 'sample_mass_g': str(sample_g), 'residue_mass_g': str(residue),
                   'blank_mass_g': str(blank), 'gravimetric_factor': str(factor)}
        elif method == 'TITRATION':
            titre = cls._positive(inputs, 'titre_ml', 'Titre volume', allow_zero=True)
            blank = cls._positive(inputs, 'blank_ml', 'Blank titre', allow_zero=True) if inputs.get('blank_ml') not in (None, '') else Decimal('0')
            factor = cls._positive(inputs, 'titre_factor_mg_per_ml', 'Titre factor (mg per mL)')
            aliquot = cls._positive(inputs, 'aliquot_fraction', 'Aliquot fraction') if inputs.get('aliquot_fraction') not in (None, '') else Decimal('1')
            if aliquot > 1:
                raise ValueError("Aliquot fraction is the part of the solution titrated, between 0 and 1.")
            pct = (titre - blank) * factor / (sample_g * Decimal('1000') * aliquot) * Decimal('100')
            log = {'method': method, 'sample_mass_g': str(sample_g), 'titre_ml': str(titre), 'blank_ml': str(blank),
                   'titre_factor_mg_per_ml': str(factor), 'aliquot_fraction': str(aliquot)}
        else:
            raise ValueError("Choose the method: GRAVIMETRIC or TITRATION.")
        pct = pct.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if pct < 0 or pct > 100:
            raise ValueError(f"The result would be {pct}%, which is impossible. Check the entries.")
        return pct, log

    @classmethod
    def _record_wet_chemistry(cls, test_run, method, inputs, technician):
        analyte = str(inputs.get('analyte', '')).strip()
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9+_]{0,19}', analyte):
            raise ValueError("Enter the analyte, e.g. SiO2, Al2O3, CaO or LOI.")
        pct, log = cls.calculate_wet_chemistry(inputs)
        for key, value in log.items():
            if key == 'method':
                continue
            unit = 'mL' if key.endswith('_ml') else 'g' if key.endswith('_g') else 'mg/mL' if key.endswith('per_ml') else ''
            Measurement.objects.create(test_run=test_run, parameter_name=f"{analyte} {key.replace('_', ' ')}",
                                       raw_input_text=value, numeric_value=Decimal(value), unit=unit,
                                       instrument_raw_payload={'source': 'WET_CHEMISTRY', 'method': log['method']})
        result = Result.objects.create(
            test_run=test_run, test_method=method, parameter_code=analyte,
            raw_input_text=str(pct), numeric_value=pct, qualifier=ComparisonQualifier.NONE, unit='%',
            is_manual_entry=False, technician=technician,
        )
        return [result], dict(log, analyte=analyte, result_pct=str(pct))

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

        elif formula_key == 'SIEVE':
            created_results, raw_log = cls._record_sieve(test_run, method, inputs, technician)

        elif formula_key == 'WET_CHEM':
            created_results, raw_log = cls._record_wet_chemistry(test_run, method, inputs, technician)

        else:
            raise ValueError(
                f"Unsupported calculation formula '{formula}'. Allowed: AP_BD, CCS, PLC, MOR, SIEVE, WET_CHEM."
            )

        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"Auto-calculated {formula_key} for specimen {test_run.assignment.specimen.specimen_code}.",
            changes_json=raw_log,
        )

        _notify_qa_of_results(test_run, technician, formula_key)
        return created_results



CURVE_PARAMETER = 'Stress-Strain Curve'
PLC_L0 = 'Initial Length (L0)'
PLC_L1 = 'Fired Length (L1)'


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
        curve=None,
    ) -> List[Result]:
        """
        Direct CCS PLC load-cell data pull (ISO 10059-1).
        Converts kN to N and computes peak crushing strength in MPa.
        `curve` (optional): the stress-strain (or load-displacement) curve the machine recorded.
        """
        cleaned = clean_curve(curve)  # checked before anything is saved
        peak_load_n = (peak_load_kn * Decimal('1000')).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        inputs = {
            'peak_load_n': peak_load_n,
            'area_mm2': area_mm2,
        }
        results = CalculationRegistry.execute_and_record_calculation(
            test_run=test_run,
            formula='CCS',
            inputs=inputs,
            technician=technician,
        )
        if cleaned:
            Measurement.objects.create(
                test_run=test_run, parameter_name=CURVE_PARAMETER,
                raw_input_text=f"{len(cleaned['points'])} points", numeric_value=len(cleaned['points']), unit='points',
                instrument_raw_payload={'source': 'CCS_MACHINE', 'curve': cleaned},
            )
        return results

    @classmethod
    @transaction.atomic
    def ingest_caliper_length(cls, test_run: TestRun, length_mm: Decimal, technician, stage: str = '') -> List[Result]:
        """
        Digital caliper (e.g. Mitutoyo) for Permanent Linear Change (ISO 2478).
        The first length sent to a run is the initial length L0 (before firing); the next one is the
        fired length L1, and PLC % is then calculated. `stage` ('initial'/'final') can force either.
        """
        if length_mm is None or length_mm <= 0:
            raise ValueError("The caliper length must be greater than zero.")
        stage = (stage or '').strip().lower()
        if stage not in ('', 'initial', 'final'):
            raise ValueError("'stage' must be 'initial' or 'final'.")
        l0_row = test_run.measurements.filter(parameter_name=PLC_L0).order_by('-measured_at').first()
        if stage == 'initial' or (stage == '' and l0_row is None):
            Measurement.objects.create(
                test_run=test_run, parameter_name=PLC_L0, raw_input_text=str(length_mm), numeric_value=length_mm,
                unit='mm', instrument_raw_payload={'source': 'CALIPER'},
            )
            AuditEvent.objects.create(
                actor=technician, action=AuditAction.RECORD_RESULT, entity_type='TestRun', entity_id=str(test_run.id),
                summary=f"Caliper: initial length L0 = {length_mm} mm for {test_run.assignment.specimen.specimen_code}.",
                changes_json={'source': 'CALIPER', 'L0_mm': str(length_mm)},
            )
            return []
        if l0_row is None:
            raise ValueError("Measure the initial length (L0) before firing first.")
        l0 = l0_row.numeric_value
        plc_val = CalculationRegistry.calculate_permanent_linear_change(l0, length_mm)
        Measurement.objects.create(
            test_run=test_run, parameter_name=PLC_L1, raw_input_text=str(length_mm), numeric_value=length_mm,
            unit='mm', instrument_raw_payload={'source': 'CALIPER'},
        )
        result = Result.objects.create(
            test_run=test_run, test_method=test_run.assignment.test_method, parameter_code='PLC',
            raw_input_text=str(plc_val), numeric_value=plc_val, qualifier=ComparisonQualifier.NONE, unit='%',
            is_manual_entry=False, technician=technician,
        )
        AuditEvent.objects.create(
            actor=technician, action=AuditAction.RECORD_RESULT, entity_type='TestRun', entity_id=str(test_run.id),
            summary=f"Caliper: fired length L1 = {length_mm} mm, PLC = {plc_val}% for {test_run.assignment.specimen.specimen_code}.",
            changes_json={'source': 'CALIPER', 'L0_mm': str(l0), 'L1_mm': str(length_mm), 'PLC_pct': str(plc_val)},
        )
        _notify_qa_of_results(test_run, technician, 'PLC')
        return [result]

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
                is_manual_entry=False,
                technician=technician,
            )
            created_results.append(res)

        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"Thermal conductivity data recorded for {test_run.assignment.specimen.specimen_code}: {len(created_results)} point(s).",
            changes_json={'adapter': 'THERMAL_CONDUCTIVITY', 'points_count': len(created_results)},
        )
        _notify_qa_of_results(test_run, technician, 'Thermal Conductivity')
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
                is_manual_entry=False,
                technician=technician,
            )
            created_results.append(res)

        if not created_results:
            raise ValueError("Provide at least one RUL or Creep reading.")

        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"RUL / creep data recorded for {test_run.assignment.specimen.specimen_code}: {len(created_results)} value(s).",
            changes_json={'adapter': 'RUL_CREEP', 'results_count': len(created_results)},
        )
        _notify_qa_of_results(test_run, technician, 'RUL / Creep')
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
            is_manual_entry=False,
            technician=technician,
        )
        test_run.status = 'COMPLETED'
        test_run.save(update_fields=['status'])
        AuditEvent.objects.create(
            actor=technician,
            action=AuditAction.RECORD_RESULT,
            entity_type='TestRun',
            entity_id=str(test_run.id),
            summary=f"Dilatometer data recorded for {test_run.assignment.specimen.specimen_code}: {exp_val}% at {max_temp_c}°C.",
            changes_json={'adapter': 'DILATOMETER', 'max_temp_c': str(max_temp_c), 'expansion_pct': str(exp_val)},
        )
        _notify_qa_of_results(test_run, technician, 'Dilatometer')
        return [res]
