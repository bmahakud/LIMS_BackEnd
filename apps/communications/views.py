from django.utils import timezone
from rest_framework import status, viewsets, permissions, filters
from rest_framework.decorators import action
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import AnonRateThrottle
from drf_spectacular.utils import extend_schema
from accounts.mobile_auth import MobileBearerAuthenticationMixin
from .models import Inquiry, Notification, DevicePushToken
from .serializers import InquiryCreateSerializer, NotificationSerializer, DevicePushTokenSerializer


class InquiryRateThrottle(AnonRateThrottle):
    rate = '10/hour'


class PublicInquiryView(APIView):
    """
    Public testing enquiry intake endpoint with spam protection and privacy logging.
    """
    permission_classes = [AllowAny]
    throttle_classes = [InquiryRateThrottle]

    @extend_schema(
        summary="Submit Public Testing Enquiry",
        description="Registers a refractory testing enquiry from prospective clients or project managers.",
        request=InquiryCreateSerializer,
        responses={201: InquiryCreateSerializer}
    )
    def post(self, request, *args, **kwargs):
        serializer = InquiryCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Extract client IP and user agent safely
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0].strip()
        else:
            ip = request.META.get('REMOTE_ADDR')

        user_agent = request.META.get('HTTP_USER_AGENT', '')[:500]

        inquiry = serializer.save(ip_address=ip, user_agent=user_agent)

        return Response(
            {
                "id": inquiry.id,
                "detail": "Thank you for reaching out. Your refractory testing inquiry has been registered with Danieli Corus Refractory Laboratory.",
                "created_at": inquiry.created_at
            },
            status=status.HTTP_201_CREATED
        )


class NotificationViewSet(MobileBearerAuthenticationMixin, viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for viewing and managing event-driven notifications.
    Staff receive alerts on test completions, QA approvals, and instrument calibrations.
    """
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.OrderingFilter]
    ordering = ['-created_at']

    def get_queryset(self):
        # Web bell and phone app ask for alerts every 20 s: a good moment to send due timer alerts.
        from laboratory.timers import fire_due_timers_safely
        fire_due_timers_safely()
        qs = Notification.objects.filter(recipient=self.request.user)
        unread = self.request.query_params.get('unread')
        if unread and unread.lower() in ('true', '1'):
            qs = qs.filter(is_read=False)
        return qs

    @action(detail=True, methods=['post'], url_path='read')
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        notification.is_read = True
        notification.read_at = timezone.now()
        notification.save(update_fields=['is_read', 'read_at'])
        return Response({"status": "marked_read", "id": str(notification.id)})

    # Used by the web notification bell (LIMSLayout): /notifications/unread-count/ and /mark-all-read/
    @action(detail=False, methods=['get'], url_path='unread-count')
    def unread_count(self, request):
        from laboratory.timers import fire_due_timers_safely
        fire_due_timers_safely()
        count = Notification.objects.filter(recipient=request.user, is_read=False).count()
        return Response({"unread_count": count})

    @action(detail=False, methods=['post'], url_path='mark-all-read')
    def mark_all_read(self, request):
        updated = Notification.objects.filter(recipient=request.user, is_read=False).update(
            is_read=True,
            read_at=timezone.now(),
        )
        return Response({"status": "marked_all_read", "count": updated})


class DevicePushTokenViewSet(MobileBearerAuthenticationMixin, viewsets.ModelViewSet):
    """
    Register or deactivate mobile Expo push tokens for the authenticated user.
    """
    serializer_class = DevicePushTokenSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return DevicePushToken.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        token = (request.data.get('token') or '').strip()
        platform = (request.data.get('platform') or 'android').strip()
        if not token:
            return Response({"detail": "Push token is required."}, status=status.HTTP_400_BAD_REQUEST)
        obj, _ = DevicePushToken.objects.update_or_create(
            token=token,
            defaults={'user': request.user, 'platform': platform, 'is_active': True},
        )
        return Response(DevicePushTokenSerializer(obj).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='unregister')
    def unregister(self, request):
        """Called at sign-out, so a shared phone stops receiving this user's alerts."""
        token = (request.data.get('token') or '').strip()
        count = DevicePushToken.objects.filter(user=request.user, token=token).update(is_active=False)
        return Response({"unregistered": count})

    @action(detail=False, methods=['post'], url_path='mark-all-read')
    def mark_all_read(self, request):
        now = timezone.now()
        updated = Notification.objects.filter(recipient=request.user, is_read=False).update(
            is_read=True,
            read_at=now,
        )
        return Response({"status": "marked_all_read", "count": updated})

    @action(detail=False, methods=['get'], url_path='unread-count')
    def unread_count(self, request):
        count = Notification.objects.filter(recipient=request.user, is_read=False).count()
        return Response({"unread_count": count})
