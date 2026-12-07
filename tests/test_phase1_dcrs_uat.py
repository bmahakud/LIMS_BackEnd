from datetime import date, timedelta
from decimal import Decimal
import pytest
from django.core.management import call_command
from django.db import IntegrityError
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from accounts.models import User, Role, RoleType, OrganizationMembership
from audit.models import AuditEvent, AuditAction
from laboratory.models import Laboratory, Instrument
from organizations.models import Organization, Facility
from projects.models import Project, MaterialLot
from quality.models import SpecificationEvaluationStatus, FinalDecisionOutcome
from quality.services import SpecificationService
from reports.services import ReportingService
from results.models import TestRun, Result, ComparisonQualifier, VerificationStatus
from results.services import CalculationRegistry
from samples.models import Sample, SampleStatus, PackagingCondition
from test_catalogue.models import TestCategory, TestMethod, SpecificationSet, SpecificationLimit
from work_orders.models import WorkOrder, TestAssignment


@pytest.fixture
def khordha_p004934_env(db):
    call_command('seed_khordha_lims')
    # Verify idempotency (second run must succeed with zero errors/duplicates)
    call_command('seed_khordha_lims')

    org = Organization.objects.get(name='Danieli Corus India (DCRS)')
    facility = Facility.objects.get(code='DC-KHD-01')
    lab_phys = Laboratory.objects.get(facility=facility, code='KHD-PHYS')
    lab_chem = Laboratory.objects.get(facility=facility, code='KHD-CHEM')
    lab_mech = Laboratory.objects.get(facility=facility, code='KHD-MECH')
    lab_therm = Laboratory.objects.get(facility=facility, code='KHD-THERM')

    def make_user(email, first, last, role_type):
        u = User.objects.create_user(email=email, password='StrongPassword123!', first_name=first, last_name=last)
        r = Role.objects.get(role_type=role_type)
        OrganizationMembership.objects.create(user=u, organization=org, facility=facility, role=r, is_primary=True)
        return u

    clerk = make_user('clerk.khd@dcrs.in', 'Amit', 'Patnaik', RoleType.SAMPLE_CLERK)
    manager = make_user('manager.khd@dcrs.in', 'Suresh', 'Mohanty', RoleType.LAB_MANAGER)
    tech = make_user('tech.khd@dcrs.in', 'Deepak', 'Sahoo', RoleType.LAB_TECHNICIAN)
    qa = make_user('qa.khd@dcrs.in', 'Priya', 'Dash', RoleType.QA_REVIEWER)
    approver = make_user('approver.khd@dcrs.in', 'Dr. Shridhar', 'V', RoleType.AUTHORIZED_APPROVER)

    project = Project.objects.get(code='P004934')
    lot = MaterialLot.objects.get(project=project, lot_number='Lot 10')
    spec_set = SpecificationSet.objects.get(code='DCTS-SILICA-SLC-BFS')

    return {
        'org': org, 'facility': facility,
        'lab_phys': lab_phys, 'lab_chem': lab_chem, 'lab_mech': lab_mech, 'lab_therm': lab_therm,
        'clerk': clerk, 'manager': manager, 'tech': tech, 'qa': qa, 'approver': approver,
        'project': project, 'lot': lot, 'spec_set': spec_set,
    }


@pytest.mark.django_db
def test_khordha_seed_multi_lab_and_15_instruments(khordha_p004934_env):
    env = khordha_p004934_env
    assert Laboratory.objects.filter(facility=env['facility']).count() == 4
    assert Instrument.objects.filter(laboratory__facility=env['facility']).count() == 15
    assert SpecificationLimit.objects.filter(specification_set=env['spec_set']).count() == 15


