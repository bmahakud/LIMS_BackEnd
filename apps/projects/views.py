import secrets
from django.core import signing
from django.core.cache import cache
from django.http import HttpResponse
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone
from rest_framework import viewsets, permissions, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError as DRFValidationError
from accounts.models import RoleType
from organizations.models import Organization, OrganizationType, Facility
from samples.models import Sample, SampleStatus, SampleCategory
from .models import Client, Vendor, VendorStatus, Project, Material, MaterialLot
from .serializers import (
    ClientSerializer, VendorSerializer, ProjectSerializer,
    MaterialSerializer, MaterialLotSerializer,
    VendorPublicRegisterSerializer, VendorDispatchLotSerializer,
)


MASTER_DATA_WRITE_ROLES = (
    RoleType.SUPER_ADMIN,
    RoleType.FACILITY_MANAGER,
    RoleType.LAB_MANAGER,
    RoleType.SAMPLE_CLERK,
)


class MasterDataPermission(permissions.BasePermission):
    """
    Allows read access to active authenticated personnel; restricts master data
    mutations to authorized roles and blocks destructive deletes.
    """
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated or not request.user.is_active:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        if request.method == 'DELETE':
            if request.user.is_superuser:
                return True
            return request.user.memberships.filter(
                is_active=True,
                organization__is_active=True,
                role__role_type=RoleType.SUPER_ADMIN,
            ).exists()
        if request.user.is_superuser:
            return True
        return request.user.memberships.filter(
            is_active=True,
            organization__is_active=True,
            role__role_type__in=MASTER_DATA_WRITE_ROLES,
        ).exists()


class NonDestructiveMasterMixin:
    permission_classes = [permissions.IsAuthenticated, MasterDataPermission]

    def perform_destroy(self, instance):
        if isinstance(instance, (Project, Material)):
            user = self.request.user
            is_super = user.is_superuser or user.memberships.filter(
                is_active=True,
                organization__is_active=True,
                role__role_type=RoleType.SUPER_ADMIN,
            ).exists()
            if not is_super:
                raise PermissionDenied("Only Super Admin can delete Project or Material Grade records.")
            try:
                instance.delete()
                return
            except ProtectedError:
                raise DRFValidationError({
                    "detail": "Cannot delete this record because it is already linked to Material Lots, Samples, or Specifications."
                })
        raise PermissionDenied("Master records cannot be deleted; deactivate them instead to preserve ISO 17025 traceability.")


class ClientViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Client.objects.select_related('organization').all()
    serializer_class = ClientSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['organization__name', 'contact_person']


VENDOR_TOKEN_SALT = 'lims.vendor-portal'
VENDOR_TOKEN_MAX_AGE = 12 * 60 * 60  # a portal sign-in lasts 12 hours
VENDOR_LOGIN_MAX_FAILS = 5
VENDOR_LOGIN_LOCK_SECONDS = 15 * 60


PASSWORD_RESET_ROLES = (RoleType.SUPER_ADMIN, RoleType.FACILITY_MANAGER)


def _can_reset_vendor_password(user) -> bool:
    return user.is_superuser or user.memberships.filter(
        is_active=True, organization__is_active=True, role__role_type__in=PASSWORD_RESET_ROLES).exists()


def make_vendor_token(vendor) -> str:
    # The token carries a fingerprint of the password, so changing the password ends every old session.
    return signing.TimestampSigner(salt=VENDOR_TOKEN_SALT).sign(f'{vendor.id}:{vendor.portal_password_fingerprint}')


def vendor_from_token(token: str):
    if not token:
        return None
    try:
        value = signing.TimestampSigner(salt=VENDOR_TOKEN_SALT).unsign(token, max_age=VENDOR_TOKEN_MAX_AGE)
    except signing.BadSignature:
        return None
    vendor_id, _, fingerprint = value.partition(':')
    vendor = Vendor.objects.select_related('organization').filter(id=vendor_id).first()
    if vendor is None or not vendor.has_portal_password or fingerprint != vendor.portal_password_fingerprint:
        return None
    return vendor


