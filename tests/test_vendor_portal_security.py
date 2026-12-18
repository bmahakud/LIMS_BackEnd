"""Vendor portal sign-in, token-protected vendor endpoints, vendor/staff notifications, certificate withdrawal."""
from decimal import Decimal

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from communications.models import Notification, NotificationEventType
from projects.models import VendorNotification
from quality.models import FinalDecisionOutcome
from reports.models import ReportStatus
from reports.services import ReportingService
from results.models import Result, VerificationStatus
from tests.test_qa_and_reporting import qa_lab_setup  # noqa: F401  (fixture)

BASE = '/api/v1/projects/vendors'


def _issue(setup):
    Result.objects.create(
        test_run=setup['test_run'], test_method=setup['ccs_method'], parameter_code='CCS', raw_input_text='108.4',
        numeric_value=Decimal('108.4'), unit='MPa', technician=setup['tech'],
        verification_status=VerificationStatus.VERIFIED,
    )
    return ReportingService.issue_laboratory_report(
        sample=setup['sample'], approver=setup['approver'], outcome=FinalDecisionOutcome.ACCORDING_TO_SPEC,
        decision_notes='Conforms to the acceptance specification.', specification_set=setup['spec_set'],
    )


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
def test_vendor_login_requires_password_and_token_protects_endpoints(qa_lab_setup):
    vendor = qa_lab_setup['sample'].material_lot.vendor
    c = APIClient()

    # No password set yet -> clear message, no access
    r = c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'whatever123'}, format='json')
    assert r.status_code == 403

    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()

    assert c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'wrong-pass'}, format='json').status_code == 401
    r = c.post(f'{BASE}/portal-login/', {'login': 'vend-rhi', 'password': 'Kiln-Secret-42'}, format='json')
    assert r.status_code == 200
    token = r.data['token']

    # Without the token the vendor endpoints are closed, even with the vendor id
    assert c.get(f'{BASE}/{vendor.id}/shipments/').status_code in (401, 403)
    assert c.get(f'{BASE}/portal-lookup/?code=VEND-RHI').status_code in (401, 403)
    # With the token they work
    assert c.get(f'{BASE}/{vendor.id}/shipments/', HTTP_X_VENDOR_TOKEN=token).status_code == 200
    assert c.get(f'{BASE}/portal-lookup/', HTTP_X_VENDOR_TOKEN=token).data['vendor_code'] == 'VEND-RHI'
    # A forged token is refused
    assert c.get(f'{BASE}/{vendor.id}/shipments/', HTTP_X_VENDOR_TOKEN=token + 'x').status_code in (401, 403)


@pytest.mark.django_db
def test_vendor_login_locks_after_repeated_failures(qa_lab_setup):
    vendor = qa_lab_setup['sample'].material_lot.vendor
    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()
    c = APIClient()
    for _ in range(5):
        c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'bad-guess-1'}, format='json')
    r = c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'Kiln-Secret-42'}, format='json')
    assert r.status_code == 429


@pytest.mark.django_db
def test_vendor_certificate_download_and_withdrawal(qa_lab_setup):
    setup = qa_lab_setup
    vendor = setup['sample'].material_lot.vendor
    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()
    report = _issue(setup)
    assert VendorNotification.objects.filter(vendor=vendor, title__startswith='Certificate released').exists()

    c = APIClient()
    token = c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'Kiln-Secret-42'}, format='json').data['token']
    r = c.get(f'{BASE}/{vendor.id}/certificate/{report.id}/?token={token}')
    assert r.status_code == 200 and r.content.startswith(b'%PDF')

    # Withdrawal needs a reason
    with pytest.raises(Exception):
        ReportingService.withdraw_laboratory_report(report, setup['approver'], 'short')
    ReportingService.withdraw_laboratory_report(report, setup['approver'], 'Issued against the wrong specification set.')
    report.refresh_from_db()
    assert report.status == ReportStatus.WITHDRAWN and report.sha256_hash  # sealed record kept

    # Vendor can no longer download it, and was told
    assert c.get(f'{BASE}/{vendor.id}/certificate/{report.id}/?token={token}').status_code == 404
    assert VendorNotification.objects.filter(vendor=vendor, title__startswith='Certificate withdrawn').exists()
    notes = c.get(f'{BASE}/{vendor.id}/notifications/', HTTP_X_VENDOR_TOKEN=token).data
    assert notes['unread_count'] >= 2
    # Staff alerted too
    assert Notification.objects.filter(event_type=NotificationEventType.CERTIFICATE_WITHDRAWN).exists()
    # Cannot withdraw twice, cannot re-issue on the same sample
    with pytest.raises(Exception):
        ReportingService.withdraw_laboratory_report(report, setup['approver'], 'Second attempt should fail.')


