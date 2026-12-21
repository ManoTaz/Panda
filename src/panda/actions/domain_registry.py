"""Milestone 2 domain action registration wiring all deterministic Windows modules."""

from __future__ import annotations

from panda.actions.apps import register_apps_actions
from panda.actions.audio_media import register_audio_media_actions
from panda.actions.documents import register_documents_actions
from panda.actions.focus import register_focus_actions
from panda.actions.memories import register_memories_actions
from panda.actions.reminders import register_reminders_actions
from panda.actions.internet import register_internet_actions
from panda.actions.routines import register_routines_actions
from panda.actions.system import register_system_actions
from panda.actions.ui_universal import register_ui_universal_actions
from panda.actions.windows import register_windows_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.audio_backend import create_audio_backend
from panda.services.music_service import LocalMusicService, SpotifyDesktopService
from panda.services.spotify_oauth import SpotifyOAuthClient
from panda.services.window_manager import Win32WindowManager


def ensure_default_services(deps: ActionDependencies) -> ActionDependencies:
    """Lazily populate missing runtime service handles on `deps` without overwriting mocks."""
    if deps.window_manager is None:
        deps.window_manager = Win32WindowManager()
    if deps.audio_backend is None:
        deps.audio_backend = create_audio_backend()
    if deps.local_music_service is None:
        deps.local_music_service = LocalMusicService(deps.settings_repo)
    if deps.spotify_service is None:
        oauth_client = None
        if deps.config is not None:
            oauth_client = SpotifyOAuthClient(
                deps.config.data_dir,
                client_id=deps.config.spotify_client_id,
                redirect_uri=deps.config.spotify_redirect_uri,
            )
        deps.spotify_service = SpotifyDesktopService(
            apps_repo=deps.apps_repo,
            window_manager=deps.window_manager,
            oauth_client=oauth_client,
        )
    return deps


def register_domain_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Register all Milestone 2 domain actions (`apps`, `internet`, `windows`, `system`, `audio_media`, `routines`)."""
    ensure_default_services(deps)

    register_apps_actions(registry, deps)
    register_internet_actions(registry, deps)
    register_windows_actions(registry, deps)
    register_system_actions(registry, deps)
    register_audio_media_actions(registry, deps)
    register_documents_actions(registry, deps)
    register_focus_actions(registry, deps)
    register_memories_actions(registry, deps)
    register_reminders_actions(registry, deps)
    register_ui_universal_actions(registry, deps)
    register_routines_actions(registry, deps)


__all__ = ["ensure_default_services", "register_domain_actions"]
