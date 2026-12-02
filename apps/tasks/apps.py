from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class TasksConfig(AppConfig):
    name = "apps.tasks"
    verbose_name = _("Tasks")

    def ready(self) -> None:
        # Nothing below imports this app: it plugs into the menu, the home page,
        # the student / group / application cards and the realtime topics.
        from . import bulk, interaction_cards, registration
        from .timeline import register_tasks_timeline

        registration.register()
        interaction_cards.register()
        register_tasks_timeline()
        bulk.register()
