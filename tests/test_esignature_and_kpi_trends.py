from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from audit.models import AuditEvent
from quality.models import FinalDecisionOutcome
from reports.models import LaboratoryReport
from results.models import Result, VerificationStatus
from tests.test_qa_and_reporting import qa_lab_setup  # noqa: F401  (fixture)

PASSWORD = 'Password123!'  # set for the approver in the qa_lab_setup fixture


def _verified_result(setup):
    Result.objects.create(
        test_run=setup['test_run'], test_method=setup['ccs_method'],
        parameter_code='CCS', raw_input_text='108.4', numeric_value=Decimal('108.4'), unit='MPa',
        technician=setup['tech'], verification_status=VerificationStatus.VERIFIED,
    )


def _issue(client, setup, **extra):
    return client.post('/api/v1/reports/reports/issue/', {
        'sample_id': str(setup['sample'].id),
        'specification_set_id': str(setup['spec_set'].id),
        'outcome': FinalDecisionOutcome.ACCORDING_TO_SPEC,
        'decision_notes': 'Material conforms to DC-SPEC R-01 acceptance standards.',
        **extra,
    }, format='json')


@pytest.mark.django_db
def test_wrong_esignature_password_issues_nothing(qa_lab_setup):
    setup = qa_lab_setup
    _verified_result(setup)
    client = APIClient()
    client.force_authenticate(user=setup['approver'])
    res = _issue(client, setup, signature_password='wrong-password')
    assert res.status_code == 400 and 'E-signature failed' in res.json()['detail']
    assert not LaboratoryReport.objects.filter(sample=setup['sample']).exists()


@pytest.mark.django_db
def test_correct_esignature_is_recorded_in_audit_trail(qa_lab_setup):
    setup = qa_lab_setup
    _verified_result(setup)
    client = APIClient()
    client.force_authenticate(user=setup['approver'])
    res = _issue(client, setup, signature_password=PASSWORD)
    assert res.status_code == 201, res.content
    sig = AuditEvent.objects.get(entity_type='LaboratoryReport', entity_id=res.json()['id'],
                                 changes_json__has_key='e_signature')
    assert sig.actor == setup['approver']
    assert sig.changes_json['e_signature']['method'] == 'password re-authentication'
    assert 'APPROVED_SPEC' in sig.changes_json['e_signature']['meaning']


@pytest.mark.django_db
def test_esignature_optional_by_default_and_enforced_by_setting(qa_lab_setup, settings):
    setup = qa_lab_setup
    _verified_result(setup)
    client = APIClient()
    client.force_authenticate(user=setup['approver'])

    settings.LIMS_REQUIRE_ESIGNATURE = True
    res = _issue(client, setup)
    assert res.status_code == 400 and 'E-signature required' in res.json()['detail']

    settings.LIMS_REQUIRE_ESIGNATURE = False
    assert _issue(client, setup).status_code == 201  # existing API clients keep working


@pytest.mark.django_db
def test_dashboard_monthly_trends_and_no_fake_tat(qa_lab_setup):
    setup = qa_lab_setup
    client = APIClient()
    client.force_authenticate(user=setup['approver'])
    stats = client.get('/api/v1/laboratory/dashboard/stats/').json()
    assert stats['turnaround_time']['average_tat_days'] is None       # no certificate yet: no fake 5.0
    assert stats['turnaround_time']['sla_compliance_pct'] is None
    trends = stats['phase3_kpis']['monthly_trends']
    assert len(trends) == 6
    assert {'month', 'label', 'samples_registered', 'certificates_issued',
            'average_tat_days', 'decisions', 'rejected', 'rejection_rate_pct'} <= set(trends[-1])

    _verified_result(setup)
    assert _issue(client, setup, signature_password=PASSWORD).status_code == 201
    stats = client.get('/api/v1/laboratory/dashboard/stats/').json()
    this_month = stats['phase3_kpis']['monthly_trends'][-1]
    assert this_month['certificates_issued'] == 1
    assert this_month['average_tat_days'] is not None
    assert this_month['decisions'] == 1 and this_month['rejection_rate_pct'] == 0.0
    assert stats['turnaround_time']['average_tat_days'] is not None
