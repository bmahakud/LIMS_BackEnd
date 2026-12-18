"""
Work order fixes (2026-12-15):
1. Create Work Order dispatches only the chosen sample's specimens.
2. Assignments and work orders are marked done as tests run and results are recorded;
   one AP & BD calculation completes both the BD and the AP assignment.
"""
import pytest
import uuid
from datetime import date

from rest_framework import status
from rest_framework.test import APIClient

from samples.models import Sample, SampleStatus, SampleTestChecklist
from work_orders.models import AssignmentStatus, TestAssignment, WorkOrder, WorkOrderStatus
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (pytest fixture)


def _sample(env, code):
    return Sample.objects.create(
        sample_code=code,
        material_lot=env['lot'],
        current_facility=env['facility'],
        quantity_bricks=5,
        sampling_date=date(2026, 3, 1),
        sampled_by='DC Site Inspector',
        status=SampleStatus.RECEIVED,
    )


def _cut(client, sample, count=2):
    res = client.post(
        f'/api/v1/samples/samples/{sample.id}/prepare-specimens/',
        {'count': count, 'geometry': 'Standard Refractory Specimen'},
        format='json',
    )
    assert res.status_code in (200, 201), res.content
    return res.json()


def test_create_work_order_uses_only_the_chosen_samples_specimens(phase2_test_env):
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])

    chosen = _sample(env, 'DC-WO-FIX-A')
    other = _sample(env, 'DC-WO-FIX-B')
    _cut(client, chosen, 2)
    _cut(client, other, 3)

    res = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-FIX-ONLY-A',
        'sample': str(chosen.id),
        'laboratory': str(env['lab_phys'].id),
        'target_completion_date': '2026-03-10',
    }, format='json')
    assert res.status_code == status.HTTP_201_CREATED, res.content

    wo = WorkOrder.objects.get(order_number='WO-FIX-ONLY-A')
    parents = set(wo.assignments.values_list('specimen__parent_sample__sample_code', flat=True))
    assert parents == {'DC-WO-FIX-A'}
    assert wo.assignments.count() > 0
    # The other sample's specimens were not touched.
    assert not TestAssignment.objects.filter(specimen__parent_sample=other).exists()


def test_create_work_order_rejects_unknown_sample(phase2_test_env):
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    res = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-FIX-BAD',
        'sample': str(uuid.uuid4()),
        'laboratory': str(env['lab_phys'].id),
        'target_completion_date': '2026-03-10',
    }, format='json')
    assert res.status_code == status.HTTP_400_BAD_REQUEST
    assert not WorkOrder.objects.filter(order_number='WO-FIX-BAD').exists()


def test_create_work_order_without_sample_still_works(phase2_test_env):
    """Older API clients that don't send a sample keep working as before."""
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    _cut(client, _sample(env, 'DC-WO-FIX-C'), 2)
    res = client.post('/api/v1/work-orders/orders/', {
        'order_number': 'WO-FIX-NOSAMPLE',
        'laboratory': str(env['lab_phys'].id),
        'target_completion_date': '2026-03-10',
    }, format='json')
    assert res.status_code == status.HTTP_201_CREATED, res.content


