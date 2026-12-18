from datetime import date, timedelta
from decimal import Decimal
import pytest
from django.core.management import call_command
from rest_framework import status
from rest_framework.test import APIClient

from accounts.models import User, Role, RoleType, OrganizationMembership
from laboratory.models import Laboratory, Instrument
from organizations.models import Organization, Facility
from projects.models import Client, Vendor, Project, Material, MaterialLot
from test_catalogue.models import SpecificationSet, SpecificationLimit, TestPlanTemplate, TestCategory, TestMethod
from samples.models import Sample, SampleStatus
from work_orders.models import WorkOrder, TestAssignment, WorkOrderStatus
from results.models import TestRun
from communications.models import Notification, NotificationEventType


@pytest.fixture
def phase2_test_env(db):
    call_command('seed_industrial_master_data')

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

    clerk = make_user('clerk.phase2@dcrs.in', 'Sample', 'Clerk', RoleType.SAMPLE_CLERK)
    manager = make_user('manager.phase2@dcrs.in', 'Lab', 'Manager', RoleType.LAB_MANAGER)
    tech = make_user('tech.phase2@dcrs.in', 'Bench', 'Technician', RoleType.LAB_TECHNICIAN)
    qa = make_user('qa.phase2@dcrs.in', 'QA', 'Reviewer', RoleType.QA_REVIEWER)
    approver = make_user('approver.phase2@dcrs.in', 'Technical', 'Approver', RoleType.AUTHORIZED_APPROVER)

    project_p4934 = Project.objects.get(code='P004934')
    lot_p4934 = MaterialLot.objects.get(project=project_p4934, lot_number='Lot 10')

    return {
        'org': org,
        'facility': facility,
        'lab_phys': lab_phys,
        'lab_chem': lab_chem,
        'lab_mech': lab_mech,
        'lab_therm': lab_therm,
        'clerk': clerk,
        'manager': manager,
        'tech': tech,
        'qa': qa,
        'approver': approver,
        'project': project_p4934,
        'lot': lot_p4934,
    }


@pytest.mark.django_db
def test_master_data_completeness(phase2_test_env):
    """
    Validates that real industrial master data is loaded with zero placeholders.
    """
    assert Client.objects.count() >= 5
    assert Vendor.objects.count() >= 6
    assert Project.objects.count() >= 5
    assert Material.objects.count() >= 6
    assert SpecificationSet.objects.count() >= 4
    assert SpecificationLimit.objects.count() >= 30
    assert TestPlanTemplate.objects.count() >= 5

    # Check key Danieli Corus materials
    materials = set(Material.objects.values_list('name', flat=True))
    assert 'Silica SLC (BFS)' in materials
    assert 'High Alumina HA-70' in materials
    assert 'Magnesite-Carbon MC-10' in materials
    assert 'Dense Fireclay DFC-42' in materials


@pytest.mark.django_db
def test_predefined_test_mapping_api(phase2_test_env):
    """
    Phase 2: Predefined test mapping endpoint auto-populates mandatory checklist per material grade.
    """
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['clerk'])

    ha_mat = Material.objects.get(code='MAT-HA-70')
    res = client.get(f'/api/v1/catalogue/templates/by-material/?material_id={ha_mat.id}')
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data['material_name'] == 'High Alumina HA-70'
    assert 'BD' in data['tests_selected']
    assert 'AP' in data['tests_selected']
    assert 'CCS' in data['tests_selected']
    assert 'PLC' in data['tests_selected']
    assert len(data['methods']) >= 5


@pytest.mark.django_db
def test_mobile_scan_and_pending_intakes_api(phase2_test_env):
    """
    Phase 2 Mobile Scan Module:
    Shop-floor barcode/QR scan returns complete inspection context and permitted actions.
    """
    env = phase2_test_env
    login_client = APIClient(enforce_csrf_checks=True)
    csrf = login_client.get('/api/v1/auth/csrf/')
    login = login_client.post(
        '/api/v1/auth/login/',
        {'email': env['clerk'].email, 'password': 'StrongPassword123!'},
        HTTP_X_CSRFTOKEN=csrf.data['csrfToken'],
        HTTP_X_LIMS_CLIENT='mobile',
    )
    assert login.status_code == status.HTTP_200_OK

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['mobile_access_token']}")

    # Create registered sample
    sample = Sample.objects.create(
        sample_code='DC-SMP-SCAN-01',
        crc_code='87101',
        material_lot=env['lot'],
        current_facility=env['facility'],
        quantity_bricks=10,
        sampling_date=date(2026, 3, 1),
        sampled_by='DC Site Inspector',
        status=SampleStatus.REGISTERED,
    )

    # 1. Pending intakes queue
    pending_res = client.get('/api/v1/samples/samples/pending-intakes/')
    assert pending_res.status_code == status.HTTP_200_OK
    codes = [s['sample_code'] for s in pending_res.json()]
    assert 'DC-SMP-SCAN-01' in codes

    # 2. Mobile scan by QR token
    scan_res = client.post('/api/v1/samples/samples/mobile-scan/', {'code': sample.qr_code_token}, format='json')
    assert scan_res.status_code == status.HTTP_200_OK
    sdata = scan_res.json()
    assert sdata['sample']['sample_code'] == 'DC-SMP-SCAN-01'
    assert sdata['sample']['material_name'] == 'Silica SLC (BFS)'
    assert 'confirm_receipt' in sdata['allowed_actions']