@pytest.mark.django_db
def test_withdraw_endpoint_requires_esignature_and_role(qa_lab_setup):
    setup = qa_lab_setup
    report = _issue(setup)
    url = f'/api/v1/reports/reports/{report.id}/withdraw/'

    c = APIClient()
    c.force_authenticate(setup['approver'])
    assert c.post(url, {'reason': 'Wrong specification set used.'}, format='json').status_code == 400
    assert c.post(url, {'reason': 'Wrong specification set used.', 'signature_password': 'nope'}, format='json').status_code == 400
    r = c.post(url, {'reason': 'Wrong specification set used.', 'signature_password': 'Password123!'}, format='json')
    assert r.status_code == 200 and r.data['status'] == 'WITHDRAWN'

    t = APIClient()
    t.force_authenticate(setup['tech'])
    assert t.post(url, {'reason': 'Technician should not withdraw.', 'signature_password': 'Password123!'},
                  format='json').status_code in (400, 403, 404)


@pytest.mark.django_db
def test_self_registration_alerts_admin_and_stores_password(db):
    from accounts.models import Role, RoleType, User, OrganizationMembership
    from organizations.models import Organization, OrganizationType
    org = Organization.objects.create(name='DC', org_type=OrganizationType.DANIELI_CORUS, country='IN')
    role, _ = Role.objects.get_or_create(role_type=RoleType.SUPER_ADMIN, defaults={'name': 'Super Admin'})
    admin = User.objects.create_user(email='boss@dc.com', password='Password123!', first_name='A', last_name='B')
    OrganizationMembership.objects.create(user=admin, organization=org, role=role, is_primary=True)

    c = APIClient()
    r = c.post(f'{BASE}/self-register/', {
        'company_name': 'Kiln Works', 'vendor_code': 'KW-01', 'plant_location': 'Odisha',
        'contact_person': 'R', 'contact_email': 'qa@kiln.example', 'contact_phone': '1',
        'portal_password': 'Kiln-Secret-42',
    }, format='json')
    assert r.status_code == 201
    assert Notification.objects.filter(recipient=admin, event_type=NotificationEventType.VENDOR_REGISTERED).exists()
    from projects.models import Vendor
    assert Vendor.objects.get(vendor_code='KW-01').check_portal_password('Kiln-Secret-42')


def _staff(org_facility_role, email):
    from accounts.models import Role, User, OrganizationMembership
    org, facility, role_type = org_facility_role
    role, _ = Role.objects.get_or_create(role_type=role_type, defaults={'name': role_type})
    u = User.objects.create_user(email=email, password='Password123!', first_name='S', last_name='T')
    OrganizationMembership.objects.create(user=u, organization=org, facility=facility, role=role, is_primary=True)
    return u


