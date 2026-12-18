"""Instrument Bridge endpoints: a lab-PC program sends a machine's readings with its key."""
import pytest
from rest_framework import status
from rest_framework.test import APIClient

from laboratory.models import InstrumentBridgeKey
from results.bridge_views import hash_key
from results.models import Result
from samples.models import SampleTestChecklist
from work_orders.models import AssignmentStatus, TestAssignment
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (pytest fixture)
from tests.test_work_order_fixes import _cut, _sample

RAW_KEY = 'lims_bk_test-key-for-balance'


@pytest.fixture
def bridge_setup(phase2_test_env):
    env = phase2_test_env
    client = APIClient()
    client.force_authenticate(user=env['manager'])
    sample = _sample(env, 'DC-BRIDGE-01')
    specimens = _cut(client, sample, 1)
    SampleTestChecklist.objects.create(sample=sample, tests_selected=['BD', 'AP'])
    res = client.post('/api/v1/work-orders/orders/auto-dispatch/', {'sample_id': str(sample.id)}, format='json')
    assert res.status_code == status.HTTP_201_CREATED, res.content
    bd = TestAssignment.objects.get(specimen_id=specimens[0]['id'], test_method__test_definition__code='BD')
    InstrumentBridgeKey.objects.create(instrument=bd.instrument, name='Balance PC',
                                       key_prefix=RAW_KEY[:16], key_hash=hash_key(RAW_KEY))
    return env, sample, specimens[0], bd


def _start_run(env, bd):
    c = APIClient()
    c.force_authenticate(user=env['tech'])
    r = c.post('/api/v1/results/runs/', {'assignment': str(bd.id), 'instrument': str(bd.instrument_id),
                                         'started_at': '2026-03-02T10:00:00Z'}, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    return r.json()['id']


BALANCE = {'kind': 'balance', 'data': {'dry_mass_g': '262.0', 'soaked_mass_g': '278.0', 'hydrostatic_mass_g': '178.0'}}


def test_bridge_rejects_missing_or_wrong_key(bridge_setup):
    c = APIClient()
    assert c.post('/api/v1/results/bridge/ingest/', BALANCE, format='json').status_code == 401
    c.credentials(HTTP_X_BRIDGE_KEY='lims_bk_wrong')
    assert c.post('/api/v1/results/bridge/ingest/', BALANCE, format='json').status_code == 401
    assert c.get('/api/v1/results/bridge/status/').status_code == 401


def test_bridge_needs_a_running_test(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    c = APIClient()
    c.credentials(HTTP_X_BRIDGE_KEY=RAW_KEY)
    st = c.get('/api/v1/results/bridge/status/').json()
    assert st['ready'] is False
    r = c.post('/api/v1/results/bridge/ingest/', BALANCE, format='json')
    assert r.status_code == status.HTTP_409_CONFLICT
    assert 'No test is running' in r.json()['detail']


def test_bridge_balance_reading_goes_into_the_open_run(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    c = APIClient()
    c.credentials(HTTP_X_BRIDGE_KEY=RAW_KEY)

    st = c.get('/api/v1/results/bridge/status/').json()
    assert st['ready'] is True and st['run']['run_id'] == run_id
    assert st['run']['specimen_code'] == specimen['specimen_code']

    # Wrong specimen code: refused, nothing saved.
    wrong = c.post('/api/v1/results/bridge/ingest/', {**BALANCE, 'specimen_code': 'NOPE-SP09'}, format='json')
    assert wrong.status_code == status.HTTP_409_CONFLICT

    r = c.post('/api/v1/results/bridge/ingest/', {**BALANCE, 'specimen_code': specimen['specimen_code']}, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    saved = Result.objects.filter(test_run_id=run_id)
    assert set(saved.values_list('parameter_code', flat=True)) == {'BD', 'AP'}
    assert all(x.technician_id == env['tech'].id for x in saved)  # recorded under the run's technician
    bd.refresh_from_db()
    assert bd.status == AssignmentStatus.COMPLETED
    assert InstrumentBridgeKey.objects.get(key_prefix=RAW_KEY[:16]).last_used_at is not None

    # The job is done, so a second reading has no open run.
    again = c.post('/api/v1/results/bridge/ingest/', BALANCE, format='json')
    assert again.status_code == status.HTTP_409_CONFLICT


def test_bridge_rejects_bad_payload_and_revoked_key(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    _start_run(env, bd)
    c = APIClient()
    c.credentials(HTTP_X_BRIDGE_KEY=RAW_KEY)
    bad = c.post('/api/v1/results/bridge/ingest/', {'kind': 'balance', 'data': {'dry_mass_g': 'abc'}}, format='json')
    assert bad.status_code == status.HTTP_400_BAD_REQUEST
    assert c.post('/api/v1/results/bridge/ingest/', {'kind': 'laser', 'data': {}}, format='json').status_code == 400
    InstrumentBridgeKey.objects.update(is_active=False)
    assert c.post('/api/v1/results/bridge/ingest/', BALANCE, format='json').status_code == 401