def _portal_vendor(request, pk=None, allow_must_change=False):
    """The signed-in vendor for this request, or raises 401/403. Token: X-Vendor-Token header or ?token=."""
    from rest_framework.exceptions import NotAuthenticated
    token = request.headers.get('X-Vendor-Token') or request.query_params.get('token', '')
    vendor = vendor_from_token(token)
    if vendor is None:
        raise NotAuthenticated('Your vendor portal session has expired. Please sign in again.')
    if pk is not None and str(vendor.id) != str(pk):
        raise PermissionDenied('This vendor workspace belongs to another supplier.')
    if vendor.portal_password_must_change and not allow_must_change:
        raise PermissionDenied('Your password was reset by Danieli Corus. Choose a new password before continuing.')
    return vendor


class VendorViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Vendor.objects.select_related('organization').all()
    serializer_class = VendorSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['organization__name', 'vendor_code']

    def get_permissions(self):
        if self.action in ['self_register', 'portal_login', 'portal_lookup', 'dispatch_lot', 'shipments',
                           'portal_certificate', 'portal_notifications', 'portal_notifications_read',
                           'change_portal_password', 'forgot_password', 'reset_password']:
            # Public endpoints; everything except registration/login checks the signed vendor token.
            return [permissions.AllowAny()]
        return super().get_permissions()

    def perform_update(self, serializer):
        # Reset links go to this address, so changing it is as sensitive as resetting the password.
        vendor = serializer.instance
        new_email = serializer.validated_data.get('contact_email', vendor.contact_email)
        if new_email != vendor.contact_email and not _can_reset_vendor_password(self.request.user):
            raise PermissionDenied('Only a Super Admin or Facility Manager can change the vendor email address.')
        serializer.save()

    @action(detail=False, methods=['post'], url_path='self-register')
    def self_register(self, request):
        """
        Public self-registration for refractory manufacturers & brick kilns.
        """
        ser = VendorPublicRegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        # An open form must never change an existing account: its email receives the password links.
        existing = Vendor.objects.filter(organization__name__iexact=data['company_name'].strip()).first()
        if existing and (existing.status == VendorStatus.APPROVED or existing.has_portal_password):
            raise DRFValidationError({'detail': 'This company is already registered. Sign in, use "Forgot password?", '
                                                'or contact the Danieli Corus administrator.'})

        others = Vendor.objects.exclude(pk=existing.pk) if existing else Vendor.objects.all()
        if others.filter(vendor_code__iexact=data['vendor_code'].strip()).exists():
            raise DRFValidationError({'detail': 'This vendor code is already in use. Choose a different one.'})
        if others.filter(contact_email__iexact=data['contact_email']).exists():
            raise DRFValidationError({'detail': 'This email is already registered. Sign in, use "Forgot password?", '
                                                'or use a different email.'})

        name = data['company_name'].strip()
        org = Organization.objects.filter(name__iexact=name).first() or Organization.objects.create(
            name=name,
            org_type=OrganizationType.REFRACTORY_MANUFACTURER,
            country=data.get('country', 'IN')[:2].upper(),
            address=data.get('plant_location', ''),
        )

        vendor, created = Vendor.objects.get_or_create(
            organization=org,
            defaults={
                'vendor_code': data['vendor_code'].strip().upper(),
                'status': VendorStatus.PENDING_APPROVAL,
                'plant_location': data.get('plant_location', ''),
                'contact_person': data.get('contact_person', ''),
                'contact_email': data.get('contact_email', ''),
                'contact_phone': data.get('contact_phone', ''),
                'registration_notes': data.get('notes', ''),
                'iso_certified': data.get('iso_certified', True),
            }
        )
        if data.get('portal_password') and (created or not vendor.has_portal_password):
            vendor.set_portal_password(data['portal_password'])
            vendor.save(update_fields=['portal_password'])
        if not created:
            vendor.status = VendorStatus.PENDING_APPROVAL
            vendor.plant_location = data.get('plant_location', vendor.plant_location)
            vendor.contact_person = data.get('contact_person', vendor.contact_person)
            vendor.contact_email = data.get('contact_email', vendor.contact_email)
            vendor.contact_phone = data.get('contact_phone', vendor.contact_phone)
            vendor.save()

        from communications.services import NotificationService
        from communications.models import NotificationEventType
        NotificationService.notify_role(
            RoleType.SUPER_ADMIN,
            title=f"New vendor registration: {org.name}",
            message=f"{org.name} ({vendor.vendor_code}) registered on the vendor portal and is waiting for approval "
                    "in Vendors & Suppliers → Pending Self-Registrations.",
            event_type=NotificationEventType.VENDOR_REGISTERED,
        )

        return Response({
            'message': 'Registration submitted successfully! Awaiting Danieli Corus QA approval.',
            'vendor': VendorSerializer(vendor).data
        }, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='portal-login')
    def portal_login(self, request):
        """Vendor portal sign-in: vendor code or registered email + portal password. Returns a signed token."""
        login = str(request.data.get('login', '')).strip()
        password = str(request.data.get('password', ''))
        if not login or not password:
            return Response({'detail': 'Enter your vendor code or registered email, and your portal password.'},
                            status=status.HTTP_400_BAD_REQUEST)
        fail_key = f"vendor-login-fails:{login.lower()}"
        if (cache.get(fail_key) or 0) >= VENDOR_LOGIN_MAX_FAILS:
            return Response({'detail': 'Too many failed sign-in attempts. Try again in 15 minutes.'},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        vendor = (
            Vendor.objects.select_related('organization').filter(vendor_code__iexact=login).first()
            or Vendor.objects.select_related('organization').filter(contact_email__iexact=login).first()
        )
        if vendor and not vendor.has_portal_password:
            return Response({'detail': 'Your portal password has not been set yet. Use "Forgot password?", or ask '
                                       'the Danieli Corus administrator for a password link.'},
                            status=status.HTTP_403_FORBIDDEN)
        if not vendor or not vendor.check_portal_password(password):
            cache.set(fail_key, (cache.get(fail_key) or 0) + 1, VENDOR_LOGIN_LOCK_SECONDS)
            return Response({'detail': 'The vendor code/email or password is incorrect.'},
                            status=status.HTTP_401_UNAUTHORIZED)
        cache.delete(fail_key)
        return Response({'token': make_vendor_token(vendor), 'vendor': VendorSerializer(vendor).data,
                         'must_change_password': vendor.portal_password_must_change})

    @action(detail=True, methods=['post'], url_path='change-portal-password')
    def change_portal_password(self, request, pk=None):
        """The signed-in vendor changes their own password (also used after a DC reset)."""
        from django.utils import timezone
        from .serializers import portal_password_problem
        from .vendor_notify import notify_vendor
        from .vendor_reset import notify_password_changed
        vendor = _portal_vendor(request, pk, allow_must_change=True)
        current = str(request.data.get('current_password', ''))
        new = str(request.data.get('new_password', ''))
        if not vendor.check_portal_password(current):
            return Response({'detail': 'Your current password is incorrect.'}, status=status.HTTP_400_BAD_REQUEST)
        problem = portal_password_problem(new, vendor.vendor_code)
        if problem:
            return Response({'detail': problem}, status=status.HTTP_400_BAD_REQUEST)
        if current == new:
            return Response({'detail': 'Choose a password different from the current one.'},
                            status=status.HTTP_400_BAD_REQUEST)
        vendor.set_portal_password(new)
        vendor.portal_password_must_change = False
        vendor.portal_password_changed_at = timezone.now()
        vendor.save(update_fields=['portal_password', 'portal_password_must_change', 'portal_password_changed_at'])
        notify_vendor(vendor=vendor, title='Portal password changed',
                      message='Your vendor portal password was changed. If you did not do this, contact Danieli Corus immediately.')
        notify_password_changed(vendor)
        # Old sessions are now invalid; hand back a fresh token for this one.
        return Response({'message': 'Password changed.', 'token': make_vendor_token(vendor),
                         'vendor': VendorSerializer(vendor).data})

    @action(detail=False, methods=['get'], url_path='portal-lookup')
    def portal_lookup(self, request):
        """Returns the signed-in vendor (requires the portal token)."""
        vendor = _portal_vendor(request)
        return Response(VendorSerializer(vendor).data)

    @action(detail=True, methods=['post'], url_path='set-portal-password')
    def set_portal_password(self, request, pk=None):
        """Super Admin / Facility Manager sets a temporary portal password; the vendor must change it at next sign-in."""
        from django.utils import timezone
        from audit.models import AuditAction, AuditEvent
        from .serializers import portal_password_problem
        from .vendor_notify import notify_vendor
        user = request.user
        if not _can_reset_vendor_password(user):
            raise PermissionDenied('Only a Super Admin or Facility Manager can reset vendor portal passwords.')
        vendor = self.get_object()
        password = str(request.data.get('password', ''))
        problem = portal_password_problem(password, vendor.vendor_code)
        if problem:
            return Response({'detail': problem}, status=status.HTTP_400_BAD_REQUEST)
        had_password = vendor.has_portal_password
        vendor.set_portal_password(password)
        vendor.portal_password_must_change = True
        vendor.portal_password_changed_at = timezone.now()
        vendor.save(update_fields=['portal_password', 'portal_password_must_change', 'portal_password_changed_at'])
        AuditEvent.objects.create(
            actor=user, action=AuditAction.UPDATE, entity_type='Vendor', entity_id=str(vendor.id),
            summary=f"{'Reset' if had_password else 'Set'} vendor portal password for {vendor.vendor_code} "
                    f"(temporary; vendor must change it at next sign-in).",
            changes_json={'portal_password': 'temporary password set', 'must_change': True},
            ip_address=request.META.get('REMOTE_ADDR'),
        )
        notify_vendor(vendor=vendor, title='Portal password reset by Danieli Corus',
                      message='A temporary password was set for your account. You will be asked to choose your own '
                              'password at your next sign-in.')
        return Response({'message': f'Temporary portal password set for {vendor.organization.name}.',
                         'vendor': VendorSerializer(vendor).data})

    @action(detail=False, methods=['post'], url_path='forgot-password')
    def forgot_password(self, request):
        """Vendor asks for a reset link. The answer is the same whether or not the account exists."""
        from . import vendor_reset as vr
        login = str(request.data.get('login', '')).strip()
        if not login:
            return Response({'detail': 'Enter your vendor code or registered email.'}, status=status.HTTP_400_BAD_REQUEST)
        if not vr.email_ready():
            return Response({'detail': 'Password emails are not switched on yet. Contact the Danieli Corus '
                                       'administrator, who can give you a secure password link.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        # At most 3 requests per account and 20 per address in 15 minutes.
        ip = request.META.get('REMOTE_ADDR', '')
        for key, limit in ((f'vendor-forgot:{login.lower()}', 3), (f'vendor-forgot-ip:{ip}', 20)):
            cache.add(key, 0, VENDOR_LOGIN_LOCK_SECONDS)
            if cache.incr(key) > limit:
                return Response({'detail': 'Too many requests. Try again in 15 minutes.'},
                                status=status.HTTP_429_TOO_MANY_REQUESTS)
        qs = Vendor.objects.select_related('organization')
        vendor = qs.filter(vendor_code__iexact=login).first() or qs.filter(contact_email__iexact=login).first()
        if vendor and vendor.contact_email:
            link = vr.make_reset_link(vendor, vr.SELF_SERVICE_SECONDS)
            vr.send_vendor_email_later(vendor.contact_email, *vr.reset_email(vendor, link, 1, by_staff=False))
        return Response({'message': 'If this account exists, a password link has been sent to its registered email. '
                                    'The link works for 1 hour.'})

    @action(detail=False, methods=['post'], url_path='reset-password')
    def reset_password(self, request):
        """Opens a reset link (token only) or sets the new password (token + new_password)."""
        from .serializers import portal_password_problem
        from .vendor_notify import notify_vendor
        from .vendor_reset import notify_password_changed, vendor_from_reset_token
        token = str(request.data.get('token', ''))
        expired = Response({'detail': 'This link has expired or was already used. Request a new one.',
                            'code': 'link_invalid'}, status=status.HTTP_400_BAD_REQUEST)
        if 'new_password' not in request.data:
            vendor = vendor_from_reset_token(token)
            if vendor is None:
                return expired
            return Response({'vendor_code': vendor.vendor_code, 'name': vendor.organization.name})
        new = str(request.data.get('new_password', ''))
        with transaction.atomic():
            vendor = vendor_from_reset_token(token, lock=True)
            if vendor is None:
                return expired
            problem = portal_password_problem(new, vendor.vendor_code)
            if problem:
                return Response({'detail': problem}, status=status.HTTP_400_BAD_REQUEST)
            vendor.set_portal_password(new)
            vendor.portal_password_must_change = False
            vendor.portal_password_changed_at = timezone.now()
            vendor.save(update_fields=['portal_password', 'portal_password_must_change', 'portal_password_changed_at'])
        for name in (vendor.vendor_code, vendor.contact_email):
            cache.delete(f'vendor-login-fails:{name.lower()}')
        notify_vendor(vendor=vendor, title='Portal password changed',
                      message='Your vendor portal password was set with a reset link. If you did not do this, contact '
                              'Danieli Corus immediately.')
        notify_password_changed(vendor)
        return Response({'message': 'Password saved. You can sign in now.', 'vendor_code': vendor.vendor_code})

    @action(detail=False, methods=['get'], url_path='email-status')
    def email_status(self, request):
        from .vendor_reset import email_ready
        return Response({'email_ready': email_ready()})

    @action(detail=True, methods=['post'], url_path='send-reset-link')
    def send_reset_link(self, request, pk=None):
        """
        Super Admin / Facility Manager sends the vendor a one-time link to choose their own password.
        delivery: 'email' (default) or 'copy' (returns the link to pass on). block_now ends access immediately.
        """
        from audit.models import AuditAction, AuditEvent
        from . import vendor_reset as vr
        user = request.user
        if not _can_reset_vendor_password(user):
            raise PermissionDenied('Only a Super Admin or Facility Manager can reset vendor portal passwords.')
        vendor = self.get_object()
        copy = request.data.get('delivery') == 'copy'
        block_now = request.data.get('block_now') is True
        if not copy and not vr.email_ready():
            return Response({'detail': 'Email is not set up on the server. Use "Copy link" instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not copy and not vendor.contact_email:
            return Response({'detail': 'This vendor has no registered email. Use "Copy link" instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if block_now and vendor.has_portal_password:
            vendor.portal_password = ''
            vendor.portal_password_must_change = False
            vendor.save(update_fields=['portal_password', 'portal_password_must_change'])
        link = vr.make_reset_link(vendor, vr.STAFF_LINK_SECONDS)
        sent = False if copy else vr.send_vendor_email(
            vendor.contact_email, *vr.reset_email(vendor, link, 24, by_staff=True))
        how = 'link copied by staff' if copy else ('link emailed' if sent else 'email failed')
        AuditEvent.objects.create(
            actor=user, action=AuditAction.UPDATE, entity_type='Vendor', entity_id=str(vendor.id),
            summary=f"Vendor portal password link for {vendor.vendor_code}: {how}"
                    f"{'; current password blocked' if block_now else ''}.",
            changes_json={'password_link': how, 'blocked_current_password': block_now},
            ip_address=request.META.get('REMOTE_ADDR'),
        )
        if not copy and not sent:
            return Response({'detail': 'The mail server did not accept the email. Use "Copy link" instead, and check '
                                       'the email settings.'}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'email': vendor.contact_email, 'link': link if copy else None})

    @action(detail=True, methods=['get'], url_path=r'certificate/(?P<report_id>[^/.]+)')
    def portal_certificate(self, request, pk=None, report_id=None):
        """Vendor download of an issued (not withdrawn) certificate for one of their own samples."""
        from reports.models import LaboratoryReport, ReportStatus
        from reports.services import ReportingService
        vendor = _portal_vendor(request, pk)
        report = LaboratoryReport.objects.filter(id=report_id, sample__material_lot__vendor=vendor).first()
        if report is None:
            return Response({'detail': 'Certificate not found.'}, status=status.HTTP_404_NOT_FOUND)
        if report.status != ReportStatus.ISSUED:
            return Response({'detail': 'This certificate is not available (it may have been withdrawn).'},
                            status=status.HTTP_404_NOT_FOUND)
        buffer = ReportingService.generate_pdf_buffer(report.report_snapshot_json, sha256_hash=report.sha256_hash)
        response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{report.report_number}.pdf"'
        return response

    @action(detail=True, methods=['get'], url_path='notifications')
    def portal_notifications(self, request, pk=None):
        vendor = _portal_vendor(request, pk)
        items = vendor.portal_notifications.select_related('sample')[:50]
        return Response({
            'unread_count': vendor.portal_notifications.filter(is_read=False).count(),
            'results': [{
                'id': str(n.id), 'title': n.title, 'message': n.message, 'is_read': n.is_read,
                'sample_code': n.sample.sample_code if n.sample else None,
                'created_at': n.created_at.isoformat(),
            } for n in items],
        })

    @action(detail=True, methods=['post'], url_path='notifications/read-all')
    def portal_notifications_read(self, request, pk=None):
        vendor = _portal_vendor(request, pk)
        vendor.portal_notifications.filter(is_read=False).update(is_read=True)
        return Response({'unread_count': 0})

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        vendor = self.get_object()
        vendor.status = VendorStatus.APPROVED
        vendor.save()
        from .vendor_notify import notify_vendor
        notify_vendor(vendor=vendor, title='Registration approved',
                      message='Danieli Corus has approved your supplier registration. You can now dispatch production batches.')
        return Response({'message': f'Vendor {vendor.organization.name} has been approved.', 'vendor': VendorSerializer(vendor).data})

    @action(detail=True, methods=['post'], url_path='reject')
    def reject(self, request, pk=None):
        vendor = self.get_object()
        vendor.status = VendorStatus.REJECTED
        vendor.save()
        return Response({'message': f'Vendor {vendor.organization.name} application was rejected.', 'vendor': VendorSerializer(vendor).data})

    @action(detail=True, methods=['post'], url_path='dispatch-lot')
    @transaction.atomic
    def dispatch_lot(self, request, pk=None):
        """
        Advance Sample Notice (ASN) dispatch submitted by the approved vendor.
        """
        vendor = _portal_vendor(request, pk)
        if vendor.status != VendorStatus.APPROVED:
            return Response({'detail': 'Only approved vendors can dispatch production lots.'}, status=status.HTTP_403_FORBIDDEN)

        ser = VendorDispatchLotSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        project = Project.objects.filter(id=data['project_id']).first()
        if not project:
            return Response({'detail': 'Project not found.'}, status=status.HTTP_404_NOT_FOUND)

        mat_grade = data['material_grade'].strip()
        material = Material.objects.filter(name__icontains=mat_grade).first()
        if not material:
            material = Material.objects.filter(is_active=True).first()

        lot_number = data['lot_number'].strip()
        lot = MaterialLot.objects.select_for_update().filter(project=project, lot_number__iexact=lot_number).first()
        if lot and lot.vendor_id != vendor.id:
            # Never attach this vendor's sample to another vendor's lot; do not reveal whose lot it is.
            return Response({'detail': f'Lot number {lot_number} is already used in this project. '
                                       f'Add your vendor code, e.g. {vendor.vendor_code}-{lot_number}.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if lot and lot.samples.exists():
            return Response({'detail': f'You already dispatched lot {lot_number} for this project. '
                                       f'For another delivery use a new number, e.g. {lot_number}-2.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if lot is None:
            try:
                with transaction.atomic():
                    lot = MaterialLot.objects.create(
                        lot_number=lot_number, project=project, vendor=vendor, material=material,
                        quantity_units=data.get('quantity_bricks', 5))
            except IntegrityError:  # the same lot was saved at the same moment, e.g. a double click
                return Response({'detail': f'Lot number {lot_number} was already dispatched for this project.'},
                                status=status.HTTP_400_BAD_REQUEST)

        facility = Facility.objects.filter(is_primary=True).first() or Facility.objects.first()
        sample_code = f"{lot.lot_number}-{secrets.token_hex(2).upper()}"
        while Sample.objects.filter(sample_code=sample_code).exists():  # never reuse an existing code
            sample_code = f"{lot.lot_number}-{secrets.token_hex(3).upper()}"
        qr_token = f"DCQR-{secrets.token_hex(6).upper()}"

        sample = Sample.objects.create(
            sample_code=sample_code,
            material_lot=lot,
            current_facility=facility,
            sample_category=SampleCategory.BRICKS,
            status=SampleStatus.DISPATCHED,
            quantity_bricks=data.get('quantity_bricks', 5),
            sampling_date=data.get('kiln_firing_date') or timezone.now().date(),
            sampled_by=f"Vendor Dispatch: {vendor.organization.name}",
            qr_code_token=qr_token,
            notes=f"Vendor Advance Notice: Transporter LR={data.get('transporter_lr', 'N/A')}. Fired: {data.get('kiln_firing_date', 'N/A')}. {data.get('notes', '')}"
        )

        from samples.services import SampleLifecycleService
        qr_data = SampleLifecycleService.generate_qr_label_data(sample)

        from communications.services import NotificationService
        from communications.models import NotificationEventType
        NotificationService.notify_role(
            RoleType.SAMPLE_CLERK,
            title=f"Vendor dispatch: {sample.sample_code}",
            message=f"{vendor.organization.name} dispatched lot {lot.lot_number} "
                    f"({data.get('quantity_bricks', 5)} units). Receive it in Intake & Inspection when it arrives.",
            event_type=NotificationEventType.VENDOR_DISPATCH,
            facility_id=facility.id if facility else None,
            sample=sample,
        )

        return Response({
            'message': f'Lot {lot.lot_number} successfully dispatched! Pre-intake barcode generated.',
            'sample_id': str(sample.id),
            'sample_code': sample.sample_code,
            'qr_code_token': sample.qr_code_token,
            'qr_png_base64': qr_data['qr_png_base64'],
            'status': sample.status,
            'lot_number': lot.lot_number,
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='shipments')
    def shipments(self, request, pk=None):
        from samples.services import SampleLifecycleService
        vendor = _portal_vendor(request, pk)
        lots = MaterialLot.objects.filter(vendor=vendor).select_related('project', 'material')
        samples = Sample.objects.filter(material_lot__in=lots).select_related('material_lot', 'material_lot__project', 'material_lot__material').prefetch_related('reports').order_by('-created_at')

        shipment_data = []
        for s in samples:
            report = s.reports.filter(status='ISSUED').first() or s.reports.exclude(status='DRAFT').first()
            qr_data = SampleLifecycleService.generate_qr_label_data(s)
            shipment_data.append({
                'sample_id': str(s.id),
                'sample_code': s.sample_code,
                'crc_code': s.crc_code,
                'qr_token': s.qr_code_token,
                'qr_png_base64': qr_data['qr_png_base64'],
                'lot_number': s.material_lot.lot_number,
                'material_grade': s.material_lot.material.name if s.material_lot.material else '-',
                'project_name': s.material_lot.project.name if s.material_lot.project else '-',
                'status': s.status,
                'quantity': s.quantity_bricks,
                'notes': s.notes,
                'created_at': s.created_at.strftime('%d-%b-%Y %H:%M'),
                'report_id': str(report.id) if report else None,
                'report_number': report.report_number if report else None,
                'report_status': report.status if report else None,
            })
        return Response(shipment_data)


class ProjectViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Project.objects.select_related('client__organization').all()
    serializer_class = ProjectSerializer
    pagination_class = None
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['code', 'name', 'plant_asset']
    ordering_fields = ['start_date', 'code']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.AllowAny()]
        return super().get_permissions()


class MaterialViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Material.objects.all()
    serializer_class = MaterialSerializer
    pagination_class = None
    filter_backends = [filters.SearchFilter]
    search_fields = ['code', 'name', 'dc_code', 'category']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.AllowAny()]
        return super().get_permissions()


class MaterialLotViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = MaterialLot.objects.select_related('project', 'material', 'vendor__organization').all()
    serializer_class = MaterialLotSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['lot_number', 'material__name', 'project__code']