@pytest.mark.django_db
def test_only_senior_staff_reset_and_vendor_must_change_temp_password(qa_lab_setup):
    from accounts.models import RoleType
    from audit.models import AuditEvent
    setup = qa_lab_setup
    vendor = setup['sample'].material_lot.vendor
    clerk = _staff((setup['org'], setup['facility'], RoleType.SAMPLE_CLERK), 'clerk@dc.com')
    admin = _staff((setup['org'], setup['facility'], RoleType.SUPER_ADMIN), 'admin@dc.com')
    url = f'{BASE}/{vendor.id}/set-portal-password/'

    c = APIClient()
    c.force_authenticate(clerk)
    assert c.post(url, {'password': 'Temp-Pass-1'}, format='json').status_code == 403

    c.force_authenticate(admin)
    assert c.post(url, {'password': 'short1'}, format='json').status_code == 400          # too short
    assert c.post(url, {'password': 'lettersonly'}, format='json').status_code == 400     # no digit
    assert c.post(url, {'password': 'xVEND-RHI99'}, format='json').status_code == 400     # contains code
    assert c.post(url, {'password': 'Temp-Pass-1'}, format='json').status_code == 200
    assert AuditEvent.objects.filter(entity_type='Vendor', entity_id=str(vendor.id), actor=admin).exists()
    vendor.refresh_from_db()
    assert vendor.portal_password_must_change

    v = APIClient()
    r = v.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'Temp-Pass-1'}, format='json')
    assert r.status_code == 200 and r.data['must_change_password'] is True
    tok = r.data['token']
    # Workspace stays closed until the temporary password is replaced
    assert v.get(f'{BASE}/{vendor.id}/shipments/', HTTP_X_VENDOR_TOKEN=tok).status_code == 403
    chg = f'{BASE}/{vendor.id}/change-portal-password/'
    assert v.post(chg, {'current_password': 'wrong', 'new_password': 'Own-Pass-77'}, format='json',
                  HTTP_X_VENDOR_TOKEN=tok).status_code == 400
    r = v.post(chg, {'current_password': 'Temp-Pass-1', 'new_password': 'Own-Pass-77'}, format='json',
               HTTP_X_VENDOR_TOKEN=tok)
    assert r.status_code == 200
    new_tok = r.data['token']
    # Old session ended, new one works
    assert v.get(f'{BASE}/{vendor.id}/shipments/', HTTP_X_VENDOR_TOKEN=tok).status_code in (401, 403)
    assert v.get(f'{BASE}/{vendor.id}/shipments/', HTTP_X_VENDOR_TOKEN=new_tok).status_code == 200
    vendor.refresh_from_db()
    assert not vendor.portal_password_must_change and vendor.check_portal_password('Own-Pass-77')
    assert VendorNotification.objects.filter(vendor=vendor, title='Portal password changed').exists()


def test_browser_preflight_allows_vendor_token_header():
    r = APIClient().options(
        f'{BASE}/portal-lookup/', HTTP_ORIGIN='http://localhost:3000',
        HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET', HTTP_ACCESS_CONTROL_REQUEST_HEADERS='x-vendor-token')
    assert 'x-vendor-token' in r['access-control-allow-headers']


@pytest.fixture
def mail_on(settings):
    settings.EMAIL_DELIVERY_ENABLED = True
    settings.EMAIL_HOST = 'mail.example'
    settings.EMAIL_SEND_IN_BACKGROUND = False
    settings.FRONTEND_URL = 'https://lims.example'


def _token(text):
    import re
    return re.search(r'https://lims\.example/vendor/reset-password#(\S+)', text).group(1)


@pytest.mark.django_db
def test_forgot_password_link_is_one_time_and_hides_accounts(qa_lab_setup, mail_on, mailoutbox):
    vendor = qa_lab_setup['sample'].material_lot.vendor
    vendor.contact_email = 'qa@rhi.example'
    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()
    c = APIClient()
    known = c.post(f'{BASE}/forgot-password/', {'login': 'qa@rhi.example'}, format='json')
    unknown = c.post(f'{BASE}/forgot-password/', {'login': 'nobody@x.example'}, format='json')
    assert known.status_code == unknown.status_code == 200 and known.data == unknown.data
    assert len(mailoutbox) == 1 and mailoutbox[0].to == ['qa@rhi.example']
    # Asking for a link does not disturb the current password
    assert c.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'Kiln-Secret-42'}, format='json').status_code == 200

    tok, url = _token(mailoutbox[0].body), f'{BASE}/reset-password/'
    assert c.post(url, {'token': tok}, format='json').data['vendor_code'] == 'VEND-RHI'
    assert c.post(url, {'token': tok + 'x'}, format='json').status_code == 400
    assert c.post(url, {'token': tok, 'new_password': 'short'}, format='json').status_code == 400
    assert c.post(url, {'token': tok, 'new_password': 'Own-Pass-77'}, format='json').status_code == 200
    assert c.post(url, {'token': tok, 'new_password': 'Own-Pass-88'}, format='json').status_code == 400  # used
    vendor.refresh_from_db()
    assert vendor.check_portal_password('Own-Pass-77')
    assert 'was changed' in mailoutbox[-1].subject

    for _ in range(2):
        c.post(f'{BASE}/forgot-password/', {'login': 'qa@rhi.example'}, format='json')
    assert c.post(f'{BASE}/forgot-password/', {'login': 'qa@rhi.example'}, format='json').status_code == 429