def test_progress_tracking_and_ap_bd_completes_both_assignments(phase2_test_env):
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])

    sample = _sample(env, 'DC-WO-FIX-PROG')
    specimens = _cut(client, sample, 2)
    SampleTestChecklist.objects.create(sample=sample, tests_selected=['BD', 'AP', 'CCS'])

    res = client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(sample.id)}, format='json')
    assert res.status_code == status.HTTP_201_CREATED, res.content

    phys_wo = WorkOrder.objects.filter(laboratory=env['lab_phys'], assignments__specimen__parent_sample=sample).distinct().get()
    assert phys_wo.status == WorkOrderStatus.PLANNED
    codes = sorted(phys_wo.assignments.values_list('test_method__test_definition__code', flat=True))
    assert codes == ['AP', 'AP', 'BD', 'BD']

    tech = env['tech']
    client.force_authenticate(user=tech)

    def run_ap_bd(specimen_id):
        bd = phys_wo.assignments.get(specimen_id=specimen_id, test_method__test_definition__code='BD')
        run = client.post('/api/v1/results/runs/', {
            'assignment': str(bd.id),
            'instrument': str(bd.instrument_id),
            'started_at': '2026-03-02T10:00:00Z',
        }, format='json')
        assert run.status_code == status.HTTP_201_CREATED, run.content
        bd.refresh_from_db()
        assert bd.status == AssignmentStatus.RUNNING
        calc = client.post(f"/api/v1/results/runs/{run.json()['id']}/calculate/", {
            'formula': 'AP_BD',
            'inputs': {'dry_mass_g': '262.0', 'soaked_mass_g': '278.0', 'hydrostatic_mass_g': '178.0'},
        }, format='json')
        assert calc.status_code == status.HTTP_201_CREATED, calc.content
        return bd

    run_ap_bd(specimens[0]['id'])
    first = phys_wo.assignments.filter(specimen_id=specimens[0]['id'])
    assert set(first.values_list('status', flat=True)) == {AssignmentStatus.COMPLETED}  # BD and AP
    phys_wo.refresh_from_db()
    assert phys_wo.status == WorkOrderStatus.IN_PROGRESS  # second specimen still open

    run_ap_bd(specimens[1]['id'])
    phys_wo.refresh_from_db()
    assert phys_wo.status == WorkOrderStatus.COMPLETED
    assert all(a.completed_at for a in phys_wo.assignments.all())

    # The Mechanical lab's work order was not touched.
    mech_wo = WorkOrder.objects.filter(laboratory=env['lab_mech'], assignments__specimen__parent_sample=sample).distinct().get()
    assert mech_wo.status == WorkOrderStatus.PLANNED


def test_job_run_and_result_list_filters(phase2_test_env):
    """Results page filters: open jobs, by sample, by lab, mine; run/result lists by sample or run."""
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])

    s1 = _sample(env, 'DC-FILTER-1')
    s2 = _sample(env, 'DC-FILTER-2')
    sp1 = _cut(client, s1, 1)
    _cut(client, s2, 1)
    SampleTestChecklist.objects.create(sample=s1, tests_selected=['BD', 'AP', 'CCS'])
    SampleTestChecklist.objects.create(sample=s2, tests_selected=['BD', 'AP'])
    for s in (s1, s2):
        assert client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(s.id)}, format='json').status_code == 201

    def ids(path):
        res = client.get(path)
        assert res.status_code == 200, res.content
        body = res.json()
        return [row['id'] for row in (body['results'] if isinstance(body, dict) else body)]

    base = '/api/v1/work-orders/assignments/?limit=500'
    all_jobs = ids(base)
    assert len(ids(f'{base}&sample={s1.id}')) == 3          # BD, AP, CCS on 1 specimen
    assert len(ids(f'{base}&sample={s2.id}')) == 2
    assert len(ids(f"{base}&sample={s1.id}&laboratory={env['lab_phys'].id}")) == 2
    assert ids(f'{base}&sample=not-a-uuid') == []           # bad id: empty list, not an error
    assert len(ids(f'{base}&open=1')) == len(all_jobs)

    # New fields used by the page
    row = client.get(f'{base}&sample={s1.id}').json()['results'][0]
    assert row['sample_code'] == 'DC-FILTER-1' and row['laboratory_name'] and row['order_number']

    # Complete sample 1's BD (also closes AP), then check open / run / result filters
    client.force_authenticate(user=env['tech'])
    bd = TestAssignment.objects.get(specimen_id=sp1[0]['id'], test_method__test_definition__code='BD')
    run = client.post('/api/v1/results/runs/', {
        'assignment': str(bd.id), 'instrument': str(bd.instrument_id), 'started_at': '2026-03-02T10:00:00Z',
    }, format='json').json()
    client.post(f"/api/v1/results/runs/{run['id']}/calculate/", {
        'formula': 'AP_BD', 'inputs': {'dry_mass_g': '262.0', 'soaked_mass_g': '278.0', 'hydrostatic_mass_g': '178.0'},
    }, format='json')
    client.force_authenticate(user=env['manager'])
    assert len(ids(f'{base}&sample={s1.id}&open=1')) == 1    # only CCS left
    assert len(ids(f'{base}&sample={s1.id}')) == 3           # completed still listed without open=1

    assert ids(f'/api/v1/results/runs/?sample={s1.id}') == [run['id']]
    assert ids(f'/api/v1/results/runs/?sample={s2.id}') == []
    assert ids(f'/api/v1/results/runs/?open=1') == []        # its job is completed
    assert len(ids(f"/api/v1/results/entries/?test_run={run['id']}")) >= 2   # BD + AP
    assert ids(f'/api/v1/results/entries/?sample={s2.id}') == []

    # assigned_to=me: tech user vs manager
    client.force_authenticate(user=env['tech'])
    mine = ids(f'{base}&assigned_to=me')
    assert all(TestAssignment.objects.get(id=i).assigned_technician_id == env['tech'].id for i in mine)


