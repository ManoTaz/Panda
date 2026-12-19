"""Service layer for Windows discovery, audio control, music playback, and window management."""

from __future__ import annotations

from panda.services.app_discovery import (
    COMMON_APP_ALIASES,
    AppDiscoveryService,
    DiscoveredApp,
    generate_app_aliases,
)
from panda.services.audio_backend import (
    AudioBackendError,
    AudioControlBackend,
    AudioSessionNotFoundError,
    CtypesCoreAudioBackend,
    MediaKey,
    PycawAudioBackend,
    create_audio_backend,
    send_windows_media_key,
)
from panda.services.music_service import (
    SUPPORTED_AUDIO_EXTENSIONS,
    LocalMusicService,
    LocalTrack,
    SpotifyDesktopService,
    read_track_metadata,
)
from panda.services.window_manager import (
    MonitorInfo,
    Win32WindowManager,
    WindowInfo,
)

__all__ = [
    "AppDiscoveryService",
    "AudioBackendError",
    "AudioControlBackend",
    "AudioSessionNotFoundError",
    "COMMON_APP_ALIASES",
    "CtypesCoreAudioBackend",
    "DiscoveredApp",
    "LocalMusicService",
    "LocalTrack",
    "MediaKey",
    "MonitorInfo",
    "PycawAudioBackend",
    "SUPPORTED_AUDIO_EXTENSIONS",
    "SpotifyDesktopService",
    "Win32WindowManager",
    "WindowInfo",
    "create_audio_backend",
    "generate_app_aliases",
    "read_track_metadata",
    "send_windows_media_key",
]