@pytest.mark.django_db
def test_reset_link_expires(qa_lab_setup, mail_on):
    from projects.vendor_reset import make_reset_link
    vendor = qa_lab_setup['sample'].material_lot.vendor
    r = APIClient().post(f'{BASE}/reset-password/', {'token': _token(make_reset_link(vendor, -1))}, format='json')
    assert r.status_code == 400


@pytest.mark.django_db
def test_staff_send_link_without_learning_a_password(qa_lab_setup, settings, mailoutbox):
    from accounts.models import RoleType
    from audit.models import AuditEvent
    setup = qa_lab_setup
    settings.FRONTEND_URL = 'https://lims.example'
    settings.EMAIL_DELIVERY_ENABLED = False
    vendor = setup['sample'].material_lot.vendor
    vendor.contact_email = 'qa@rhi.example'
    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()
    clerk = _staff((setup['org'], setup['facility'], RoleType.SAMPLE_CLERK), 'clerk2@dc.com')
    admin = _staff((setup['org'], setup['facility'], RoleType.SUPER_ADMIN), 'admin2@dc.com')
    url = f'{BASE}/{vendor.id}/send-reset-link/'
    c, pub = APIClient(), APIClient()
    assert pub.post(url, {}, format='json').status_code in (401, 403)
    c.force_authenticate(clerk)
    assert c.post(url, {'delivery': 'copy'}, format='json').status_code == 403
    # A clerk cannot redirect future links either
    assert c.patch(f'{BASE}/{vendor.id}/', {'contact_email': 'clerk2@dc.com'}, format='json').status_code == 403

    c.force_authenticate(admin)
    # No mail server: says so instead of pretending, and the public page says so too
    assert c.post(url, {}, format='json').status_code == 400
    assert pub.post(f'{BASE}/forgot-password/', {'login': 'VEND-RHI'}, format='json').status_code == 503
    r = c.post(url, {'delivery': 'copy', 'block_now': True}, format='json')
    assert r.status_code == 200
    assert pub.post(f'{BASE}/portal-login/', {'login': 'VEND-RHI', 'password': 'Kiln-Secret-42'}, format='json').status_code == 403
    audit = AuditEvent.objects.filter(entity_id=str(vendor.id), actor=admin).first()
    assert audit and _token(r.data['link']) not in audit.summary + str(audit.changes_json)
    assert pub.post(f'{BASE}/reset-password/', {'token': _token(r.data['link']), 'new_password': 'Own-Pass-77'},
                    format='json').status_code == 200

    settings.EMAIL_DELIVERY_ENABLED = True
    settings.EMAIL_HOST = 'mail.example'
    r = c.post(url, {}, format='json')
    assert r.status_code == 200 and r.data['link'] is None and mailoutbox[-1].to == ['qa@rhi.example']


@pytest.mark.django_db
def test_public_registration_cannot_take_over_existing_vendor(qa_lab_setup):
    vendor = qa_lab_setup['sample'].material_lot.vendor
    vendor.contact_email = 'qa@rhi.example'
    vendor.set_portal_password('Kiln-Secret-42')
    vendor.save()
    before = vendor.status
    r = APIClient().post(f'{BASE}/self-register/', {
        'company_name': vendor.organization.name.upper(), 'vendor_code': 'EVIL-1', 'plant_location': 'X',
        'contact_person': 'E', 'contact_email': 'thief@evil.example', 'contact_phone': '1',
    }, format='json')
    assert r.status_code == 400
    vendor.refresh_from_db()
    assert vendor.contact_email == 'qa@rhi.example' and vendor.status == before


