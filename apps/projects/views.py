import secrets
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


class VendorViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Vendor.objects.select_related('organization').all()
    serializer_class = VendorSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['organization__name', 'vendor_code']

    def get_permissions(self):
        if self.action in ['self_register', 'portal_lookup', 'dispatch_lot', 'shipments']:
            return [permissions.AllowAny()]
        return super().get_permissions()

    @action(detail=False, methods=['post'], url_path='self-register')
    def self_register(self, request):
        """
        Public self-registration for refractory manufacturers & brick kilns.
        """
        ser = VendorPublicRegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        org, _ = Organization.objects.get_or_create(
            name=data['company_name'].strip(),
            defaults={
                'org_type': OrganizationType.REFRACTORY_MANUFACTURER,
                'country': data.get('country', 'IN')[:2].upper(),
                'address': data.get('plant_location', ''),
            }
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
        if not created:
            vendor.status = VendorStatus.PENDING_APPROVAL
            vendor.plant_location = data.get('plant_location', vendor.plant_location)
            vendor.contact_person = data.get('contact_person', vendor.contact_person)
            vendor.contact_email = data.get('contact_email', vendor.contact_email)
            vendor.contact_phone = data.get('contact_phone', vendor.contact_phone)
            vendor.save()

        return Response({
            'message': 'Registration submitted successfully! Awaiting Danieli Corus QA approval.',
            'vendor': VendorSerializer(vendor).data
        }, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='portal-lookup')
    def portal_lookup(self, request):
        """
        Allows vendor to access their portal using their vendor_code (e.g. VEND-OCL)
        or their registered contact email (e.g. sk.mohapatra@tata-refractories.com).
        """
        query = request.query_params.get('code', '').strip()
        if not query:
            return Response({'detail': 'Please provide your Vendor Code or registered Email.'}, status=status.HTTP_400_BAD_REQUEST)

        # Lookup by vendor_code (case-insensitive) OR contact_email (case-insensitive)
        vendor = (
            Vendor.objects.filter(vendor_code__iexact=query).first()
            or Vendor.objects.filter(contact_email__iexact=query).first()
        )
        if not vendor:
            return Response({'detail': f"No vendor account found matching '{query}'. Please check your code or email."}, status=status.HTTP_404_NOT_FOUND)
        return Response(VendorSerializer(vendor).data)

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        vendor = self.get_object()
        vendor.status = VendorStatus.APPROVED
        vendor.save()
        return Response({'message': f'Vendor {vendor.organization.name} has been approved.', 'vendor': VendorSerializer(vendor).data})

    @action(detail=True, methods=['post'], url_path='reject')
    def reject(self, request, pk=None):
        vendor = self.get_object()
        vendor.status = VendorStatus.REJECTED
        vendor.save()
        return Response({'message': f'Vendor {vendor.organization.name} application was rejected.', 'vendor': VendorSerializer(vendor).data})

    @action(detail=True, methods=['post'], url_path='dispatch-lot')
    def dispatch_lot(self, request, pk=None):
        """
        Advance Sample Notice (ASN) dispatch submitted by the approved vendor.
        """
        vendor = self.get_object()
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

        lot, _ = MaterialLot.objects.get_or_create(
            lot_number=data['lot_number'].strip(),
            project=project,
            defaults={
                'vendor': vendor,
                'material': material,
                'quantity_units': data.get('quantity_bricks', 5),
            }
        )

        facility = Facility.objects.filter(is_primary=True).first() or Facility.objects.first()
        sample_code = f"{lot.lot_number}-{secrets.token_hex(2).upper()}"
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
        vendor = self.get_object()
        lots = MaterialLot.objects.filter(vendor=vendor).select_related('project', 'material')
        samples = Sample.objects.filter(material_lot__in=lots).select_related('material_lot', 'material_lot__project', 'material_lot__material').prefetch_related('reports').order_by('-created_at')

        shipment_data = []
        for s in samples:
            report = s.reports.filter(status='ISSUED').first() or s.reports.first()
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
            })
        return Response(shipment_data)


class ProjectViewSet(NonDestructiveMasterMixin, viewsets.ModelViewSet):
    queryset = Project.objects.select_related('client__organization').all()
    serializer_class = ProjectSerializer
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
