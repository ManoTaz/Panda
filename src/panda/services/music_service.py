"""Music playback services for local audio files and Spotify Desktop."""

from __future__ import annotations

import importlib
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Literal, Sequence
from urllib.parse import quote, urlsplit

import mutagen
from panda.services.spotify_oauth import SpotifyOAuthError
from pydantic import BaseModel, Field

from panda.registry.schema import ActionResult
from panda.storage.repositories import AppsRepo, SettingsRepo, normalize_text

logger = logging.getLogger("panda.services.music_service")

SUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".wav", ".ogg", ".flac", ".m4a"}
)

_SPOTIFY_URI_RE = re.compile(
    r"^spotify:(track|album|artist|playlist|show|episode|search):[A-Za-z0-9_%\-.:+]+$"
)


class LocalTrack(BaseModel):
    """Metadata for an indexed local audio file."""

    path: Path
    title: str
    artist: str = ""
    album: str = ""
    normalized_title: str = ""
    normalized_artist: str = ""
    normalized_stem: str = ""


def _extract_tag(tags: Any, key: str) -> str:
    if tags is None:
        return ""
    try:
        value = tags.get(key)
    except Exception:
        return ""
    if isinstance(value, (list, tuple)):
        return str(value[0]).strip() if value else ""
    if value is None:
        return ""
    return str(value).strip()


def read_track_metadata(path: Path) -> LocalTrack:
    """Read ID3/audio metadata using ``mutagen``, falling back cleanly to filename stem."""
    stem = path.stem.strip() or path.name
    title = ""
    artist = ""
    album = ""

    try:
        audio = mutagen.File(path, easy=True)
    except Exception as exc:
        logger.debug("Falha ao ler metadados com mutagen em '%s': %s", path, exc)
        audio = None

    if audio is not None:
        title = _extract_tag(audio, "title")
        artist = _extract_tag(audio, "artist")
        album = _extract_tag(audio, "album")

    effective_title = title or stem
    return LocalTrack(
        path=path,
        title=effective_title,
        artist=artist,
        album=album,
        normalized_title=normalize_text(effective_title),
        normalized_artist=normalize_text(artist),
        normalized_stem=normalize_text(stem),
    )


