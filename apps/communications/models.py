import uuid
from django.db import models
from django.conf import settings


class InquiryStatus(models.TextChoices):
    NEW = 'NEW', 'New Intake'
    UNDER_REVIEW = 'UNDER_REVIEW', 'Under Review'
    CONTACTED = 'CONTACTED', 'Client Contacted'
    CONVERTED = 'CONVERTED', 'Converted to Testing Project'
    CLOSED = 'CLOSED', 'Closed / Archived'


class Inquiry(models.Model):
    """
    Public testing enquiry submitted through the public portal.
    Stores inquiries with privacy retention and abuse tracking.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    organization = models.CharField(max_length=200)
    email = models.EmailField()
    phone = models.CharField(max_length=50, blank=True)
    sample_type = models.CharField(max_length=150, blank=True)
    timeline = models.CharField(max_length=100, blank=True)
    message = models.TextField()
    test_requirements = models.JSONField(default=list, blank=True, help_text="List of requested test codes or names")

    status = models.CharField(max_length=30, choices=InquiryStatus.choices, default=InquiryStatus.NEW)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Public Inquiry'
        verbose_name_plural = 'Public Inquiries'

    def __str__(self):
        return f"[{self.status}] {self.name} - {self.organization} ({self.created_at.strftime('%Y-%m-%d')})"


class NotificationEventType(models.TextChoices):
    WORK_ORDER_ASSIGNED = 'WORK_ORDER_ASSIGNED', 'Work Order Assigned'
    TEST_COMPLETED = 'TEST_COMPLETED', 'Test Run Completed'
    PENDING_APPROVAL = 'PENDING_APPROVAL', 'Sample Pending QA Approval'
    DEVIATION_ALERT = 'DEVIATION_ALERT', 'Specification Deviation Detected'
    DISPOSAL_DUE = 'DISPOSAL_DUE', 'Sample Counter-Storage Retention Expiring'
    CALIBRATION_DUE = 'CALIBRATION_DUE', 'Instrument Calibration Due'
    RETEST_SPAWNED = 'RETEST_SPAWNED', 'Retest Sample Created'
    VENDOR_REGISTERED = 'VENDOR_REGISTERED', 'Vendor Registration Awaiting Approval'
    VENDOR_DISPATCH = 'VENDOR_DISPATCH', 'Vendor Batch Dispatched'
    CERTIFICATE_ISSUED = 'CERTIFICATE_ISSUED', 'Certificate Issued'
    CERTIFICATE_WITHDRAWN = 'CERTIFICATE_WITHDRAWN', 'Certificate Withdrawn'
    TIMER_FINISHED = 'TIMER_FINISHED', 'Drying / Firing / Mixing Time Reached'


class Notification(models.Model):
    """
    Event-driven notifications for laboratory staff, QA reviewers, and approvers.
    Supports in-app alerts and mobile push notifications for key lifecycle events.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lims_notifications')
    title = models.CharField(max_length=200)
    message = models.TextField()
    event_type = models.CharField(max_length=40, choices=NotificationEventType.choices)
    
    # Optional event contextual linkages
    sample = models.ForeignKey('samples.Sample', on_delete=models.CASCADE, null=True, blank=True, related_name='notifications')
    work_order = models.ForeignKey('work_orders.WorkOrder', on_delete=models.CASCADE, null=True, blank=True, related_name='notifications')
    instrument = models.ForeignKey('laboratory.Instrument', on_delete=models.CASCADE, null=True, blank=True, related_name='notifications')
    
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.event_type}] {self.title} -> {self.recipient.email}"


class DevicePushToken(models.Model):
    """
    Stores Expo / mobile push notification tokens for lab technicians and approvers.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='push_tokens')
    token = models.CharField(max_length=255, unique=True)
    platform = models.CharField(max_length=32, default='android')
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.email} ({self.platform})"
