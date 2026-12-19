"""Deterministic audio, media key, local music, and Spotify Desktop actions."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services.audio_backend import (
    AudioBackendError,
    AudioControlBackend,
    AudioSessionNotFoundError,
    create_audio_backend,
)
from panda.services.music_service import LocalMusicService, SpotifyDesktopService


class SetVolumeArgs(BaseModel):
    """Arguments for `set_volume`."""

    model_config = ConfigDict(extra="forbid")
    level: int = Field(..., ge=0, le=100, description="Nível de volume principal entre 0 e 100.")


class ChangeVolumeArgs(BaseModel):
    """Arguments for `change_volume`."""

    model_config = ConfigDict(extra="forbid")
    delta: int = Field(
        ...,
        ge=-100,
        le=100,
        description="Variação relativa do volume principal (-100 a 100).",
    )


class MuteVolumeArgs(BaseModel):
    """Arguments for `mute_volume`."""

    model_config = ConfigDict(extra="forbid")
    mute: bool = Field(
        default=True,
        description="True para silenciar o áudio principal, False para reativar.",
    )


class SetAppVolumeArgs(BaseModel):
    """Arguments for `set_app_volume`."""

    model_config = ConfigDict(extra="forbid")
    app_name: str = Field(..., min_length=1, description="Nome do aplicativo em execução.")
    level: int = Field(..., ge=0, le=100, description="Nível de volume entre 0 e 100.")


class MuteAppArgs(BaseModel):
    """Arguments for `mute_app`."""

    model_config = ConfigDict(extra="forbid")
    app_name: str = Field(..., min_length=1, description="Nome do aplicativo em execução.")
    mute: bool = Field(
        default=True,
        description="True para silenciar o aplicativo, False para reativar o som.",
    )


class MediaControlArgs(BaseModel):
    """Arguments for `media_control`."""

    model_config = ConfigDict(extra="forbid")
    command: Literal["play", "pause", "play_pause", "next", "previous", "stop"] = Field(
        ...,
        description="Comando de mídia a executar.",
    )


class PlayMusicArgs(BaseModel):
    """Arguments for `play_music`."""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(
        ...,
        min_length=1,
        description="Nome da música, artista, álbum, playlist ou link do Spotify.",
    )
    playlist: bool = Field(default=False, description="Use true para tocar uma playlist da biblioteca do Spotify. Passe apenas o nome ou link em query.")
    service: Literal["spotify", "local"] | None = Field(
        default=None,
        description="Serviço desejado ('spotify' ou 'local'). Se omitido, usa a preferência padrão.",
    )


def _get_audio_backend(deps: ActionDependencies) -> AudioControlBackend:
    if deps.audio_backend is None:
        deps.audio_backend = create_audio_backend()
    return deps.audio_backend


def _get_local_music_service(deps: ActionDependencies) -> LocalMusicService:
    if deps.local_music_service is None:
        deps.local_music_service = LocalMusicService(deps.settings_repo)
    return deps.local_music_service


def _get_spotify_service(deps: ActionDependencies) -> SpotifyDesktopService:
    if deps.spotify_service is None:
        deps.spotify_service = SpotifyDesktopService(
            apps_repo=deps.apps_repo,
            window_manager=deps.window_manager,
        )
    return deps.spotify_service


def _resolve_app_aliases(deps: ActionDependencies, app_name: str) -> list[str]:
    if deps.apps_repo is None:
        return []
    try:
        reg = deps.apps_repo.get_by_name_or_alias(app_name)
    except Exception:
        return []
    if reg is None:
        return []
    candidates = [reg.name, Path(reg.executable_path).name, Path(reg.executable_path).stem, *reg.aliases]
    return [c for c in candidates if c]


_MEDIA_COMMAND_PTBR: dict[str, str] = {
    "play": "Reprodução iniciada/retomada.",
    "pause": "Reprodução pausada.",
    "play_pause": "Reprodução alternada entre tocar e pausar.",
    "next": "Avançando para a próxima faixa.",
    "previous": "Voltando para a faixa anterior.",
    "stop": "Reprodução parada.",
}


def register_audio_media_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Register audio volume, per-app mixer, media key, and music playback actions."""

    def handle_set_volume(args: SetVolumeArgs) -> ActionResult:
        backend = _get_audio_backend(deps)
        try:
            applied = backend.set_master_volume(args.level)
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="audio_backend_error",
                message=f"Não foi possível ajustar o volume principal: {exc}",
            )
        return ActionResult(
            success=True,
            message=f"Volume principal ajustado para {applied}%.",
            data={"level": applied},
        )

    def handle_change_volume(args: ChangeVolumeArgs) -> ActionResult:
        backend = _get_audio_backend(deps)
        try:
            applied = backend.change_master_volume(args.delta)
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="audio_backend_error",
                message=f"Não foi possível alterar o volume principal: {exc}",
            )
        direction = "aumentado" if args.delta >= 0 else "diminuído"
        return ActionResult(
            success=True,
            message=f"Volume {direction} para {applied}%.",
            data={"delta": args.delta, "level": applied},
        )

    def handle_mute_volume(args: MuteVolumeArgs) -> ActionResult:
        backend = _get_audio_backend(deps)
        try:
            muted = backend.set_master_mute(args.mute)
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="audio_backend_error",
                message=f"Não foi possível alterar o mudo do sistema: {exc}",
            )
        msg = "Áudio principal silenciado." if muted else "Áudio principal reativado."
        return ActionResult(
            success=True,
            message=msg,
            data={"muted": muted},
        )

    def handle_set_app_volume(args: SetAppVolumeArgs) -> ActionResult:
        backend = _get_audio_backend(deps)
        aliases = _resolve_app_aliases(deps, args.app_name)
        try:
            applied = backend.set_app_volume(args.app_name, args.level, aliases=aliases)
        except AudioSessionNotFoundError as exc:
            return ActionResult(
                success=False,
                error_code="audio_session_not_found",
                message=str(exc),
            )
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="audio_backend_error",
                message=f"Não foi possível ajustar o volume de '{args.app_name}': {exc}",
            )
        return ActionResult(
            success=True,
            message=f"Volume de '{args.app_name}' ajustado para {applied}%.",
            data={"app_name": args.app_name, "level": applied},
            context_updates={"last_app": args.app_name},
        )

    def handle_mute_app(args: MuteAppArgs) -> ActionResult:
        backend = _get_audio_backend(deps)
        aliases = _resolve_app_aliases(deps, args.app_name)
        try:
            muted = backend.set_app_mute(args.app_name, args.mute, aliases=aliases)
        except AudioSessionNotFoundError as exc:
            return ActionResult(
                success=False,
                error_code="audio_session_not_found",
                message=str(exc),
            )
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="audio_backend_error",
                message=f"Não foi possível silenciar '{args.app_name}': {exc}",
            )
        msg = (
            f"Aplicativo '{args.app_name}' silenciado."
            if muted
            else f"Som de '{args.app_name}' reativado."
        )
        return ActionResult(
            success=True,
            message=msg,
            data={"app_name": args.app_name, "muted": muted},
            context_updates={"last_app": args.app_name},
        )

    def handle_media_control(args: MediaControlArgs) -> ActionResult:
        local_music = _get_local_music_service(deps)
        if local_music.is_active():
            return local_music.control(args.command)

        backend = _get_audio_backend(deps)
        try:
            backend.send_media_key(args.command)
        except AudioBackendError as exc:
            return ActionResult(
                success=False,
                error_code="media_key_error",
                message=f"Não foi possível enviar o comando de mídia '{args.command}': {exc}",
            )
        return ActionResult(
            success=True,
            message=_MEDIA_COMMAND_PTBR.get(args.command, f"Comando de mídia '{args.command}' enviado."),
            data={"command": args.command, "target": "system_media_key"},
        )

    def handle_play_music(args: PlayMusicArgs) -> ActionResult:
        chosen_service = args.service
        if chosen_service is None and (args.playlist or args.query.strip().lower().startswith(
            ("spotify:playlist:", "https://open.spotify.com/playlist/")
        )):
            chosen_service = "spotify"
        if chosen_service is None:
            prefs = deps.settings_repo.get_preferences()
            raw_default = str(prefs.get("default_music_service", "spotify")).strip().casefold()
            if raw_default in ("spotify", "local"):
                chosen_service = raw_default  # type: ignore[assignment]
            else:
                return ActionResult(
                    success=False,
                    error_code="invalid_music_service",
                    message=f"Serviço de música padrão inválido nas configurações: '{raw_default}'.",
                )

        if chosen_service == "local":
            local_music = _get_local_music_service(deps)
            result = local_music.play_query(args.query)
        else:
            spotify = _get_spotify_service(deps)
            result = spotify.play_query(args.query, playlist=True) if args.playlist else spotify.play_query(args.query)

        if result.success:
            merged_updates = dict(result.context_updates)
            merged_updates["last_app"] = chosen_service
            merged_updates["last_music_query"] = args.query
            return result.model_copy(update={"context_updates": merged_updates})
        return result

    registry.register(
        name="set_volume",
        description="Define o volume principal do Windows para um valor entre 0 e 100.",
        args_model=SetVolumeArgs,
        handler=handle_set_volume,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="change_volume",
        description="Aumenta ou diminui o volume principal do Windows de forma relativa (-100 a 100).",
        args_model=ChangeVolumeArgs,
        handler=handle_change_volume,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="mute_volume",
        description="Silencia ou reativa o áudio principal do Windows.",
        args_model=MuteVolumeArgs,
        handler=handle_mute_volume,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="set_app_volume",
        description="Ajusta o volume (0 a 100) de um aplicativo específico em execução.",
        args_model=SetAppVolumeArgs,
        handler=handle_set_app_volume,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="mute_app",
        description="Silencia ou reativa o áudio de um aplicativo específico.",
        args_model=MuteAppArgs,
        handler=handle_mute_app,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="media_control",
        description="Controla a reprodução de mídia atual (play, pause, play_pause, next, previous, stop).",
        args_model=MediaControlArgs,
        handler=handle_media_control,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )
    registry.register(
        name="play_music",
        description="Toca música ou artista. Para playlists do Spotify, use playlist=true e o nome da lista em query.",
        args_model=PlayMusicArgs,
        handler=handle_play_music,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="audio",
    )


__all__ = ["register_audio_media_actions"]