class LocalMusicService:
    """Local music scanner and player backed by ``mutagen`` + ``pygame.mixer``.

    Nota importante de ciclo de vida:
    A reprodução via ``pygame.mixer`` ocorre dentro do processo atual do Panda.
    Em execuções CLI pontuais (``python -m panda --text "..."``), o áudio é
    interrompido quando o processo encerra ao final do comando. Em sessões
    interativas contínuas ou na interface gráfica/bandeja (Milestone 3), a
    reprodução permanece ativa em segundo plano e responde a ``media_control``.
    """

    def __init__(
        self,
        settings_repo: SettingsRepo | None = None,
        *,
        music_dirs: Sequence[str | Path] | None = None,
        mixer: Any | None = None,
    ) -> None:
        self._settings_repo = settings_repo
        self._explicit_dirs = [Path(d).expanduser() for d in music_dirs] if music_dirs is not None else None
        self._mixer = mixer
        self._mixer_initialized = False
        self._playlist: list[LocalTrack] = []
        self._current_index: int = -1
        self._state: Literal["idle", "playing", "paused", "stopped"] = "idle"

    @property
    def state(self) -> str:
        return self._state

    @property
    def current_track(self) -> LocalTrack | None:
        if 0 <= self._current_index < len(self._playlist):
            return self._playlist[self._current_index]
        return None

    def is_active(self) -> bool:
        """Return True while a local track is currently playing or paused."""
        return self._state in ("playing", "paused") and self.current_track is not None

    def get_music_dirs(self) -> list[Path]:
        """Resolve configured local music directories."""
        if self._explicit_dirs is not None:
            return list(self._explicit_dirs)
        if self._settings_repo is None:
            return []
        prefs = self._settings_repo.get_preferences()
        raw_dirs = prefs.get("local_music_dirs", [])
        if not isinstance(raw_dirs, list):
            return []
        return [Path(str(item)).expanduser() for item in raw_dirs if str(item).strip()]

    def scan_tracks(self) -> list[LocalTrack]:
        """Scan configured directories recursively for supported audio files."""
        tracks: list[LocalTrack] = []
        seen_paths: set[Path] = set()

        for base_dir in self.get_music_dirs():
            if not base_dir.exists() or not base_dir.is_dir():
                continue
            for entry in sorted(base_dir.rglob("*")):
                if not entry.is_file():
                    continue
                if entry.suffix.lower() not in SUPPORTED_AUDIO_EXTENSIONS:
                    continue
                resolved = entry.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                tracks.append(read_track_metadata(resolved))

        tracks.sort(key=lambda t: (t.normalized_title, str(t.path).casefold()))
        return tracks

    def _ensure_mixer(self) -> Any:
        if self._mixer is None:
            pygame = importlib.import_module("pygame")
            self._mixer = pygame.mixer
        if not self._mixer_initialized:
            get_init = getattr(self._mixer, "get_init", None)
            already_init = bool(get_init()) if callable(get_init) else False
            if not already_init:
                self._mixer.init()
            self._mixer_initialized = True
        return self._mixer

    @staticmethod
    def _score_track(track: LocalTrack, norm_query: str, query_tokens: list[str]) -> int:
        if not norm_query:
            return 0
        combined = " ".join(part for part in (track.normalized_artist, track.normalized_title) if part)
        if track.normalized_title == norm_query or track.normalized_stem == norm_query:
            return 100
        if combined and combined == norm_query:
            return 95
        if norm_query in track.normalized_title or norm_query in track.normalized_stem:
            return 80
        if combined and norm_query in combined:
            return 70
        if track.normalized_artist and norm_query in track.normalized_artist:
            return 60
        if query_tokens and all(
            token in combined or token in track.normalized_stem for token in query_tokens
        ):
            return 50
        return 0

    def find_best_match(
        self,
        query: str,
        tracks: Sequence[LocalTrack] | None = None,
    ) -> tuple[int, LocalTrack] | None:
        """Find the highest-scoring track matching `query` (accent-insensitive)."""
        norm_query = normalize_text(query)
        if not norm_query:
            return None
        catalog = list(tracks) if tracks is not None else self.scan_tracks()
        tokens = norm_query.split()

        best_idx = -1
        best_score = 0
        for idx, track in enumerate(catalog):
            score = self._score_track(track, norm_query, tokens)
            if score > best_score:
                best_score = score
                best_idx = idx

        if best_idx == -1:
            return None
        return best_idx, catalog[best_idx]

    def _play_index(self, index: int) -> ActionResult:
        if not self._playlist or not (0 <= index < len(self._playlist)):
            return ActionResult(
                success=False,
                error_code="no_track_loaded",
                message="Nenhuma faixa local disponível para reprodução.",
            )

        track = self._playlist[index]
        try:
            mixer = self._ensure_mixer()
            mixer.music.load(str(track.path))
            mixer.music.play()
        except Exception as exc:
            self._state = "stopped"
            return ActionResult(
                success=False,
                error_code="audio_device_unavailable",
                message=(
                    f"Não foi possível reproduzir '{track.title}' no dispositivo de áudio local: {exc}"
                ),
            )

        self._current_index = index
        self._state = "playing"
        artist_suffix = f" — {track.artist}" if track.artist else ""
        return ActionResult(
            success=True,
            message=f"Tocando música local: {track.title}{artist_suffix}.",
            data={
                "service": "local",
                "title": track.title,
                "artist": track.artist,
                "album": track.album,
                "path": str(track.path),
                "state": self._state,
            },
        )

    def play_query(self, query: str) -> ActionResult:
        """Search configured local music directories and start playing the best match."""
        dirs = self.get_music_dirs()
        if not dirs:
            return ActionResult(
                success=False,
                error_code="no_music_dirs",
                message=(
                    "Nenhuma pasta de música local está configurada. "
                    "Adicione suas pastas de música nas Preferências do Panda."
                ),
            )

        tracks = self.scan_tracks()
        if not tracks:
            return ActionResult(
                success=False,
                error_code="no_local_tracks",
                message="Nenhum arquivo de música encontrado nas pastas locais configuradas.",
            )

        matched = self.find_best_match(query, tracks)
        if matched is None:
            return ActionResult(
                success=False,
                error_code="track_not_found",
                message=f"Não encontrei nenhuma música local correspondente a '{query}'.",
            )

        idx, _ = matched
        self._playlist = tracks
        return self._play_index(idx)

    def control(self, command: str) -> ActionResult:
        """Control local playback (`play`, `pause`, `play_pause`, `next`, `previous`, `stop`)."""
        track = self.current_track
        if track is None or not self._playlist:
            return ActionResult(
                success=False,
                error_code="no_active_local_track",
                message="Nenhuma música local está carregada no momento.",
            )

        try:
            mixer = self._ensure_mixer()
        except Exception as exc:
            return ActionResult(
                success=False,
                error_code="audio_device_unavailable",
                message=f"Dispositivo de áudio local indisponível: {exc}",
            )

        if command == "play":
            if self._state == "paused":
                mixer.music.unpause()
                self._state = "playing"
                return ActionResult(
                    success=True,
                    message=f"Retomando '{track.title}'.",
                    data={"service": "local", "title": track.title, "state": self._state},
                )
            if self._state == "playing":
                return ActionResult(
                    success=True,
                    message=f"'{track.title}' já está tocando.",
                    data={"service": "local", "title": track.title, "state": self._state},
                )
            return self._play_index(self._current_index)

        if command == "pause":
            if self._state == "playing":
                mixer.music.pause()
                self._state = "paused"
                return ActionResult(
                    success=True,
                    message=f"Música '{track.title}' pausada.",
                    data={"service": "local", "title": track.title, "state": self._state},
                )
            return ActionResult(
                success=True,
                message=f"'{track.title}' já está pausada.",
                data={"service": "local", "title": track.title, "state": self._state},
            )

        if command == "play_pause":
            if self._state == "playing":
                mixer.music.pause()
                self._state = "paused"
                return ActionResult(
                    success=True,
                    message=f"Música '{track.title}' pausada.",
                    data={"service": "local", "title": track.title, "state": self._state},
                )
            if self._state == "paused":
                mixer.music.unpause()
                self._state = "playing"
                return ActionResult(
                    success=True,
                    message=f"Retomando '{track.title}'.",
                    data={"service": "local", "title": track.title, "state": self._state},
                )
            return self._play_index(self._current_index)

        if command == "stop":
            mixer.music.stop()
            self._state = "stopped"
            return ActionResult(
                success=True,
                message=f"Reprodução de '{track.title}' parada.",
                data={"service": "local", "title": track.title, "state": self._state},
            )

        if command == "next":
            next_idx = (self._current_index + 1) % len(self._playlist)
            return self._play_index(next_idx)

        if command == "previous":
            prev_idx = (self._current_index - 1) % len(self._playlist)
            return self._play_index(prev_idx)

        return ActionResult(
            success=False,
            error_code="invalid_media_command",
            message=f"Comando de mídia desconhecido: '{command}'.",
        )