def test_reentered_result_supersedes_previous_value_with_audit(phase2_test_env):
    """Re-running a test on the same specimen replaces the value in force and keeps the old one in history."""
    from results.models import Result, ResultRevision

    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    sample = _sample(env, 'DC-REENTRY-1')
    sp = _cut(client, sample, 1)
    SampleTestChecklist.objects.create(sample=sample, tests_selected=['BD', 'AP'])
    assert client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(sample.id)}, format='json').status_code == 201

    client.force_authenticate(user=env['tech'])
    bd = TestAssignment.objects.get(specimen_id=sp[0]['id'], test_method__test_definition__code='BD')

    def run_and_calc(m1):
        run = client.post('/api/v1/results/runs/', {
            'assignment': str(bd.id), 'instrument': str(bd.instrument_id), 'started_at': '2026-03-02T10:00:00Z',
        }, format='json')
        assert run.status_code == 201, run.content          # a completed job can be re-run
        calc = client.post(f"/api/v1/results/runs/{run.json()['id']}/calculate/", {
            'formula': 'AP_BD', 'inputs': {'dry_mass_g': m1, 'soaked_mass_g': '278.0', 'hydrostatic_mass_g': '178.0'},
        }, format='json')
        assert calc.status_code == 201, calc.content

    run_and_calc('250.0')   # wrong entry
    run_and_calc('262.0')   # correction

    bd_results = Result.objects.filter(test_run__assignment__specimen_id=sp[0]['id'], parameter_code__iexact='BD')
    assert bd_results.count() == 2                                  # nothing deleted
    latest = bd_results.get(is_latest=True)
    assert latest.numeric_value == 2620 and latest.revision_number == 2
    old = bd_results.get(is_latest=False)
    assert old.numeric_value == 2500
    rev = ResultRevision.objects.get(result=latest)
    assert rev.previous_numeric_value == 2500 and rev.changed_by == env['tech']
    # AP was superseded the same way, so exactly one AP value is in force.
    assert Result.objects.filter(test_run__assignment__specimen_id=sp[0]['id'], parameter_code__iexact='AP', is_latest=True).count() == 1


