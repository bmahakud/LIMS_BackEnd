from django.db.models import Q
from rest_framework import viewsets, permissions, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import TestDefinition, TestMethod, SpecificationSet, SpecificationLimit, TestPlanTemplate
from .serializers import (
    TestDefinitionSerializer, TestMethodSerializer,
    SpecificationSetSerializer, SpecificationLimitSerializer,
    TestPlanTemplateSerializer,
)


class TestDefinitionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TestDefinition.objects.prefetch_related('methods').all()
    serializer_class = TestDefinitionSerializer
    permission_classes = [permissions.AllowAny]  # Public catalogue preview
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['code', 'name', 'discipline']


class TestMethodViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TestMethod.objects.select_related('test_definition').all()
    serializer_class = TestMethodSerializer
    permission_classes = [permissions.AllowAny]
    filter_backends = [filters.SearchFilter]
    search_fields = ['standard_code', 'title', 'applicable_product_category']


class SpecificationSetViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SpecificationSet.objects.prefetch_related('limits__test_definition', 'limits__material').all()
    serializer_class = SpecificationSetSerializer
    permission_classes = [permissions.IsAuthenticated]


class SpecificationLimitViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SpecificationLimit.objects.select_related('specification_set', 'test_definition', 'material').all()
    serializer_class = SpecificationLimitSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter]
    search_fields = ['material_grade', 'parameter_code', 'test_definition__code']


class TestPlanTemplateViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TestPlanTemplate.objects.select_related('material').prefetch_related('methods__test_definition').all()
    serializer_class = TestPlanTemplateSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'material__name', 'material_category']

    @action(detail=False, methods=['get'], url_path='by-material')
    def by_material(self, request):
        """
        Phase 2 Predefined Test Mapping:
        Given a material_id, material_code, or material category,
        returns the standard mandatory test list and testing parameters.
        """
        mat_id = request.query_params.get('material_id')
        mat_code = request.query_params.get('material_code')
        category = request.query_params.get('category')

        qs = self.get_queryset()
        template = None

        if mat_id:
            template = qs.filter(material_id=mat_id).first()
        elif mat_code:
            template = qs.filter(material__code__iexact=mat_code).first()
        elif category:
            template = qs.filter(material_category__iexact=category).first()

        if not template:
            # Fallback to the first active template
            template = qs.first()

        if not template:
            return Response(
                {"detail": "No test plan template found for the given criteria."},
                status=status.HTTP_404_NOT_FOUND,
            )

        methods_data = []
        tests_selected = []
        max_turnaround = 5
        specimen_notes = []

        for m in template.methods.select_related('test_definition').all():
            td = m.test_definition
            tests_selected.append(td.code)
            if td.standard_turnaround_days > max_turnaround:
                max_turnaround = td.standard_turnaround_days
            if td.specimen_requirement_desc and td.specimen_requirement_desc not in specimen_notes:
                specimen_notes.append(f"{td.name}: {td.specimen_requirement_desc}")

            methods_data.append({
                'method_id': str(m.id),
                'test_code': td.code,
                'test_name': td.name,
                'discipline': td.discipline,
                'unit': td.default_unit,
                'standard_code': m.standard_code,
                'standard_title': m.title,
                'organization': m.organization,
                'is_accredited': m.is_accredited,
            })

        return Response({
            'template_id': str(template.id),
            'template_name': template.name,
            'material_id': str(template.material.id) if template.material else None,
            'material_name': template.material.name if template.material else None,
            'material_code': template.material.code if template.material else None,
            'dc_code': template.material.dc_code if template.material else None,
            'tests_selected': tests_selected,
            'methods': methods_data,
            'specimen_requirements': " | ".join(specimen_notes),
            'estimated_turnaround_days': max_turnaround,
        }, status=status.HTTP_200_OK)
