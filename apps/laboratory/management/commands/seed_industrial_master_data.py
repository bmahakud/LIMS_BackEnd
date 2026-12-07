from datetime import date, timedelta
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Role, RoleType
from organizations.models import Organization, OrganizationType, Facility, LaboratoryArea
from laboratory.models import Laboratory, LabType, Instrument, InstrumentInterfaceType
from projects.models import Client, Vendor, Project, Material, MaterialType, MaterialLot
from test_catalogue.models import (
    TestCategory, TestDefinition, TestMethod,
    SpecificationSet, SpecificationLimit, TestPlanTemplate,
)


class Command(BaseCommand):
    help = "Seeds comprehensive, authoritative Danieli Corus industrial master data, all 15 instruments, multi-lab structure, real refractory materials, specifications, and test plan templates."

    @transaction.atomic
    def handle(self, *args, **options):
        self.stdout.write("Seeding Danieli Corus Industrial Master Data (Phase 1 & Phase 2)...")

        # 1. Security Roles
        role_configs = [
            (RoleType.SUPER_ADMIN, dict(can_manage_facility=True)),
            (RoleType.FACILITY_MANAGER, dict(can_manage_facility=True)),
            (RoleType.SAMPLE_CLERK, dict(can_manage_samples=True)),
            (RoleType.INSPECTOR, dict(can_manage_samples=True)),
            (RoleType.LAB_MANAGER, dict(can_manage_samples=True, can_manage_facility=True, can_manage_storage=True)),
            (RoleType.LAB_TECHNICIAN, dict(can_input_results=True)),
            (RoleType.QA_REVIEWER, dict(can_verify_results=True)),
            (RoleType.AUTHORIZED_APPROVER, dict(can_verify_results=True, can_sign_certificates=True)),
            (RoleType.REPORT_COORDINATOR, dict()),
            (RoleType.STORAGE_CUSTODIAN, dict(can_manage_storage=True)),
        ]
        for rtype, flags in role_configs:
            Role.objects.update_or_create(
                role_type=rtype,
                defaults={'name': rtype.label, **flags},
            )

        # 2. Danieli Corus Organization & Accredited Testing Facility
        dc_org, _ = Organization.objects.get_or_create(
            name='Danieli Corus India (DCRS)',
            defaults={
                'org_type': OrganizationType.DANIELI_CORUS,
                'country': 'IN',
                'address': 'Industrial Refractory Testing Laboratory, Odisha, India',
                'accreditation_number': 'ISO/IEC 17025:2017',
            },
        )
        facility, _ = Facility.objects.get_or_create(
            code='DC-KHD-01',
            defaults={
                'organization': dc_org,
                'name': 'DCRS Refractory Testing Laboratory',
                'city': 'Odisha',
                'is_primary': True,
            },
        )
        # Ensure updated name in case already created
        facility.name = 'DCRS Refractory Testing Laboratory'
        facility.city = 'Odisha'
        facility.save()

        # 3. Testing Areas
        area_prep, _ = LaboratoryArea.objects.get_or_create(facility=facility, code='AREA-PREP', defaults={'name': 'Sample Preparation & Cutting Yard'})
        area_phys, _ = LaboratoryArea.objects.get_or_create(facility=facility, code='AREA-PHYS', defaults={'name': 'Physical Analysis Room (AP/BD/Sieve)'})
        area_chem, _ = LaboratoryArea.objects.get_or_create(facility=facility, code='AREA-CHEM', defaults={'name': 'Chemical & XRF Analysis Room'})
        area_therm, _ = LaboratoryArea.objects.get_or_create(facility=facility, code='AREA-THERM', defaults={'name': 'High-Temperature Furnace & Creep Hall'})
        area_store, _ = LaboratoryArea.objects.get_or_create(facility=facility, code='AREA-STORE', defaults={'name': 'Counter-Sample Retention Storage'})

        # 4. Multi-Lab Structure (Physical, Chemical, Mechanical, Thermal)
        lab_phys, _ = Laboratory.objects.get_or_create(
            facility=facility, code='KHD-PHYS',
            defaults={'name': 'Physical Testing Lab', 'lab_type': LabType.PHYSICAL},
        )
        lab_chem, _ = Laboratory.objects.get_or_create(
            facility=facility, code='KHD-CHEM',
            defaults={'name': 'Chemical & XRF Lab', 'lab_type': LabType.CHEMICAL},
        )
        lab_mech, _ = Laboratory.objects.get_or_create(
            facility=facility, code='KHD-MECH',
            defaults={'name': 'Mechanical Strength Lab', 'lab_type': LabType.MECHANICAL},
        )
        lab_therm, _ = Laboratory.objects.get_or_create(
            facility=facility, code='KHD-THERM',
            defaults={'name': 'High-Temp Thermal Lab', 'lab_type': LabType.THERMAL},
        )

        for l, n in [(lab_phys, 'Physical Testing Lab'), (lab_chem, 'Chemical & XRF Lab'), (lab_mech, 'Mechanical Strength Lab'), (lab_therm, 'High-Temp Thermal Lab')]:
            if l.name != n:
                l.name = n
                l.save()

        # 5. Real 15 Laboratory Instruments
        valid_cal = date.today() + timedelta(days=365)
        instruments_spec = [
            (1, 'KHD-EQ-01', 'Diamond Core & Specimen Cutting Machine', lab_phys, area_prep, InstrumentInterfaceType.MANUAL, 'Discoplan-TS / Struers', 'DISCO-600', True),
            (2, 'KHD-EQ-02', 'High-Frequency Vibrating Compaction Table', lab_phys, area_prep, InstrumentInterfaceType.MANUAL, 'ToniTechnik', 'TONIVIB-50', True),
            (3, 'KHD-EQ-03', 'Laboratory Precision Drying Oven (110°C / 300°C)', lab_therm, area_prep, InstrumentInterfaceType.MANUAL, 'Memmert GmbH', 'UF-260-PLUS', True),
            (4, 'KHD-EQ-04', 'Planetary Castable & Monolithic Mixer', lab_phys, area_prep, InstrumentInterfaceType.MANUAL, 'Hobart Corp', 'HL-200-LAB', True),
            (5, 'KHD-EQ-05', 'Electromagnetic Sieve Shaker & Grain Balance', lab_phys, area_phys, InstrumentInterfaceType.SERIAL_USB, 'Retsch GmbH', 'AS-200-CONTROL', True),
            (6, 'KHD-EQ-06', 'High-Temp Reheating Furnace & Mitutoyo Caliper', lab_therm, area_therm, InstrumentInterfaceType.SERIAL_USB, 'Carbolite Gero', 'RHF-1700-PLC', True),
            (7, 'KHD-EQ-07', 'Analytical Balance with Hydrostatic Density Kit', lab_phys, area_phys, InstrumentInterfaceType.SERIAL_USB, 'Mettler Toledo', 'XPR204-AP-BD', True),
            (8, 'KHD-EQ-08', 'Wavelength-Dispersive XRF Spectrometer', lab_chem, area_chem, InstrumentInterfaceType.FILE_WATCH, 'Malvern Panalytical', 'ZETIUM-REFRACTORY', True),
            (9, 'KHD-EQ-09', 'Analytical Wet Chemistry & Titration Bench', lab_chem, area_chem, InstrumentInterfaceType.MANUAL, 'Metrohm India', 'TITRANDO-905', True),
            (10, 'KHD-EQ-10', 'Differential Creep & RUL Testing Rig (1700°C)', lab_therm, area_therm, InstrumentInterfaceType.PC_SOFTWARE, 'Orton Ceramic', 'RUL-401-HIGH-TEMP', True),
            (11, 'KHD-EQ-11', 'Hot Wire Thermal Conductivity Meter', lab_therm, area_therm, InstrumentInterfaceType.PC_SOFTWARE, 'Netzsch Instruments', 'TCT-426-HOTWIRE', True),
            (12, 'KHD-EQ-12', 'Automated Fusion Fluxer / Bead Melting Furnace', lab_chem, area_chem, InstrumentInterfaceType.MANUAL, 'Katanax', 'X-300-FLUXER', True),
            (13, 'KHD-EQ-13', 'Computer-Controlled CCS / MOR Compression Press (600 kN)', lab_mech, area_phys, InstrumentInterfaceType.PLC_MODBUS, 'INSTRON Industrial', 'INSTRON-600KP-PLC', True),
            (14, 'KHD-EQ-14', 'High-Temperature Dilatometer (Expansion Rig)', lab_therm, area_therm, InstrumentInterfaceType.PC_SOFTWARE, 'Netzsch Instruments', 'DIL-402-EXP', True),
            (15, 'KHD-EQ-15', 'Traceable Counter-Sample Archival System', lab_phys, area_store, InstrumentInterfaceType.MANUAL, 'Godrej Industrial Storage', 'ARCHIVE-BAY-01', True),
        ]
        for sl, tag, name, lab, area, iface, mfr, model, op in instruments_spec:
            Instrument.objects.update_or_create(
                asset_tag=tag,
                defaults={
                    'machine_sl_no': sl,
                    'name': name,
                    'laboratory': lab,
                    'area': area,
                    'manufacturer': mfr,
                    'model_number': model,
                    'serial_number': f'SN-DCRS-{sl:03d}',
                    'interface_type': iface,
                    'is_operational': op,
                    'next_calibration_due': valid_cal,
                },
            )

        # 6. R-01 Test Definitions & International Test Methods
        tests_spec = [
            (TestCategory.BD, 'Bulk Density', 'PHYSICAL', 'kg/m3', 'ISO 5017', 'ISO', 'Dense Shaped'),
            (TestCategory.AP, 'Apparent Porosity', 'PHYSICAL', '%', 'ISO 5017', 'ISO', 'Dense Shaped'),
            (TestCategory.TRUE_DENSITY, 'True Density', 'PHYSICAL', 'kg/m3', 'ISO 5018', 'ISO', 'Dense Shaped'),
            (TestCategory.TRUE_POROSITY, 'True Porosity', 'PHYSICAL', '%', 'ISO 5017', 'ISO', 'Dense Shaped'),
            (TestCategory.CCS, 'Cold Crushing Strength', 'MECHANICAL', 'MPa', 'ISO 10059-1', 'ISO', 'Dense Shaped'),
            (TestCategory.PLC, 'Permanent Linear Change', 'THERMAL', '%', 'ISO 2478', 'ISO', 'Dense Shaped'),
            (TestCategory.CREEP, 'Creep in Compression', 'THERMAL', '%', 'ISO 3187', 'ISO', 'Dense Shaped'),
            (TestCategory.RUL, 'Refractoriness Under Load', 'THERMAL', '°C', 'ISO 1893', 'ISO', 'Dense Shaped'),
            (TestCategory.TC, 'Thermal Conductivity', 'THERMAL', 'W/mK', 'ISO 8894-2', 'ISO', 'Dense Shaped'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Chemical Analysis (XRF)', 'CHEMICAL', '%', 'ISO 12677', 'ISO', 'All Refractories'),
            (TestCategory.GRAIN_SIZE, 'Grain Size Distribution', 'PHYSICAL', '%', 'ISO 1927-3', 'ISO', 'Castables'),
            (TestCategory.FLOW, 'Flow Test', 'PHYSICAL', '%', 'ISO 1927-4', 'ISO', 'Castables'),
            (TestCategory.ABRASION, 'Abrasion Resistance', 'MECHANICAL', 'cm3', 'ISO 1927-8', 'ISO', 'Castables'),
            (TestCategory.ALKALI_RESISTANCE, 'Alkali Resistance', 'CHEMICAL', 'Grade', 'ASTM C 452', 'ASTM', 'Dense Shaped'),
            (TestCategory.BONDING_STRENGTH, 'Bonding Strength', 'MECHANICAL', 'MPa', 'ISO 13765-4', 'ISO', 'Mortars'),
            (TestCategory.JOINT_STABILITY, 'Joint Stability', 'THERMAL', 'Pass/Fail', 'ISO 13765-3', 'ISO', 'Mortars'),
            (TestCategory.MOR, 'Modulus of Rupture', 'MECHANICAL', 'MPa', 'ISO 5013', 'ISO', 'Dense Shaped'),
            (TestCategory.REVERSIBLE_THERMAL_EXP, 'Reversible Thermal Expansion', 'THERMAL', '%', 'EN 993-19', 'EN', 'Dense Shaped'),
            (TestCategory.ASH_CONTENT, 'Ash Content', 'CHEMICAL', '%', 'DIN 51903', 'DIN', 'Carbonaceous'),
            (TestCategory.RESIDUAL_QUARTZ, 'Residual Quartz', 'CHEMICAL', '%', 'DCTS-XRD', 'ISO', 'Silica'),
        ]
        test_defs = {}
        test_methods = {}
        for code, name, disc, unit, std, std_org, cat in tests_spec:
            td, _ = TestDefinition.objects.update_or_create(
                code=code,
                defaults={'name': name, 'discipline': disc, 'default_unit': unit, 'specimen_requirement_desc': f'Per {std}'},
            )
            tm, _ = TestMethod.objects.update_or_create(
                test_definition=td,
                standard_code=std,
                applicable_product_category=cat,
                defaults={'title': f'{name} ({std})', 'organization': std_org, 'is_accredited': True},
            )
            test_defs[code] = td
            test_methods[code] = tm

        # 7. Real Steelmaker Clients
        clients_data = [
            ('JSW Toranagallu', 'Toranagallu, Bellary, Karnataka', 'Steelmaking BF Operations', 'jsw.refractory@jsw.in'),
            ('Tata Steel Limited (TSK)', 'Kalinganagar Industrial Complex, Odisha', 'Integrated Steelmaking', 'tsl.refractory@tatasteel.com'),
            ('ArcelorMittal Nippon Steel (AM/NS)', 'Hazira Works, Surat, Gujarat', 'Blast Furnace Operations', 'amns.quality@amns.in'),
            ('Steel Authority of India Limited (SAIL)', 'Rourkela Steel Plant, Odisha', 'Public Sector Steelmaking', 'rsp.refractory@sail.in'),
            ('Jindal Steel & Power Limited (JSPL)', 'Angul Plant, Odisha', 'Direct Reduced Iron & BF', 'jspl.angul@jindalsteel.com'),
        ]
        clients_dict = {}
        for cname, caddr, cind, cemail in clients_data:
            org, _ = Organization.objects.get_or_create(
                name=cname,
                defaults={'org_type': OrganizationType.STEELMAKER_CLIENT, 'country': 'IN', 'address': caddr},
            )
            client, _ = Client.objects.get_or_create(
                organization=org,
                defaults={'industry_segment': cind, 'contact_email': cemail, 'contact_person': 'Chief Metallurgist'},
            )
            clients_dict[cname] = client

        # 8. Real Refractory Manufacturers / Vendors
        vendors_data = [
            ('OCL', 'VEND-OCL', 'Rajgangpur, Sundargarh, Odisha', True),
            ('TRL Krosaki Refractories Limited', 'VEND-TRL-01', 'Belpahar, Jharsuguda, Odisha', True),
            ('RHI Magnesita India Limited', 'VEND-RHIMAG-01', 'Bhiwadi Works & Cuttack Office', True),
            ('Dalmia Bharat Refractories Limited', 'VEND-DALMIA-01', 'Rajgangpur, Odisha', True),
            ('Vesuvius India Limited', 'VEND-VESUVIUS-01', 'P-564 Lake Road, Kolkata', True),
            ('Calderys India Refractories Limited', 'VEND-CALDERYS-01', 'Katni Works, Madhya Pradesh', True),
        ]
        vendors_dict = {}
        for vname, vcode, vaddr, visc in vendors_data:
            org, _ = Organization.objects.get_or_create(
                name=vname,
                defaults={'org_type': OrganizationType.REFRACTORY_MANUFACTURER, 'country': 'IN', 'address': vaddr},
            )
            vendor, _ = Vendor.objects.get_or_create(
                organization=org,
                defaults={'vendor_code': vcode, 'iso_certified': visc},
            )
            vendors_dict[vcode] = vendor

        # 9. Real Projects
        projects_data = [
            ('P004934', 'JSW Toranagallu Hot Blast Stove Checkers', clients_dict['JSW Toranagallu'], 'Hot Blast Stove (BFS)', date(2023, 2, 1)),
            ('TSK-BF2-2026', 'Tata Steel Kalinganagar BF-2 Hot Blast Stove Relining', clients_dict['Tata Steel Limited (TSK)'], 'Blast Furnace 2 / Stove 21-23', date(2026, 1, 15)),
            ('JSW-BF4-2026', 'JSW Vijayanagar BF-4 Modernization Campaign', clients_dict['JSW Toranagallu'], 'Blast Furnace 4 Bosh & Stoves', date(2026, 3, 1)),
            ('AMNS-BF1-2026', 'AM/NS Hazira BF-1 Hearth & Tuyere Overhaul', clients_dict['ArcelorMittal Nippon Steel (AM/NS)'], 'Blast Furnace 1 Hearth', date(2026, 2, 10)),
            ('SAIL-RSP-BF5', 'SAIL Rourkela Steel Plant BF-5 Durgesh Campaign', clients_dict['Steel Authority of India Limited (SAIL)'], 'Blast Furnace 5 Durgesh', date(2026, 4, 1)),
        ]
        projects_dict = {}
        for pcode, pname, pclient, passet, pstart in projects_data:
            proj, _ = Project.objects.update_or_create(
                code=pcode,
                defaults={'name': pname, 'client': pclient, 'plant_asset': passet, 'start_date': pstart, 'is_active': True},
            )
            projects_dict[pcode] = proj

        # 10. Real Refractory Materials
        materials_data = [
            ('MAT-SILICA-SLC-BFS', 'Silica SLC (BFS)', 'K (checker)', MaterialType.SILICA_CHECKERS, Decimal('96.00'), Decimal('0.32'), 1650),
            ('MAT-HA-70', 'High Alumina HA-70', 'HA-70-CHECKER', MaterialType.SHAPED_DENSE, Decimal('23.50'), Decimal('71.50'), 1550),
            ('MAT-MAG-C-10', 'Magnesite-Carbon MC-10', 'MAG-C-10', MaterialType.SHAPED_DENSE, Decimal('1.80'), Decimal('0.50'), 1750),
            ('MAT-DFC-42', 'Dense Fireclay DFC-42', 'DFC-42', MaterialType.SHAPED_DENSE, Decimal('52.00'), Decimal('42.00'), 1400),
            ('MAT-CARB-MC01', 'Microporous Carbon Block MC-01', 'CARB-MICRO', MaterialType.CARBON_MICROPOROUS, Decimal('2.00'), Decimal('1.00'), 1700),
            ('MAT-LCC-60', 'Low Cement Castable LCC-60', 'MONO-LCC60', MaterialType.UNSHAPED_CASTABLE, Decimal('32.00'), Decimal('60.00'), 1600),
        ]
        materials_dict = {}
        for mcode, mname, mdccode, mcat, msio2, mal2o3, mtemp in materials_data:
            mat, _ = Material.objects.update_or_create(
                code=mcode,
                defaults={
                    'name': mname,
                    'dc_code': mdccode,
                    'category': mcat,
                    'nominal_sio2_pct': msio2,
                    'nominal_al2o3_pct': mal2o3,
                    'max_service_temp_c': mtemp,
                },
            )
            materials_dict[mcode] = mat

        # 11. Material Lots under Projects
        lots_data = [
            (projects_dict['P004934'], 'Lot 10', materials_dict['MAT-SILICA-SLC-BFS'], vendors_dict['VEND-OCL'], 1000, date(2023, 1, 20)),
            (projects_dict['TSK-BF2-2026'], 'Lot TSK-SLC-01', materials_dict['MAT-SILICA-SLC-BFS'], vendors_dict['VEND-TRL-01'], 2500, date(2026, 1, 10)),
            (projects_dict['TSK-BF2-2026'], 'Lot TSK-HA70-01', materials_dict['MAT-HA-70'], vendors_dict['VEND-TRL-01'], 1800, date(2026, 1, 12)),
            (projects_dict['JSW-BF4-2026'], 'Lot JSW-MGC-01', materials_dict['MAT-MAG-C-10'], vendors_dict['VEND-RHIMAG-01'], 1200, date(2026, 2, 1)),
            (projects_dict['SAIL-RSP-BF5'], 'Lot RSP-DFC-01', materials_dict['MAT-DFC-42'], vendors_dict['VEND-DALMIA-01'], 3000, date(2026, 3, 5)),
            (projects_dict['AMNS-BF1-2026'], 'Lot AMNS-LCC-01', materials_dict['MAT-LCC-60'], vendors_dict['VEND-CALDERYS-01'], 500, date(2026, 1, 25)),
        ]
        for p, lnum, m, v, qty, mfg in lots_data:
            MaterialLot.objects.update_or_create(
                project=p,
                lot_number=lnum,
                defaults={'material': m, 'vendor': v, 'quantity_units': qty, 'manufacturing_date': mfg},
            )

        # 12. Real Specification Sets & Acceptance Limits
        # A) Silica SLC (BFS)
        spec_silica, _ = SpecificationSet.objects.get_or_create(
            code='DCTS-SILICA-SLC-BFS',
            defaults={'title': 'DC Specification — Silica SLC (BFS) K-Checker', 'revision': 'Rev 01'},
        )
        silica_limits = [
            (TestCategory.BD, 'BD', Decimal('1750'), None, 'kg/m3', '> 1750'),
            (TestCategory.AP, 'AP', None, Decimal('24.0'), '%', '< 24'),
            (TestCategory.CCS, 'CCS', Decimal('20.0'), None, 'MPa', '> 20'),
            (TestCategory.PLC, 'PLC', Decimal('-0.20'), Decimal('0.20'), '%', '< ± 0.2'),
            (TestCategory.CREEP, 'CREEP', None, Decimal('0.20'), '%', '< 0.2'),
            (TestCategory.RUL, 'RUL_T0.5', Decimal('1530'), None, '°C', '> 1530'),
            (TestCategory.RUL, 'RUL_T2', Decimal('1600'), None, '°C', '> 1600'),
            (TestCategory.RUL, 'RUL_T5', Decimal('1600'), None, '°C', '> 1600'),
            (TestCategory.RESIDUAL_QUARTZ, 'RESIDUAL_QUARTZ', None, Decimal('1.0'), '%', '< 1'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Al2O3', None, Decimal('1.0'), '%', '< 1'),
            (TestCategory.CHEMICAL_ANALYSIS, 'SiO2', Decimal('95.0'), None, '%', '> 95'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Fe2O3', None, Decimal('1.0'), '%', '< 1'),
            (TestCategory.CHEMICAL_ANALYSIS, 'TiO2', None, Decimal('0.20'), '%', '< 0.2'),
            (TestCategory.CHEMICAL_ANALYSIS, 'K2O_Na2O', None, Decimal('0.20'), '%', '< 0.2'),
            (TestCategory.CHEMICAL_ANALYSIS, 'CaO', None, Decimal('3.0'), '%', '< 3'),
        ]
        silica_mat = materials_dict['MAT-SILICA-SLC-BFS']
        for tcat, pcode, min_v, max_v, unit, disp in silica_limits:
            SpecificationLimit.objects.update_or_create(
                specification_set=spec_silica,
                test_definition=test_defs[tcat],
                material_grade=silica_mat.name,
                parameter_code=pcode,
                defaults={
                    'material': silica_mat,
                    'min_value': min_v,
                    'max_value': max_v,
                    'unit': unit,
                    'display_spec_text': disp,
                    'is_critical': True,
                },
            )

        # B) High Alumina HA-70
        spec_ha, _ = SpecificationSet.objects.get_or_create(
            code='DCTS-HA-70-CHECKER',
            defaults={'title': 'DC Specification — High Alumina HA-70 Brick', 'revision': 'Rev 01'},
        )
        ha_mat = materials_dict['MAT-HA-70']
        ha_limits = [
            (TestCategory.BD, 'BD', Decimal('2550'), None, 'kg/m3', '> 2550'),
            (TestCategory.AP, 'AP', None, Decimal('20.0'), '%', '< 20'),
            (TestCategory.CCS, 'CCS', Decimal('60.0'), None, 'MPa', '> 60'),
            (TestCategory.PLC, 'PLC', Decimal('-0.40'), Decimal('0.40'), '%', '< ± 0.4'),
            (TestCategory.RUL, 'RUL_T0.5', Decimal('1550'), None, '°C', '> 1550'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Al2O3', Decimal('70.0'), None, '%', '> 70'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Fe2O3', None, Decimal('2.5'), '%', '< 2.5'),
            (TestCategory.CHEMICAL_ANALYSIS, 'TiO2', None, Decimal('3.0'), '%', '< 3.0'),
            (TestCategory.MOR, 'MOR', Decimal('12.0'), None, 'MPa', '> 12'),
        ]
        for tcat, pcode, min_v, max_v, unit, disp in ha_limits:
            SpecificationLimit.objects.update_or_create(
                specification_set=spec_ha,
                test_definition=test_defs[tcat],
                material_grade=ha_mat.name,
                parameter_code=pcode,
                defaults={
                    'material': ha_mat,
                    'min_value': min_v,
                    'max_value': max_v,
                    'unit': unit,
                    'display_spec_text': disp,
                    'is_critical': True,
                },
            )

        # C) Magnesite-Carbon MC-10
        spec_mgc, _ = SpecificationSet.objects.get_or_create(
            code='DCTS-MAG-C-10',
            defaults={'title': 'DC Specification — Magnesite-Carbon MC-10 Slag Zone', 'revision': 'Rev 01'},
        )
        mgc_mat = materials_dict['MAT-MAG-C-10']
        mgc_limits = [
            (TestCategory.BD, 'BD', Decimal('2850'), None, 'kg/m3', '> 2850'),
            (TestCategory.AP, 'AP', None, Decimal('6.0'), '%', '< 6'),
            (TestCategory.CCS, 'CCS', Decimal('40.0'), None, 'MPa', '> 40'),
            (TestCategory.CHEMICAL_ANALYSIS, 'MgO', Decimal('85.0'), None, '%', '> 85'),
            (TestCategory.CHEMICAL_ANALYSIS, 'C', Decimal('9.5'), None, '%', '> 9.5'),
            (TestCategory.CHEMICAL_ANALYSIS, 'SiO2', None, Decimal('2.5'), '%', '< 2.5'),
            (TestCategory.CHEMICAL_ANALYSIS, 'CaO', None, Decimal('2.5'), '%', '< 2.5'),
            (TestCategory.MOR, 'MOR', Decimal('10.0'), None, 'MPa', '> 10'),
        ]
        for tcat, pcode, min_v, max_v, unit, disp in mgc_limits:
            SpecificationLimit.objects.update_or_create(
                specification_set=spec_mgc,
                test_definition=test_defs[tcat],
                material_grade=mgc_mat.name,
                parameter_code=pcode,
                defaults={
                    'material': mgc_mat,
                    'min_value': min_v,
                    'max_value': max_v,
                    'unit': unit,
                    'display_spec_text': disp,
                    'is_critical': True,
                },
            )

        # D) Dense Fireclay DFC-42
        spec_dfc, _ = SpecificationSet.objects.get_or_create(
            code='DCTS-DFC-42',
            defaults={'title': 'DC Specification — Dense Fireclay DFC-42 Bottom Checkers', 'revision': 'Rev 01'},
        )
        dfc_mat = materials_dict['MAT-DFC-42']
        dfc_limits = [
            (TestCategory.BD, 'BD', Decimal('2150'), None, 'kg/m3', '> 2150'),
            (TestCategory.AP, 'AP', None, Decimal('22.0'), '%', '< 22'),
            (TestCategory.CCS, 'CCS', Decimal('35.0'), None, 'MPa', '> 35'),
            (TestCategory.PLC, 'PLC', Decimal('-0.30'), Decimal('0.30'), '%', '< ± 0.3'),
            (TestCategory.RUL, 'RUL_T0.5', Decimal('1420'), None, '°C', '> 1420'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Al2O3', Decimal('40.0'), None, '%', '> 40'),
            (TestCategory.CHEMICAL_ANALYSIS, 'Fe2O3', None, Decimal('2.8'), '%', '< 2.8'),
        ]
        for tcat, pcode, min_v, max_v, unit, disp in dfc_limits:
            SpecificationLimit.objects.update_or_create(
                specification_set=spec_dfc,
                test_definition=test_defs[tcat],
                material_grade=dfc_mat.name,
                parameter_code=pcode,
                defaults={
                    'material': dfc_mat,
                    'min_value': min_v,
                    'max_value': max_v,
                    'unit': unit,
                    'display_spec_text': disp,
                    'is_critical': True,
                },
            )

        # 13. Predefined Test Plan Templates (Phase 2 Predefined Test Mapping)
        templates_spec = [
            (
                'Silica SLC (BFS) K-Checker Standard Suite',
                silica_mat,
                MaterialType.SILICA_CHECKERS,
                [TestCategory.BD, TestCategory.AP, TestCategory.CCS, TestCategory.PLC, TestCategory.CREEP, TestCategory.RUL, TestCategory.CHEMICAL_ANALYSIS, TestCategory.RESIDUAL_QUARTZ, TestCategory.REVERSIBLE_THERMAL_EXP],
            ),
            (
                'High Alumina HA-70 Standard Suite',
                ha_mat,
                MaterialType.SHAPED_DENSE,
                [TestCategory.BD, TestCategory.AP, TestCategory.CCS, TestCategory.PLC, TestCategory.RUL, TestCategory.CHEMICAL_ANALYSIS, TestCategory.MOR],
            ),
            (
                'Magnesite-Carbon MC-10 Standard Suite',
                mgc_mat,
                MaterialType.SHAPED_DENSE,
                [TestCategory.BD, TestCategory.AP, TestCategory.CCS, TestCategory.CHEMICAL_ANALYSIS, TestCategory.MOR],
            ),
            (
                'Dense Fireclay DFC-42 Standard Suite',
                dfc_mat,
                MaterialType.SHAPED_DENSE,
                [TestCategory.BD, TestCategory.AP, TestCategory.CCS, TestCategory.PLC, TestCategory.RUL, TestCategory.CHEMICAL_ANALYSIS],
            ),
            (
                'Low Cement Castable LCC-60 Suite',
                materials_dict['MAT-LCC-60'],
                MaterialType.UNSHAPED_CASTABLE,
                [TestCategory.FLOW, TestCategory.GRAIN_SIZE, TestCategory.BD, TestCategory.CCS, TestCategory.PLC, TestCategory.CHEMICAL_ANALYSIS],
            ),
        ]
        for tname, tmat, tcat, tmethods in templates_spec:
            tpl, _ = TestPlanTemplate.objects.update_or_create(
                name=tname,
                defaults={
                    'description': f'Mandatory Danieli Corus acceptance test suite for {tmat.name}.',
                    'material': tmat,
                    'material_category': tcat,
                    'is_active': True,
                },
            )
            tpl.methods.set([test_methods[c] for c in tmethods])

        self.stdout.write(self.style.SUCCESS(
            "Successfully seeded Danieli Corus Industrial Master Data:\n"
            f"  - Organizations: {Organization.objects.count()}\n"
            f"  - Facilities: {Facility.objects.count()}\n"
            f"  - Testing Laboratories: {Laboratory.objects.count()}\n"
            f"  - Operational Instruments: {Instrument.objects.count()}\n"
            f"  - Clients: {Client.objects.count()}\n"
            f"  - Vendors: {Vendor.objects.count()}\n"
            f"  - Relining Projects: {Project.objects.count()}\n"
            f"  - Refractory Materials: {Material.objects.count()}\n"
            f"  - Production Material Lots: {MaterialLot.objects.count()}\n"
            f"  - Specification Sets: {SpecificationSet.objects.count()}\n"
            f"  - DC Acceptance Limits: {SpecificationLimit.objects.count()}\n"
            f"  - Predefined Test Plan Templates: {TestPlanTemplate.objects.count()}\n"
        ))