@pytest.mark.django_db
def test_calculation_registry_accuracy_and_sanity_checks():
    # Exact P004934 Silica SLC Bulk Density (~1859 kg/m3) & Apparent Porosity (~19.9%)
    # Dry mass = 185.9g, Saturated mass = 205.8g, Suspended mass = 105.8g -> bulk vol = 100.0 cm3
    bd_kg = CalculationRegistry.calculate_bulk_density(
        dry_mass_g=Decimal('185.9'),
        soaked_mass_g=Decimal('205.8'),
        hydrostatic_mass_g=Decimal('105.8'),
    )
    assert bd_kg == Decimal('1859')

    bd_g = CalculationRegistry.calculate_bulk_density(
        dry_mass_g=Decimal('185.9'),
        soaked_mass_g=Decimal('205.8'),
        hydrostatic_mass_g=Decimal('105.8'),
        unit='g/cm3',
    )
    assert bd_g == Decimal('1.86')

    ap = CalculationRegistry.calculate_apparent_porosity(
        dry_mass_g=Decimal('185.9'),
        soaked_mass_g=Decimal('205.8'),
        hydrostatic_mass_g=Decimal('105.8'),
    )
    assert ap == Decimal('19.9')

    # Physical sanity guard: saturated mass cannot be less than dry mass
    with pytest.raises(ValueError, match="cannot be less than dry mass"):
        CalculationRegistry.calculate_apparent_porosity(
            dry_mass_g=Decimal('200.0'),
            soaked_mass_g=Decimal('195.0'),
            hydrostatic_mass_g=Decimal('100.0'),
        )

    # PLC (ISO 2478): +0.01% and -0.02%
    assert CalculationRegistry.calculate_permanent_linear_change(Decimal('100.00'), Decimal('100.01')) == Decimal('0.01')
    assert CalculationRegistry.calculate_permanent_linear_change(Decimal('100.00'), Decimal('99.98')) == Decimal('-0.02')

    # MOR (ISO 5013)
    mor = CalculationRegistry.calculate_modulus_of_rupture(
        peak_load_n=Decimal('2500'), span_mm=Decimal('125'), width_mm=Decimal('25'), height_mm=Decimal('25')
    )
    assert mor == Decimal('30.0')

    # Sieve Distribution (ISO 1927-3)
    sieve = CalculationRegistry.calculate_sieve_distribution(
        Decimal('100.0'), {'3mm': Decimal('20.0'), '1mm': Decimal('50.0'), 'pan': Decimal('30.0')}
    )
    assert sieve['mass_recovery_pct'] == '100.0'
    assert sieve['fractions'][1]['cumulative_retained_pct'] == '70.0'


@pytest.mark.django_db
def test_specification_service_dual_bounds_and_all_qualifiers(khordha_p004934_env):
    env = khordha_p004934_env
    plc_limit = SpecificationLimit.objects.get(specification_set=env['spec_set'], parameter_code='PLC')
    rul_limit = SpecificationLimit.objects.get(specification_set=env['spec_set'], parameter_code='RUL_T0.5')
    na_limit = SpecificationLimit.objects.get(specification_set=env['spec_set'], parameter_code='K2O_Na2O')

    # PLC dual bound (-0.20 to +0.20): >0.10 must be INDETERMINATE (NOT PASS!)
    res_ambig = Result(parameter_code='PLC', raw_input_text='>0.10', numeric_value=Decimal('0.10'), qualifier=ComparisonQualifier.GREATER_THAN, unit='%')
    st, _, _ = SpecificationService.evaluate_result(res_ambig, plc_limit)
    assert st == SpecificationEvaluationStatus.INDETERMINATE

    # PLC exact -0.02 -> PASS
    res_plc_ok = Result(parameter_code='PLC', raw_input_text='-0.02', numeric_value=Decimal('-0.02'), qualifier=ComparisonQualifier.NONE, unit='%')
    st_ok, _, _ = SpecificationService.evaluate_result(res_plc_ok, plc_limit)
    assert st_ok == SpecificationEvaluationStatus.PASS

    # RUL >=1600 against min 1530 -> PASS
    res_gte = Result(parameter_code='RUL_T0.5', raw_input_text='>=1600', numeric_value=Decimal('1600'), qualifier=ComparisonQualifier.GREATER_THAN_OR_EQUAL, unit='°C')
    st_gte, _, _ = SpecificationService.evaluate_result(res_gte, rul_limit)
    assert st_gte == SpecificationEvaluationStatus.PASS

    # Approximate ~0.18 -> NEEDS_REVIEW (never auto-passed)
    res_approx = Result(parameter_code='K2O_Na2O', raw_input_text='~0.18', numeric_value=Decimal('0.18'), qualifier=ComparisonQualifier.APPROX, unit='%')
    st_app, _, _ = SpecificationService.evaluate_result(res_approx, na_limit)
    assert st_app == SpecificationEvaluationStatus.NEEDS_REVIEW


