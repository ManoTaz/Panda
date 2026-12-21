"""As 7 telas obrigatórias da interface gráfica do Panda."""

from panda.gui.views.apps_view import AppsView
from panda.gui.views.history_view import HistoryView
from panda.gui.views.knowledge_view import KnowledgeView
from panda.gui.views.preferences_view import PreferencesView
from panda.gui.views.routines_view import RoutinesView
from panda.gui.views.sites_view import SitesView
from panda.gui.views.status_view import STATE_LABELS_PTBR, StatusView
from panda.gui.views.voice_ai_settings_view import VoiceAISettingsView

__all__ = [
    "AppsView",
    "HistoryView",
    "KnowledgeView",
    "PreferencesView",
    "RoutinesView",
    "STATE_LABELS_PTBR",
    "SitesView",
    "StatusView",
    "VoiceAISettingsView",
]
