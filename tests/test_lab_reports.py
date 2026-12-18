"""
Phase 2 "Per-lab reports + consolidation" and "manual add-on with reason".
Runs the real P004934 Phase 1 UAT flow (Physical + Chemical labs), then checks the
per-lab and consolidated sample reports built from those results.
"""
import pytest
from rest_framework.test import APIClient

from samples.models import Sample, SampleTestChecklist
from tests.test_phase1_dcrs_uat import (  # noqa: F401  (fixture + full flow)
    khordha_p004934_env,
    test_full_p004934_phase1_uat_end_to_end as run_p004934_uat,
)


@pytest.mark.django_db
def test_per_lab_and_consolidated_reports(khordha_p004934_env):
    env = khordha_p004934_env
    run_p004934_uat(env)

    sample = (
        Sample.objects.filter(specimens__assignments__isnull=False)
        .distinct()
        .order_by('created_at')
        .first()
    )
    assert sample is not None

    client = APIClient()
    client.force_authenticate(user=env['manager'])
    res = client.get(f'/api/v1/samples/samples/{sample.id}/lab-reports/')
    assert res.status_code == 200, res.content
    data = res.json()

    labs = {l['laboratory_code']: l for l in data['laboratories']}
    assert len(labs) >= 2, labs.keys()           # Physical and Chemical each get their own report
    for lab in labs.values():
        assert lab['results_count'] == len(lab['results']) > 0
        assert lab['work_orders']
    consolidated = data['consolidated']
    assert consolidated['laboratories_count'] == len(labs)
    assert consolidated['results_count'] == sum(l['results_count'] for l in labs.values())
    assert data['sample']['sample_code'] == sample.sample_code

    # One lab's PDF and the consolidated PDF
    first_lab_id = data['laboratories'][0]['laboratory_id']
    pdf = client.get(f'/api/v1/samples/samples/{sample.id}/lab-reports/pdf/?laboratory={first_lab_id}')
    assert pdf.status_code == 200 and pdf['Content-Type'] == 'application/pdf'
    assert pdf.content[:4] == b'%PDF'
    pdf_all = client.get(f'/api/v1/samples/samples/{sample.id}/lab-reports/pdf/')
    assert pdf_all.status_code == 200 and pdf_all.content[:4] == b'%PDF'


@pytest.mark.django_db
def test_lab_reports_require_facility_access(khordha_p004934_env):
    env = khordha_p004934_env
    run_p004934_uat(env)
    sample = Sample.objects.order_by('created_at').first()
    assert APIClient().get(f'/api/v1/samples/samples/{sample.id}/lab-reports/').status_code in (401, 403)


@pytest.mark.django_db
def test_checklist_add_on_requires_reason(khordha_p004934_env):
    env = khordha_p004934_env
    run_p004934_uat(env)
    sample = Sample.objects.order_by('created_at').first()
    SampleTestChecklist.objects.filter(sample=sample).delete()

    client = APIClient()
    client.force_authenticate(user=env['manager'])
    url = f'/api/v1/samples/samples/{sample.id}/checklist/'

    # Old-style payload (no add-on fields) still works exactly as before
    ok = client.post(url, {'tests_selected': ['BD', 'AP']}, format='json')
    assert ok.status_code == 201, ok.content
    SampleTestChecklist.objects.filter(sample=sample).delete()

    missing = client.post(url, {
        'tests_selected': ['BD', 'AP', 'RUL'], 'preset_key': 'STANDARD_R01', 'additional_tests': ['RUL'],
    }, format='json')
    assert missing.status_code == 400 and 'additional_tests_reason' in missing.json()

    saved = client.post(url, {
        'tests_selected': ['BD', 'AP', 'RUL'], 'preset_key': 'STANDARD_R01', 'additional_tests': ['RUL'],
        'additional_tests_reason': 'Client requested RUL confirmation',
    }, format='json')
    assert saved.status_code == 201, saved.content
    body = saved.json()
    assert body['additional_tests'] == ['RUL'] and body['preset_key'] == 'STANDARD_R01'
