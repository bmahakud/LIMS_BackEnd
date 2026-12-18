from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import TestRunViewSet, MeasurementViewSet, ResultViewSet, RetestRequestViewSet
from .bridge_views import BridgeIngestView, BridgeStatusView

router = DefaultRouter()
router.register(r'runs', TestRunViewSet, basename='test-run')
router.register(r'measurements', MeasurementViewSet, basename='measurement')
router.register(r'entries', ResultViewSet, basename='result')
router.register(r'retests', RetestRequestViewSet, basename='retest-request')

urlpatterns = [
    path('bridge/status/', BridgeStatusView.as_view(), name='bridge-status'),
    path('bridge/ingest/', BridgeIngestView.as_view(), name='bridge-ingest'),
    path('', include(router.urls)),
]
