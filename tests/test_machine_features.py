"""Machines from DC's instrument list: repaired adapters, sieve, wet chemistry, caliper, CCS curve, timers, maintenance."""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from communications.models import Notification, NotificationEventType
from laboratory.models import EquipmentTimer, TimerStatus
from laboratory.timers import fire_due_timers
from results.models import Measurement, Result
from results.services import CalculationRegistry
from tests.test_instrument_bridge import RAW_KEY, _start_run, bridge_setup  # noqa: F401  (pytest fixture)
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401

INGEST = '/api/v1/results/bridge/ingest/'


def _bridge():
    c = APIClient()
    c.credentials(HTTP_X_BRIDGE_KEY=RAW_KEY)
    return c


def _as(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


# ---- the three adapters that could never save before ------------------------------------------

@pytest.mark.parametrize('kind,data,codes', [
    ('thermal', {'readings': [{'temp_c': 400, 'k_w_mk': 1.45}, {'temp_c': 800, 'k_w_mk': 1.61}]}, {'TC_400C', 'TC_800C'}),
    ('rul_creep', {'t05_c': 1560, 't2_c': 1610, 'creep_pct': 0.15}, {'RUL_T0.5', 'RUL_T2', 'CREEP'}),
    ('dilatometer', {'max_temp_c': 1000, 'linear_expansion_pct': 0.62}, {'THERMAL_EXPANSION'}),
])
def test_thermal_rul_and_dilatometer_readings_are_saved(bridge_setup, kind, data, codes):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    r = _bridge().post(INGEST, {'kind': kind, 'data': data}, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    saved = Result.objects.filter(test_run_id=run_id)
    assert set(saved.values_list('parameter_code', flat=True)) == codes
    assert not saved.filter(is_manual_entry=True).exists()
    assert Measurement.objects.filter(test_run_id=run_id).exclude(instrument_raw_payload={}).exists()


# ---- sieve and wet chemistry --------------------------------------------------------------------

def test_sieve_percentages(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    tech = _as(env['tech'])
    url = f'/api/v1/results/runs/{run_id}/calculate/'
    body = {'formula': 'SIEVE', 'inputs': {'total_feed_g': '500', 'pan_g': '50',
            'sieves': [{'mesh': '3 mm', 'retained_g': '100'}, {'mesh': '1 mm', 'retained_g': '350'}]}}
    r = tech.post(url, body, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    got = {x['parameter_code']: x['raw_input_text'] for x in r.json()}
    assert got == {'GS_3MM': '20.0', 'GS_1MM': '70.0', 'GS_PAN': '10.0'}


def test_sieve_refuses_impossible_weights(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    r = _as(env['tech']).post(f'/api/v1/results/runs/{run_id}/calculate/', {'formula': 'SIEVE', 'inputs': {
        'total_feed_g': '100', 'sieves': [{'mesh': '1 mm', 'retained_g': '150'}]}}, format='json')
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert not Result.objects.filter(test_run_id=run_id).exists()


def test_wet_chemistry_formulas():
    pct, _ = CalculationRegistry.calculate_wet_chemistry(
        {'method': 'GRAVIMETRIC', 'sample_mass_g': '1.0000', 'residue_mass_g': '0.9612', 'blank_mass_g': '0.0012'})
    assert str(pct) == '96.00'
    # 12.5 mL x 2.0 mg/mL = 25 mg of 0.5 g sample, half the solution titrated -> 10 %
    pct, _ = CalculationRegistry.calculate_wet_chemistry(
        {'method': 'TITRATION', 'sample_mass_g': '0.5', 'titre_ml': '12.6', 'blank_ml': '0.1',
         'titre_factor_mg_per_ml': '2.0', 'aliquot_fraction': '0.5'})
    assert str(pct) == '10.00'
    with pytest.raises(ValueError):
        CalculationRegistry.calculate_wet_chemistry({'method': 'GRAVIMETRIC', 'sample_mass_g': '1', 'residue_mass_g': '2'})


def test_wet_chemistry_saves_the_analyte(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    r = _as(env['tech']).post(f'/api/v1/results/runs/{run_id}/calculate/', {'formula': 'WET_CHEM', 'inputs': {
        'analyte': 'SiO2', 'method': 'GRAVIMETRIC', 'sample_mass_g': '1.0', 'residue_mass_g': '0.95'}}, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    assert r.json()[0]['parameter_code'] == 'SiO2' and r.json()[0]['raw_input_text'] == '95.00'


# ---- caliper and CCS curve ----------------------------------------------------------------------

def test_caliper_first_length_is_l0_second_gives_plc(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    b = _bridge()
    first = b.post(INGEST, {'kind': 'caliper', 'data': {'length_mm': '50.00'}}, format='json')
    assert first.status_code == status.HTTP_201_CREATED and first.json()['results'] == []
    assert not Result.objects.filter(test_run_id=run_id).exists()   # job stays open during firing
    second = b.post(INGEST, {'kind': 'caliper', 'data': {'length_mm': '50.10'}}, format='json')
    assert second.status_code == status.HTTP_201_CREATED, second.content
    plc = Result.objects.get(test_run_id=run_id)
    assert plc.parameter_code == 'PLC' and str(plc.numeric_value) == '0.2000'
    sources = set(Measurement.objects.filter(test_run_id=run_id).values_list('instrument_raw_payload__source', flat=True))
    assert sources == {'CALIPER'}


def test_ccs_curve_is_stored_and_served(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    points = [[i / 100, min(i, 700 - i) * 0.1] for i in range(700)]  # rises to a peak, then breaks
    curve = {'x_label': 'Strain (%)', 'y_label': 'Stress (MPa)', 'points': points}
    r = _bridge().post(INGEST, {'kind': 'ccs', 'data': {'peak_load_kn': '87.5', 'area_mm2': '2500', 'curve': curve}},
                       format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    got = _as(env['tech']).get(f'/api/v1/results/runs/{run_id}/curve/').json()
    assert got['y_label'] == 'Stress (MPa)' and len(got['points']) <= 600
    assert got['peak'][1] == pytest.approx(35.0)   # the peak point survives thinning


def test_bad_ccs_curve_saves_nothing(bridge_setup):
    env, sample, specimen, bd = bridge_setup
    run_id = _start_run(env, bd)
    r = _bridge().post(INGEST, {'kind': 'ccs', 'data': {'peak_load_kn': '87.5', 'area_mm2': '2500',
                                                      'curve': {'points': [['a', 'b']]}}}, format='json')
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert not Result.objects.filter(test_run_id=run_id).exists()
    assert _as(env['tech']).get(f'/api/v1/results/runs/{run_id}/curve/').status_code == 404


# ---- timers -------------------------------------------------------------------------------------

TIMERS = '/api/v1/laboratory/timers/'


def _oven(env):
    return env['lab_phys'].instruments.filter(is_operational=True).first()


def test_timer_alerts_once_when_time_is_reached(phase2_test_env):
    env = phase2_test_env
    tech = _as(env['tech'])
    start = (timezone.now() - timedelta(minutes=30)).isoformat()
    r = tech.post(TIMERS, {'instrument': str(_oven(env).id), 'purpose': 'DRYING', 'duration_minutes': 180,
                           'started_at': start, 'label': 'Tray 3', 'set_temperature_c': 110}, format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    timer = EquipmentTimer.objects.get(id=r.json()['id'])
    assert timer.ends_at - timer.started_at == timedelta(minutes=180)

    assert fire_due_timers() == 0                       # not yet
    later = timer.ends_at + timedelta(seconds=1)
    assert fire_due_timers(now=later) == 1
    assert fire_due_timers(now=later) == 0              # only once
    note = Notification.objects.get(recipient=env['tech'], event_type=NotificationEventType.TIMER_FINISHED)
    assert 'Drying time reached' in note.title
    timer.refresh_from_db()
    assert timer.status == TimerStatus.FINISHED


def test_alert_check_runs_when_the_bell_asks(phase2_test_env):
    env = phase2_test_env
    EquipmentTimer.objects.create(instrument=_oven(env), purpose='MIXING', duration_minutes=5,
                                  started_at=timezone.now() - timedelta(minutes=10),
                                  ends_at=timezone.now() - timedelta(minutes=5), started_by=env['tech'])
    count = _as(env['tech']).get('/api/v1/communications/notifications/unread-count/').json()['unread_count']
    assert count >= 1
    assert Notification.objects.filter(recipient=env['tech'], event_type='TIMER_FINISHED').count() == 1


def test_timer_stop_rules_and_roles(phase2_test_env):
    env = phase2_test_env
    tech = _as(env['tech'])
    t = tech.post(TIMERS, {'instrument': str(_oven(env).id), 'purpose': 'FIRING', 'duration_minutes': 600},
                  format='json').json()
    early = tech.post(f"{TIMERS}{t['id']}/stop/", {}, format='json')
    assert early.status_code == status.HTTP_400_BAD_REQUEST          # early needs a reason
    ok = tech.post(f"{TIMERS}{t['id']}/stop/", {'notes': 'Furnace tripped'}, format='json')
    assert ok.status_code == 200 and ok.json()['status'] == 'STOPPED'
    assert fire_due_timers(now=timezone.now() + timedelta(days=1)) == 0   # stopped timers never alert
    # QA does not run ovens; a future load time is refused.
    assert _as(env['qa']).post(TIMERS, {'instrument': str(_oven(env).id), 'duration_minutes': 60},
                               format='json').status_code == 403
    future = (timezone.now() + timedelta(hours=1)).isoformat()
    assert tech.post(TIMERS, {'instrument': str(_oven(env).id), 'duration_minutes': 60, 'started_at': future},
                     format='json').status_code == 400
    assert tech.delete(f"{TIMERS}{t['id']}/").status_code in (403, 405)   # never deleted


# ---- maintenance --------------------------------------------------------------------------------

def test_maintenance_log(phase2_test_env):
    env = phase2_test_env
    inst = _oven(env)
    mgr = _as(env['manager'])
    url = '/api/v1/laboratory/maintenance/'
    today = timezone.localdate()
    r = mgr.post(url, {'instrument': str(inst.id), 'maintenance_type': 'PREVENTIVE', 'performed_on': str(today),
                       'description': 'Heating elements checked', 'next_due': str(today + timedelta(days=90))},
                 format='json')
    assert r.status_code == status.HTTP_201_CREATED, r.content
    assert mgr.post(url, {'instrument': str(inst.id), 'performed_on': str(today + timedelta(days=1)),
                          'description': 'x'}, format='json').status_code == 400
    listed = mgr.get(f'{url}?instrument={inst.id}').json()
    rows = listed['results'] if isinstance(listed, dict) else listed
    assert len(rows) == 1 and rows[0]['type_label'] == 'Preventive maintenance'
    assert mgr.delete(f"{url}{r.json()['id']}/").status_code in (403, 405)
    assert _as(env['qa']).post(url, {'instrument': str(inst.id), 'performed_on': str(today),
                                     'description': 'x'}, format='json').status_code == 403