@pytest.mark.django_db
def test_event_driven_notifications_workflow(phase2_test_env):
    """
    Phase 2: Verifies event-driven notifications dispatched on key events:
    - Sample advancing to QA_REVIEW notifies Approver
    - Retest spawn notifies Lab Manager
    - Unread count & mark read API endpoints
    """
    env = phase2_test_env
    client = APIClient()

    sample = Sample.objects.create(
        sample_code='DC-SMP-NOTIF-01',
        material_lot=env['lot'],
        current_facility=env['facility'],
        quantity_bricks=5,
        sampling_date=date(2026, 3, 1),
        sampled_by='DC Site Inspector',
        status=SampleStatus.TESTING,
    )

    # 1. Advance to QA_REVIEW -> Dispatches PENDING_APPROVAL notification
    client.force_authenticate(user=env['tech'])
    adv_res = client.post(f'/api/v1/samples/samples/{sample.id}/advance-status/', {'status': 'QA_REVIEW'}, format='json')
    assert adv_res.status_code == status.HTTP_200_OK

    # Approver checks notifications
    client.force_authenticate(user=env['approver'])
    notif_res = client.get('/api/v1/communications/notifications/')
    assert notif_res.status_code == status.HTTP_200_OK
    results = notif_res.json().get('results', notif_res.json())
    assert any(n['event_type'] == NotificationEventType.PENDING_APPROVAL for n in results)

    # Check unread count
    cnt_res = client.get('/api/v1/communications/notifications/unread-count/')
    assert cnt_res.status_code == status.HTTP_200_OK
    assert cnt_res.json()['unread_count'] >= 1

    # Mark as read
    notif_id = results[0]['id']
    read_res = client.post(f'/api/v1/communications/notifications/{notif_id}/read/')
    assert read_res.status_code == status.HTTP_200_OK

    # 2. Retest spawn notifies Lab Manager
    client.force_authenticate(user=env['qa'])
    ret_res = client.post(f'/api/v1/samples/samples/{sample.id}/retest/', {
        'reason': 'Confirmation test required due to slight furnace temperature fluctuation.'
    }, format='json')
    assert ret_res.status_code == status.HTTP_201_CREATED

    client.force_authenticate(user=env['manager'])
    mgr_notifs = client.get('/api/v1/communications/notifications/?unread=true')
    m_results = mgr_notifs.json().get('results', mgr_notifs.json())
    assert any(n['event_type'] == NotificationEventType.RETEST_SPAWNED for n in m_results)


@pytest.mark.django_db
def test_multi_lab_queue_api(phase2_test_env):
    """
    Phase 2: Multi-lab structure queue endpoint returns assigned instruments and pending work orders.
    """
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])

    lab = env['lab_phys']
    res = client.get(f'/api/v1/laboratory/labs/{lab.id}/queue/')
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data['laboratory']['code'] == 'KHD-PHYS'
    assert 'instruments' in data
    assert 'queued_assignments' in data
    assert data['queue_summary']['operational_instruments_count'] >= 1


