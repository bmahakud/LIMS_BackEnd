from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import PublicInquiryView, NotificationViewSet, DevicePushTokenViewSet

router = DefaultRouter()
router.register(r'notifications', NotificationViewSet, basename='notification')
router.register(r'push-tokens', DevicePushTokenViewSet, basename='push-token')

urlpatterns = [
    path('inquiries/', PublicInquiryView.as_view(), name='public-inquiry-create'),
    path('', include(router.urls)),
]