@pytest.mark.django_db
def test_no_duplicate_lots_vendors_or_emails(qa_lab_setup):
    from accounts.models import RoleType
    from organizations.models import Organization, OrganizationType
    from projects.models import MaterialLot, Vendor
    from samples.models import Sample
    setup = qa_lab_setup
    lot = setup['sample'].material_lot
    a = lot.vendor
    b = Vendor.objects.create(
        organization=Organization.objects.create(name='Vendor B', org_type=OrganizationType.REFRACTORY_MANUFACTURER, country='IN'),
        vendor_code='VB-01', contact_email='qa@b.example')
    a.contact_email = 'qa@a.example'
    for v in (a, b):
        v.set_portal_password('Kiln-Secret-42')
        v.save()
    c = APIClient()

    def dispatch(vendor, number):
        tok = c.post(f'{BASE}/portal-login/', {'login': vendor.vendor_code, 'password': 'Kiln-Secret-42'}, format='json').data['token']
        return c.post(f'{BASE}/{vendor.id}/dispatch-lot/', {
            'lot_number': number, 'project_id': str(lot.project_id), 'material_grade': lot.material.name,
            'quantity_bricks': 10}, format='json', HTTP_X_VENDOR_TOKEN=tok)

    before = Sample.objects.count()
    r = dispatch(b, lot.lot_number.lower())                       # A's lot number, other letter case
    assert r.status_code == 400 and a.vendor_code not in r.data['detail'].replace('VB-01', '')
    assert dispatch(a, lot.lot_number).status_code == 400         # A's own lot a second time
    assert Sample.objects.count() == before
    assert dispatch(b, 'B-LOT-1').status_code == 201
    assert MaterialLot.objects.get(lot_number='B-LOT-1').vendor == b
    # A lot that staff registered beforehand can still be dispatched once
    MaterialLot.objects.create(lot_number='PRE-1', project=lot.project, material=lot.material, vendor=b, quantity_units=5)
    assert dispatch(b, 'pre-1').status_code == 201 and dispatch(b, 'PRE-1').status_code == 400

    admin = _staff((setup['org'], setup['facility'], RoleType.SUPER_ADMIN), 'admin3@dc.com')
    s = APIClient()
    s.force_authenticate(admin)
    new = {'organization_name': 'Vendor C', 'vendor_code': 'VC-01', 'contact_email': 'qa@c.example'}
    for clash in ({'organization_name': 'vendor b'}, {'vendor_code': 'vb-01'}, {'contact_email': 'QA@B.example'}):
        assert s.post(f'{BASE}/', {**new, **clash}, format='json').status_code == 400
    assert s.post(f'{BASE}/', new, format='json').status_code == 201
    lots = '/api/v1/projects/lots/'
    data = {'project': str(lot.project_id), 'material': str(lot.material_id), 'vendor': str(b.id), 'quantity_units': 5}
    assert s.post(lots, {**data, 'lot_number': 'b-lot-1'}, format='json').status_code == 400
    r = s.post(lots, {**data, 'lot_number': 'B-LOT-9'}, format='json')
    assert r.status_code == 201
    assert s.patch(f"{lots}{r.data['id']}/", {'quantity_units': 7}, format='json').status_code == 200  # editing still works

    reg = {'company_name': 'Vendor D', 'vendor_code': 'VD-01', 'plant_location': 'X', 'contact_person': 'D',
           'contact_email': 'qa@d.example', 'contact_phone': '1'}
    assert c.post(f'{BASE}/self-register/', {**reg, 'vendor_code': 'vb-01'}, format='json').status_code == 400
    assert c.post(f'{BASE}/self-register/', {**reg, 'contact_email': 'QA@b.example'}, format='json').status_code == 400
    assert c.post(f'{BASE}/self-register/', reg, format='json').status_code == 201