@pytest.mark.django_db
def test_hardware_adapters_xrf_balance_and_ccs(phase2_test_env):
    """
    Phase 2 & 3 Hardware Integration Features:
    - XRF Spectrometer automated file ingestion
    - Digital balance serial feed
    - CCS machine load cell data pull
    """
    env = phase2_test_env
    client = APIClient()

    sample = Sample.objects.create(
        sample_code='DC-SMP-HW-01',
        material_lot=env['lot'],
        current_facility=env['facility'],
        quantity_bricks=5,
        sampling_date=date(2026, 3, 1),
        sampled_by='DC Site Inspector',
        status=SampleStatus.RECEIVED,
    )

    client.force_authenticate(user=env['manager'])
    sp_res = client.post(f'/api/v1/samples/samples/{sample.id}/prepare-specimens/', {'count': 3, 'geometry': 'Cylinder 50x50mm'}, format='json')
    specimens = sp_res.json()

    wo_res = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-HW-01',
        'laboratory': str(env['lab_chem'].id),
        'target_completion_date': '2026-03-10',
    }, format='json')
    wo_id = wo_res.json()['id']

    # 1. XRF Automated Ingestion
    xrf_method = TestMethod.objects.get(test_definition__code=TestCategory.CHEMICAL_ANALYSIS)
    xrf_inst = Instrument.objects.get(asset_tag='KHD-EQ-08')

    client.force_authenticate(user=env['manager'])
    assign1 = client.post('/api/v1/work-orders/assignments/', {
        'work_order': wo_id,
        'specimen': specimens[0]['id'],
        'test_method': str(xrf_method.id),
        'instrument': str(xrf_inst.id),
        'assigned_technician': str(env['tech'].id),
    }, format='json').json()

    client.force_authenticate(user=env['tech'])
    run1 = client.post('/api/v1/results/runs/', {
        'assignment': assign1['id'],
        'instrument': str(xrf_inst.id),
        'started_at': '2026-03-01T10:00:00Z',
    }, format='json').json()

    xrf_payload = {
        'oxides': {
            'SiO2': '96.24',
            'Al2O3': '0.38',
            'Fe2O3': '0.72',
            'TiO2': '0.12',
            'CaO': '2.10',
            'K2O_Na2O': '0.14',
        }
    }
    xrf_res = client.post(f'/api/v1/results/runs/{run1["id"]}/xrf-import/', xrf_payload, format='json')
    assert xrf_res.status_code == status.HTTP_201_CREATED
    results = xrf_res.json()
    assert len(results) == 6
    sio2_res = next(r for r in results if r['parameter_code'] == 'SiO2')
    assert Decimal(str(sio2_res['numeric_value'])) == Decimal('96.24')
    assert sio2_res['is_manual_entry'] is False

    # 2. Digital Balance Ingestion (ISO 5017 AP/BD)
    bal_inst = Instrument.objects.get(asset_tag='KHD-EQ-07')
    bd_method = TestMethod.objects.get(test_definition__code=TestCategory.BD)

    client.force_authenticate(user=env['manager'])
    wo_phys = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-HW-02',
        'laboratory': str(env['lab_phys'].id),
        'target_completion_date': '2026-03-10',
    }, format='json').json()

    assign2 = client.post('/api/v1/work-orders/assignments/', {
        'work_order': wo_phys['id'],
        'specimen': specimens[1]['id'],
        'test_method': str(bd_method.id),
        'instrument': str(bal_inst.id),
        'assigned_technician': str(env['tech'].id),
    }, format='json').json()

    client.force_authenticate(user=env['tech'])
    run2 = client.post('/api/v1/results/runs/', {
        'assignment': assign2['id'],
        'instrument': str(bal_inst.id),
        'started_at': '2026-03-01T11:00:00Z',
    }, format='json').json()

    bal_res = client.post(f'/api/v1/results/runs/{run2["id"]}/balance-feed/', {
        'dry_mass_g': '185.9',
        'soaked_mass_g': '205.8',
        'hydrostatic_mass_g': '105.8',
    }, format='json')
    assert bal_res.status_code == status.HTTP_201_CREATED
    bal_data = bal_res.json()
    assert len(bal_data) == 2  # BD and AP
    bd_item = next(r for r in bal_data if r['parameter_code'] == 'BD')
    assert Decimal(str(bd_item['numeric_value'])) == Decimal('1859')
    assert bd_item['is_manual_entry'] is False

    # 3. CCS Machine Load Cell Data Ingestion
    ccs_inst = Instrument.objects.get(asset_tag='KHD-EQ-13')
    ccs_method = TestMethod.objects.get(test_definition__code=TestCategory.CCS)

    client.force_authenticate(user=env['manager'])
    wo_mech = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-HW-03',
        'laboratory': str(env['lab_mech'].id),
        'target_completion_date': '2026-03-10',
    }, format='json').json()

    assign3 = client.post('/api/v1/work-orders/assignments/', {
        'work_order': wo_mech['id'],
        'specimen': specimens[2]['id'],
        'test_method': str(ccs_method.id),
        'instrument': str(ccs_inst.id),
        'assigned_technician': str(env['tech'].id),
    }, format='json').json()

    client.force_authenticate(user=env['tech'])
    run3 = client.post('/api/v1/results/runs/', {
        'assignment': assign3['id'],
        'instrument': str(ccs_inst.id),
        'started_at': '2026-03-01T12:00:00Z',
    }, format='json').json()

    # Peak load 125.0 kN on 2500 mm2 area -> 50.0 MPa
    ccs_res = client.post(f'/api/v1/results/runs/{run3["id"]}/ccs-machine/', {
        'peak_load_kn': '125.0',
        'area_mm2': '2500.0',
    }, format='json')
    assert ccs_res.status_code == status.HTTP_201_CREATED
    ccs_data = ccs_res.json()
    assert Decimal(str(ccs_data[0]['numeric_value'])) == Decimal('50.0')
    assert ccs_data[0]['is_manual_entry'] is False


@pytest.mark.django_db
def test_dashboard_turnaround_time_tat_metrics(phase2_test_env):
    """
    Phase 2: Verifies Turnaround Time (TAT) analytics in dashboard stats.
    """
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])

    res = client.get('/api/v1/laboratory/dashboard/stats/')
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert 'turnaround_time' in data
    tat = data['turnaround_time']
    assert 'average_tat_days' in tat
    assert 'sla_target_days' in tat
    assert 'sla_compliance_pct' in tat
