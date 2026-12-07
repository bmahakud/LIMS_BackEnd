from django.contrib import admin
from .models import Sample, SampleTestChecklist, SampleCollection, SampleReceipt, SamplePhoto


@admin.register(Sample)
class SampleAdmin(admin.ModelAdmin):
    list_display = ('sample_code', 'crc_code', 'status', 'sample_category', 'material_lot', 'current_facility', 'quantity_bricks', 'sampling_date')
    search_fields = ('sample_code', 'crc_code', 'qr_code_token', 'material_lot__lot_number')
    list_filter = ('status', 'sample_category', 'is_counter_sample', 'sampling_date')
    readonly_fields = ('qr_code_token', 'created_at', 'updated_at')


@admin.register(SampleTestChecklist)
class SampleTestChecklistAdmin(admin.ModelAdmin):
    list_display = ('sample', 'created_by', 'created_at')
    search_fields = ('sample__sample_code', 'sample__crc_code')


@admin.register(SampleReceipt)
class SampleReceiptAdmin(admin.ModelAdmin):
    list_display = ('sample', 'received_by', 'received_date', 'packaging_condition', 'is_accepted')
    search_fields = ('sample__sample_code', 'sample__crc_code')
    list_filter = ('is_accepted', 'packaging_condition')


@admin.register(SampleCollection)
class SampleCollectionAdmin(admin.ModelAdmin):
    list_display = ('sample', 'location_description', 'sampling_protocol', 'dispatch_date')
    search_fields = ('sample__sample_code',)


@admin.register(SamplePhoto)
class SamplePhotoAdmin(admin.ModelAdmin):
    list_display = ('sample', 'caption', 'image_url')
    search_fields = ('sample__sample_code', 'caption')