@pytest.mark.django_db
def test_calibration_lockout_blocks_expired_instrument(khordha_p004934_env):
    env = khordha_p004934_env
    client = APIClient()

    expired_eq = Instrument.objects.get(asset_tag='KHD-EQ-13')
    expired_eq.next_calibration_due = date.today() - timedelta(days=5)
    expired_eq.save()
    assert expired_eq.is_calibration_valid is False

    sample = Sample.objects.create(
        sample_code='Lot 10 cal-test', crc_code='87999',
        material_lot=env['lot'], current_facility=env['facility'],
        quantity_bricks=2, sampling_date='2026-02-01', sampled_by='Inspector',
        status=SampleStatus.PREPARATION,
    )
    client.force_authenticate(user=env['manager'])
    sp_res = client.post(f'/api/v1/samples/samples/{sample.id}/prepare-specimens/', {'count': 1, 'geometry': 'Cube 50mm'}, format='json')
    assert sp_res.status_code == status.HTTP_201_CREATED
    specimen_id = sp_res.json()[0]['id']

    wo_res = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-CAL-01', 'laboratory': str(env['lab_mech'].id), 'target_completion_date': '2026-03-01'
    }, format='json')
    assert wo_res.status_code == status.HTTP_201_CREATED
    wo_id = wo_res.json()['id']

    ccs_method = TestMethod.objects.get(test_definition__code=TestCategory.CCS)
    assign_res = client.post('/api/v1/work-orders/assignments/', {
        'work_order': wo_id, 'specimen': specimen_id, 'test_method': str(ccs_method.id),
        'instrument': str(expired_eq.id), 'assigned_technician': str(env['tech'].id),
    }, format='json')
    assert assign_res.status_code == status.HTTP_400_BAD_REQUEST
    assert 'Calibration Lapsed' in str(assign_res.json())


@pytest.mark.django_db
def test_security_master_data_and_null_facility_uniqueness(khordha_p004934_env):
    env = khordha_p004934_env
    client = APIClient()

    # Technician must NOT be able to create or delete Projects
    client.force_authenticate(user=env['tech'])
    res_create = client.post('/api/v1/projects/projects/', {
        'code': 'UNAUTH-PRJ', 'name': 'Hack', 'client': str(env['project'].client_id),
        'plant_asset': 'BF1', 'start_date': '2026-01-01',
    }, format='json')
    assert res_create.status_code == status.HTTP_403_FORBIDDEN

    res_del = client.delete(f'/api/v1/projects/projects/{env["project"].id}/')
    assert res_del.status_code == status.HTTP_403_FORBIDDEN

    # Email lowercasing in CustomUserManager
    upper_user = User.objects.create_user(email='MixedCase.User@DCRS.IN', password='StrongPassword123!', first_name='Test', last_name='Case')
    assert upper_user.email == 'mixedcase.user@dcrs.in'

    # NULL facility uniqueness constraint blocks duplicate org-level memberships
    sa_role = Role.objects.get(role_type=RoleType.SUPER_ADMIN)
    OrganizationMembership.objects.create(user=upper_user, organization=env['org'], facility=None, role=sa_role)
    with pytest.raises(IntegrityError):
        OrganizationMembership.objects.create(user=upper_user, organization=env['org'], facility=None, role=sa_role)


