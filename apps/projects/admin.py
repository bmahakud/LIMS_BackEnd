from django.contrib import admin
from .models import Client, Vendor, Project, Material, MaterialLot


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ('organization', 'industry_segment', 'contact_person', 'contact_email', 'created_at')
    search_fields = ('organization__name', 'contact_person', 'contact_email')


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ('vendor_code', 'organization', 'iso_certified', 'created_at')
    search_fields = ('vendor_code', 'organization__name')
    list_filter = ('iso_certified',)


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'client', 'plant_asset', 'start_date', 'target_completion', 'is_active')
    search_fields = ('code', 'name', 'plant_asset')
    list_filter = ('is_active', 'start_date')


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'dc_code', 'category', 'nominal_al2o3_pct', 'nominal_sio2_pct')
    search_fields = ('code', 'name', 'dc_code')
    list_filter = ('category',)


@admin.register(MaterialLot)
class MaterialLotAdmin(admin.ModelAdmin):
    list_display = ('lot_number', 'project', 'material', 'vendor', 'quantity_units', 'manufacturing_date')
    search_fields = ('lot_number', 'project__code', 'material__name', 'vendor__organization__name')
    list_filter = ('manufacturing_date',)