def _safe_is_file(path: Path) -> bool:
    """Verifica se `path` é um arquivo sem propagar `PermissionError`/`OSError`."""
    try:
        return path.is_file()
    except OSError:
        return False


class SpotifyDesktopService:
    """Launcher/URI integration for Spotify Desktop on Windows.

    Limitação técnica documentada (R5):
    O cliente desktop do Spotify não oferece API local oficial para iniciar a
    reprodução automática de uma faixa arbitrária a partir de texto sem
    autenticação OAuth na Spotify Web API. Por isso, este serviço localiza o
    ``Spotify.exe`` (ou usa o manipulador de protocolo ``spotify:``) e abre a
    URI ``spotify:search:<consulta>`` (ou uma URI direta ``spotify:track:...``
    quando fornecida), sem simular cliques frágeis de mouse ou OCR.
    """

    def __init__(
        self,
        apps_repo: AppsRepo | None = None,
        window_manager: Any | None = None,
        *,
        launcher: Callable[[list[str]], Any] | None = None,
        uri_opener: Callable[[str], Any] | None = None,
        oauth_client: Any | None = None,
    ) -> None:
        self._apps_repo = apps_repo
        self._window_manager = window_manager
        self._launcher = launcher
        self._uri_opener = uri_opener
        self._oauth_client = oauth_client

    def find_executable(self) -> Path | None:
        """Locate ``Spotify.exe`` via registered apps, AppData, WindowsApps, or PATH."""
        if self._apps_repo is not None:
            try:
                registered = self._apps_repo.get_by_name_or_alias("spotify")
                if registered is not None:
                    candidate = Path(registered.executable_path)
                    if _safe_is_file(candidate):
                        return candidate
            except Exception as exc:
                logger.debug("Erro ao consultar AppsRepo para Spotify: %s", exc)

        candidates: list[Path] = []
        appdata = os.environ.get("APPDATA", "").strip()
        localappdata = os.environ.get("LOCALAPPDATA", "").strip()
        if appdata:
            candidates.append(Path(appdata) / "Spotify" / "Spotify.exe")
        if localappdata:
            candidates.append(
                Path(localappdata) / "Microsoft" / "WindowsApps" / "Spotify.exe"
            )
            candidates.append(Path(localappdata) / "Spotify" / "Spotify.exe")

        for path in candidates:
            if _safe_is_file(path):
                return path

        for cmd_name in ("Spotify.exe", "spotify"):
            which_path = shutil.which(cmd_name)
            if which_path:
                resolved = Path(which_path)
                if _safe_is_file(resolved):
                    return resolved

        return None

    @staticmethod
    def build_uri(query: str) -> tuple[str, bool]:
        """Build a safe ``spotify:`` URI and indicate whether it targets a direct item."""
        cleaned = " ".join(str(query).split()).strip()
        if not cleaned or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
            raise ValueError("Consulta de música vazia ou inválida.")

        lowered = cleaned.casefold()
        if lowered.startswith("spotify:"):
            if not _SPOTIFY_URI_RE.match(cleaned):
                raise ValueError(f"URI do Spotify inválida ou não permitida: '{cleaned}'.")
            is_direct = not lowered.startswith("spotify:search:")
            return cleaned, is_direct

        if lowered.startswith(("https://open.spotify.com/", "http://open.spotify.com/")):
            parsed = urlsplit(cleaned)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] in {
                "track",
                "album",
                "artist",
                "playlist",
                "show",
                "episode",
            }:
                item_id = parts[1].split("?")[0]
                if re.match(r"^[A-Za-z0-9]+$", item_id):
                    return f"spotify:{parts[0]}:{item_id}", True

        encoded = quote(cleaned, safe="")
        return f"spotify:search:{encoded}", False

    def _focus_spotify_window(self) -> None:
        if self._window_manager is None:
            return
        focus_fn = getattr(self._window_manager, "focus_window", None)
        list_fn = getattr(self._window_manager, "list_windows", None)
        if not callable(focus_fn):
            return
        try:
            if callable(list_fn):
                for win in list_fn():
                    proc = normalize_text(getattr(win, "process_name", "") or "")
                    title = normalize_text(getattr(win, "title", "") or "")
                    if "spotify" in proc or "spotify" in title:
                        focus_fn(win.hwnd)
                        return
            else:
                focus_fn("spotify")
        except Exception as exc:
            logger.debug("Não foi possível focar a janela do Spotify agora: %s", exc)

    def play_query(self, query: str, *, playlist: bool = False) -> ActionResult:
        """Open a Spotify Desktop search or direct URI safely without shell=True."""
        try:
            uri, is_direct = self.build_uri(query)
        except ValueError as exc:
            return ActionResult(
                success=False,
                error_code="invalid_music_query",
                message=str(exc),
            )

        playlist = playlist or uri.startswith("spotify:playlist:")
        if playlist and is_direct and not uri.startswith("spotify:playlist:"):
            return ActionResult(success=False, error_code="invalid_playlist", message="Informe um link de playlist.")
        exe_path = self.find_executable()

        def play():
            if playlist:
                return self._oauth_client.search_and_play(uri if is_direct else query, playlist=True)
            return self._oauth_client.search_and_play(query)

        reason = "Conecte o Spotify em Preferências para reproduzir músicas."
        if (playlist or not is_direct) and self._oauth_client is not None and self._oauth_client.is_connected():
            try:
                label, played_uri = play()
                return ActionResult(
                    success=True,
                    message=f"Tocando '{label}' no Spotify.",
                    data={
                        "service": "spotify",
                        "query": query,
                        "uri": played_uri,
                        "direct_uri": True,
                        "launched_via": "spotify_web_api",
                    },
                )
            except Exception as exc:
                err_text = str(exc)
                reason = err_text if isinstance(exc, SpotifyOAuthError) else "Falha na comunicação com o Spotify."
                if "Nenhum dispositivo Spotify ativo" in err_text and exe_path is not None:
                    try:
                        if self._launcher is not None:
                            self._launcher([str(exe_path)])
                        else:
                            subprocess.Popen([str(exe_path)], shell=False)
                        time.sleep(2.5)
                        label, played_uri = play()
                        return ActionResult(
                            success=True,
                            message=f"Tocando '{label}' no Spotify.",
                            data={
                                "service": "spotify",
                                "query": query,
                                "uri": played_uri,
                                "direct_uri": True,
                                "launched_via": "spotify_web_api",
                            },
                        )
                    except Exception as retry_exc:
                        if isinstance(retry_exc, SpotifyOAuthError):
                            reason = str(retry_exc)

        if playlist:
            return ActionResult(success=False, error_code="spotify_playlist_failed", message=reason)

        launched_via = ""

        try:
            if not is_direct and (self._uri_opener or (sys.platform == "win32" and not self._launcher)):
                try:
                    (self._uri_opener or os.startfile)(uri)
                    launched_via = "protocol_handler"
                except OSError:
                    if exe_path is None:
                        raise
            if not launched_via and exe_path is not None:
                cmd = [str(exe_path), uri]
                if self._launcher is not None:
                    self._launcher(cmd)
                else:
                    subprocess.Popen(cmd, shell=False)
                launched_via = str(exe_path)
            elif not launched_via:
                if self._uri_opener is not None:
                    self._uri_opener(uri)
                elif sys.platform == "win32":
                    os.startfile(uri)  # type: ignore[attr-defined]
                else:
                    raise FileNotFoundError(
                        "Spotify.exe não encontrado e protocolo spotify: indisponível fora do Windows."
                    )
                launched_via = "protocol_handler"
        except Exception as exc:
            return ActionResult(
                success=False,
                error_code="spotify_launch_failed",
                message=(
                    f"Não foi possível abrir '{query}' no Spotify Desktop: {exc}"
                ),
            )

        self._focus_spotify_window()

        if is_direct:
            msg = f"Abrindo '{query}' diretamente no Spotify Desktop."
        else:
            msg = f"Enviei a busca por '{query}' ao Spotify, mas não iniciei a reprodução. {reason}"

        return ActionResult(
            success=True,
            message=msg,
            data={
                "service": "spotify",
                "query": query,
                "uri": uri,
                "direct_uri": is_direct,
                "launched_via": launched_via,
            },
        )


__all__ = [
    "LocalMusicService",
    "LocalTrack",
    "SUPPORTED_AUDIO_EXTENSIONS",
    "SpotifyDesktopService",
    "read_track_metadata",
]
