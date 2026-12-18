from django.apps import AppConfig

class WorkOrdersConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'work_orders'
    verbose_name = 'Laboratory Work Orders & Test Assignments'

    def ready(self):
        # Keeps test assignment / work order status in step with test runs and results.
        from . import progress  # noqa: F401