@pytest.mark.django_db
def test_full_p004934_phase1_uat_end_to_end(khordha_p004934_env):
    """
    Full Phase 1 UAT walkthrough reproducing real P004934 OCL Silica SLC (BFS) Lot 10 report:
    Sample Registration -> QR Label & Scan Lookup -> R-01 Digital Checklist -> Receipt (no duplicates)
    -> Specimen Cutting -> Work Orders -> Auto-Calculation (AP/BD/CCS/PLC) + XRF Chemical Entries
    -> QA Verification & Sample Spec Evaluation -> Single & Multi-Sample Consolidated CRC PDF -> Linked Retest
    """
    env = khordha_p004934_env
    client = APIClient()

    # 1. Sample Clerk registers Lot 10 kka/01 (CRC 87563) and Lot 10 kka/02 (CRC 87564)
    client.force_authenticate(user=env['clerk'])
    s1_res = client.post('/api/v1/samples/samples/', {
        'sample_code': 'Lot 10 kka/01',
        'crc_code': '87563',
        'material_lot': str(env['lot'].id),
        'current_facility': str(env['facility'].id),
        'sample_category': 'BRICKS',
        'quantity_bricks': 6,
        'sampling_date': '2023-02-01',
        'sampled_by': 'DC Inspector',
        'lead_time_days': 7,
    }, format='json')
    assert s1_res.status_code == status.HTTP_201_CREATED
    s1_id = s1_res.json()['id']
    qr_token = s1_res.json()['qr_code_token']
    assert qr_token.startswith('DCQR-')

    s2_res = client.post('/api/v1/samples/samples/', {
        'sample_code': 'Lot 10 kka/02',
        'crc_code': '87564',
        'material_lot': str(env['lot'].id),
        'current_facility': str(env['facility'].id),
        'sample_category': 'BRICKS',
        'quantity_bricks': 6,
        'sampling_date': '2023-02-01',
        'sampled_by': 'DC Inspector',
    }, format='json')
    assert s2_res.status_code == status.HTTP_201_CREATED
    s2_id = s2_res.json()['id']

    # 2. QR Label Generation (JSON + raw PNG) & Barcode Scan Lookup
    qr_json = client.get(f'/api/v1/samples/samples/{s1_id}/qr-label/')
    assert qr_json.status_code == status.HTTP_200_OK
    assert qr_json.json()['crc_code'] == '87563'
    assert len(qr_json.json()['qr_png_base64']) > 100

    qr_png = client.get(f'/api/v1/samples/samples/{s1_id}/qr-label/?output=png')
    assert qr_png.status_code == status.HTTP_200_OK
    assert qr_png.content.startswith(b'\x89PNG')

    lookup_res = client.get(f'/api/v1/samples/samples/lookup/?code={qr_json.json()["qr_payload"]}')
    assert lookup_res.status_code == status.HTTP_200_OK
    assert lookup_res.json()['id'] == s1_id

    # 3. Digital 13-Test Checklist (R-01 Page 5)
    chk_res = client.post(f'/api/v1/samples/samples/{s1_id}/checklist/', {
        'tests_selected': ['AP', 'BD', 'CCS', 'PLC', 'CREEP', 'RUL', 'CHEMICAL_ANALYSIS'],
        'plc_temp_c': 1500,
        'plc_soaking_hours': '5.0',
        'chemical_elements': ['Al2O3', 'SiO2', 'Fe2O3', 'TiO2', 'K2O', 'Na2O', 'CaO', 'MgO', 'P2O5'],
        'testing_standards_followed': 'ISO 5017, ISO 10059-1, ISO 2478, ISO 3187, ISO 1893, ISO 12677',
    }, format='json')
    assert chk_res.status_code == status.HTTP_201_CREATED

    # 4. Record Receipt + Verify duplicate receipt returns clean HTTP 400 (NOT 500)
    for sid in (s1_id, s2_id):
        rec = client.post(f'/api/v1/samples/samples/{sid}/receipt/', {
            'packaging_condition': PackagingCondition.INTACT,
            'moisture_barrier_intact': True,
            'heat_numbers_verified': True,
        }, format='json')
        assert rec.status_code == status.HTTP_200_OK
        assert rec.json()['status'] == SampleStatus.RECEIVED

    dup_rec = client.post(f'/api/v1/samples/samples/{s1_id}/receipt/', {
        'packaging_condition': PackagingCondition.INTACT,
    }, format='json')
    assert dup_rec.status_code == status.HTTP_400_BAD_REQUEST

    # 5. Prepare Specimens & Create Multi-Lab Work Orders + Assignments
    client.force_authenticate(user=env['manager'])
    sp1 = client.post(f'/api/v1/samples/samples/{s1_id}/prepare-specimens/', {'count': 1, 'geometry': 'Cylinder 50x50mm'}, format='json').json()[0]
    sp2 = client.post(f'/api/v1/samples/samples/{s2_id}/prepare-specimens/', {'count': 1, 'geometry': 'Cylinder 50x50mm'}, format='json').json()[0]

    eq_bal = Instrument.objects.get(asset_tag='KHD-EQ-07')
    eq_xrf = Instrument.objects.get(asset_tag='KHD-EQ-08')
    m_bd = TestMethod.objects.get(test_definition__code=TestCategory.BD)
    m_chem = TestMethod.objects.get(test_definition__code=TestCategory.CHEMICAL_ANALYSIS)

    wo_phys = WorkOrder.objects.create(order_number='WO-P004934-PHYS', laboratory=env['lab_phys'], created_by=env['manager'], target_completion_date='2023-02-10')
    wo_chem = WorkOrder.objects.create(order_number='WO-P004934-CHEM', laboratory=env['lab_chem'], created_by=env['manager'], target_completion_date='2023-02-10')

    a1_phys = TestAssignment.objects.create(work_order=wo_phys, specimen_id=sp1['id'], test_method=m_bd, instrument=eq_bal, assigned_technician=env['tech'])
    a2_phys = TestAssignment.objects.create(work_order=wo_phys, specimen_id=sp2['id'], test_method=m_bd, instrument=eq_bal, assigned_technician=env['tech'])
    a1_chem = TestAssignment.objects.create(work_order=wo_chem, specimen_id=sp1['id'], test_method=m_chem, instrument=eq_xrf, assigned_technician=env['tech'])

    # 6. Technician runs tests and calls Auto-Calculation Endpoint for AP/BD + PLC + CCS
    client.force_authenticate(user=env['tech'])
    run1_phys = client.post('/api/v1/results/runs/', {
        'assignment': str(a1_phys.id), 'instrument': str(eq_bal.id), 'started_at': timezone.now().isoformat()
    }, format='json').json()
    run2_phys = client.post('/api/v1/results/runs/', {
        'assignment': str(a2_phys.id), 'instrument': str(eq_bal.id), 'started_at': timezone.now().isoformat()
    }, format='json').json()
    run1_chem = client.post('/api/v1/results/runs/', {
        'assignment': str(a1_chem.id), 'instrument': str(eq_xrf.id), 'started_at': timezone.now().isoformat()
    }, format='json').json()

    calc1 = client.post(f'/api/v1/results/runs/{run1_phys["id"]}/calculate/', {
        'formula': 'AP_BD',
        'inputs': {'dry_mass_g': '185.9', 'soaked_mass_g': '205.8', 'hydrostatic_mass_g': '105.8'},
    }, format='json')
    assert calc1.status_code == status.HTTP_201_CREATED
    vals1 = {r['parameter_code']: r['raw_input_text'] for r in calc1.json()}
    assert vals1 == {'BD': '1859', 'AP': '19.9'}

    calc2 = client.post(f'/api/v1/results/runs/{run2_phys["id"]}/calculate/', {
        'formula': 'AP_BD',
        'inputs': {'dry_mass_g': '185.4', 'soaked_mass_g': '205.6', 'hydrostatic_mass_g': '105.6'},
    }, format='json')
    assert calc2.status_code == status.HTTP_201_CREATED
    vals2 = {r['parameter_code']: r['raw_input_text'] for r in calc2.json()}
    assert vals2 == {'BD': '1854', 'AP': '20.2'}

    # Record P004934 XRF chemical oxides on sample 1
    for oxide, val in [('Al2O3', '0.32'), ('SiO2', '96.0'), ('Fe2O3', '0.82'), ('TiO2', '0.02'), ('CaO', '2.4')]:
        r_chem = client.post('/api/v1/results/entries/', {
            'test_run': run1_chem['id'], 'test_method': str(m_chem.id),
            'parameter_code': oxide, 'raw_input_text': val, 'unit': '%',
        }, format='json')
        assert r_chem.status_code == status.HTTP_201_CREATED

    # 7. QA Reviewer verifies all results & runs batch sample evaluation against DCTS-SILICA-SLC-BFS
    client.force_authenticate(user=env['qa'])
    all_results = Result.objects.filter(test_run__assignment__specimen__parent_sample_id__in=[s1_id, s2_id])
    for res in all_results:
        vres = client.post(f'/api/v1/results/entries/{res.id}/verify/', {'comments': 'Checked against raw sheet.'}, format='json')
        assert vres.status_code == status.HTTP_200_OK

    eval_s1 = client.post('/api/v1/quality/reviews/evaluate-sample/', {
        'sample_id': s1_id, 'specification_set_id': str(env['spec_set'].id),
    }, format='json')
    assert eval_s1.status_code == status.HTTP_200_OK
    assert len(eval_s1.json()) == 7  # BD, AP, Al2O3, SiO2, Fe2O3, TiO2, CaO
    assert all(r['evaluation_status'] == SpecificationEvaluationStatus.PASS for r in eval_s1.json())

    # 8. Authorized Approver issues Individual Report + Multi-Sample Consolidated CRC Report & downloads PDFs
    client.force_authenticate(user=env['approver'])
    rep1 = client.post('/api/v1/reports/reports/issue/', {
        'sample_id': s1_id,
        'specification_set_id': str(env['spec_set'].id),
        'outcome': FinalDecisionOutcome.ACCORDING_TO_SPEC,
        'decision_notes': 'Lot 10 kka/01 fully conforms to DCTS Silica SLC specification.',
    }, format='json')
    assert rep1.status_code == status.HTTP_201_CREATED
    assert rep1.json()['report_snapshot_json']['sha256_hash'] == rep1.json()['sha256_hash']
    assert rep1.json()['report_snapshot_json']['manufacturer_name'] == 'OCL'
    assert rep1.json()['report_snapshot_json']['dc_code'] == 'K (checker)'

    pdf1 = client.get(f'/api/v1/reports/reports/{rep1.json()["id"]}/pdf/')
    assert pdf1.status_code == status.HTTP_200_OK
    assert pdf1.content.startswith(b'%PDF')

    crc_res = client.post('/api/v1/reports/crc/issue/', {
        'project_id': str(env['project'].id),
        'sample_ids': [s1_id, s2_id],
        'specification_set_id': str(env['spec_set'].id),
        'outcome': FinalDecisionOutcome.ACCORDING_TO_SPEC,
        'decision_notes': 'OCL Silica SLC Lot 10 approved for JSW Toranagallu P004934.',
    }, format='json')
    assert crc_res.status_code == status.HTTP_201_CREATED
    crc_pdf = client.get(f'/api/v1/reports/crc/{crc_res.json()["id"]}/pdf/')
    assert crc_pdf.status_code == status.HTTP_200_OK
    assert crc_pdf.content.startswith(b'%PDF')

    # 9. Linked Retest Spawn (87563 -> 87563-RT1) preserving original sample immutably
    rt_res = client.post(f'/api/v1/samples/samples/{s1_id}/retest/', {
        'reason': 'Client requested verification re-check of residual quartz and AP.',
    }, format='json')
    assert rt_res.status_code == status.HTTP_201_CREATED
    assert rt_res.json()['sample_code'] == 'Lot 10 kka/01-RT1'
    assert rt_res.json()['crc_code'] == '87563-RT1'
    assert rt_res.json()['retest_of'] == s1_id

    # 10. Verify ISO 17025 Audit Trail captured key lifecycle events
    actions = set(AuditEvent.objects.values_list('action', flat=True))
    assert {AuditAction.RECEIPT, AuditAction.CHECKLIST, AuditAction.RECORD_RESULT, AuditAction.VERIFY, AuditAction.ISSUE_REPORT, AuditAction.RETEST}.issubset(actions)
