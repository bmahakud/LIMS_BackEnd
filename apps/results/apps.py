from django.apps import AppConfig

class ResultsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'results'
    verbose_name = 'Scientific Results, Metrology & Calculations'

    def ready(self):
        from . import supersede  # noqa: F401  (registers the re-entry signal)