@pytest.mark.django_db
def test_spec_evaluation_never_borrows_another_oxides_limit(phase2_test_env):
    """Each oxide is judged only against its own limit; oxides without a limit are not evaluated."""
    from quality.models import QAReview
    from quality.services import SpecificationService
    from test_catalogue.models import SpecificationLimit, SpecificationSet

    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    sample = _sample(env, 'DC-SPECMATCH-1')          # Silica SLC (BFS) lot
    sp = _cut(client, sample, 1)
    SampleTestChecklist.objects.create(sample=sample, tests_selected=['CHEMICAL_ANALYSIS'])
    assert client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(sample.id)}, format='json').status_code == 201

    client.force_authenticate(user=env['tech'])
    chem = TestAssignment.objects.get(specimen_id=sp[0]['id'], test_method__test_definition__code='CHEMICAL_ANALYSIS')
    run = client.post('/api/v1/results/runs/', {
        'assignment': str(chem.id), 'instrument': str(chem.instrument_id), 'started_at': '2026-03-02T10:00:00Z',
    }, format='json')
    assert run.status_code == 201, run.content
    xrf = client.post(f"/api/v1/results/runs/{run.json()['id']}/xrf-import/", {
        'oxides': {'SiO2': 96.0, 'Al2O3': 0.32, 'CaO': 2.4, 'MgO': 0.05},
    }, format='json')
    assert xrf.status_code == 201, xrf.content

    silica = SpecificationSet.objects.get(code='DCTS-SILICA-SLC-BFS')
    al_limit = SpecificationLimit.objects.get(specification_set=silica, parameter_code='Al2O3')

    # A wrong evaluation left over from before the fix (MgO judged against the Al2O3 limit).
    from results.models import Result
    mgo = Result.objects.get(test_run__assignment=chem, parameter_code='MgO', is_latest=True)
    QAReview.objects.create(result=mgo, specification_limit=al_limit, evaluation_status='PASS')

    SpecificationService.evaluate_sample(sample, silica)

    reviews = {r.result.parameter_code: r.specification_limit.parameter_code
               for r in QAReview.objects.filter(result__test_run__assignment=chem)}
    assert reviews == {'SiO2': 'SiO2', 'Al2O3': 'Al2O3', 'CaO': 'CaO'}   # MgO has no silica limit
    statuses = {r.result.parameter_code: r.evaluation_status
                for r in QAReview.objects.filter(result__test_run__assignment=chem)}
    assert statuses == {'SiO2': 'PASS', 'Al2O3': 'PASS', 'CaO': 'PASS'}

    # A specification set written for another material applies nothing to this sample.
    ha70 = SpecificationSet.objects.get(code='DCTS-HA-70-CHECKER')
    assert SpecificationService.evaluate_sample(sample, ha70) == []


def test_sample_status_follows_testing_and_notifies_pending_approval(phase2_test_env):
    """PREPARATION -> TESTING when the first run starts; -> QA_REVIEW (with a 'pending approval'
    notification) once no job is open; a new run sends it back to TESTING."""
    from communications.models import Notification, NotificationEventType

    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    sample = _sample(env, 'DC-WO-FIX-STATUS')
    specimens = _cut(client, sample, 1)
    SampleTestChecklist.objects.create(sample=sample, tests_selected=['BD', 'AP'])
    res = client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(sample.id)}, format='json')
    assert res.status_code == status.HTTP_201_CREATED, res.content
    sample.refresh_from_db()
    assert sample.status == SampleStatus.PREPARATION

    client.force_authenticate(user=env['tech'])
    bd = TestAssignment.objects.get(specimen_id=specimens[0]['id'], test_method__test_definition__code='BD')

    def start_run():
        r = client.post('/api/v1/results/runs/', {
            'assignment': str(bd.id), 'instrument': str(bd.instrument_id), 'started_at': '2026-03-02T10:00:00Z',
        }, format='json')
        assert r.status_code == status.HTTP_201_CREATED, r.content
        return r.json()['id']

    run_id = start_run()
    sample.refresh_from_db()
    assert sample.status == SampleStatus.TESTING

    calc = client.post(f'/api/v1/results/runs/{run_id}/calculate/', {
        'formula': 'AP_BD',
        'inputs': {'dry_mass_g': '262.0', 'soaked_mass_g': '278.0', 'hydrostatic_mass_g': '178.0'},
    }, format='json')
    assert calc.status_code == status.HTTP_201_CREATED, calc.content
    sample.refresh_from_db()
    assert sample.status == SampleStatus.QA_REVIEW
    assert Notification.objects.filter(sample=sample, event_type=NotificationEventType.PENDING_APPROVAL).exists()

    start_run()  # a re-run reopens testing
    sample.refresh_from_db()
    assert sample.status == SampleStatus.TESTING
