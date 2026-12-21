"""Cliente OAuth 2.0 (PKCE) e Web API do Spotify para reprodução automática."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import webbrowser
import unicodedata
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
PLAYLIST_SCOPES = {"playlist-read-private", "playlist-read-collaborative"}
SPOTIFY_SCOPES = "user-modify-playback-state user-read-playback-state " + " ".join(sorted(PLAYLIST_SCOPES))


def _playlist_key(name: str) -> str:
    folded = unicodedata.normalize("NFD", name.casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", plain))



class SpotifyOAuthError(RuntimeError):
    """Erro de autenticação ou chamada à Web API do Spotify."""


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class SpotifyOAuthClient:
    """Gerencia autenticação PKCE local e chamadas `search`/`play` na Spotify Web API."""

    def __init__(
        self,
        data_dir: Path,
        *,
        client_id: str = "",
        redirect_uri: str = "http://127.0.0.1:8888/callback",
        transport: httpx.BaseTransport | None = None,
        url_opener: Callable[[str], Any] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.tokens_path = self.data_dir / "spotify_tokens.json"
        self.client_id = client_id.strip()
        self.redirect_uri = redirect_uri.strip() or "http://127.0.0.1:8888/callback"
        self._transport = transport
        self._url_opener = url_opener or webbrowser.open
        self._lock = threading.Lock()

    def update_credentials(self, client_id: str, redirect_uri: str) -> None:
        with self._lock:
            self.client_id = client_id.strip()
            self.redirect_uri = redirect_uri.strip() or "http://127.0.0.1:8888/callback"

    def _build_client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": 15.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _load_tokens(self) -> dict[str, Any]:
        if not self.tokens_path.is_file():
            return {}
        try:
            data = json.loads(self.tokens_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_tokens(self, tokens: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.tokens_path.write_text(
            json.dumps(tokens, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def clear_tokens(self) -> None:
        if self.tokens_path.is_file():
            self.tokens_path.unlink(missing_ok=True)

    def is_connected(self) -> bool:
        if not self.client_id:
            return False
        tokens = self._load_tokens()
        return tokens.get("client_id") == self.client_id and bool(
            tokens.get("refresh_token") or tokens.get("access_token")
        )

    def authorize_interactive(self, timeout_s: float = 120.0) -> bool:
        """Abre o navegador para login OAuth PKCE e captura o código no callback local."""
        if not self.client_id:
            raise SpotifyOAuthError("Informe o Client ID do Spotify antes de conectar.")

        parsed = urlsplit(self.redirect_uri)
        host = (parsed.hostname or "127.0.0.1").strip()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError(
                f"redirect_uri do Spotify deve usar host loopback (127.0.0.1, localhost ou ::1); recebido '{host}'."
            )
        port = parsed.port or 8888
        expected_path = parsed.path or "/callback"

        verifier, challenge = _generate_pkce_pair()
        state = secrets.token_urlsafe(24)

        result_box: dict[str, str] = {}
        done_event = threading.Event()

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                req = urlsplit(self.path)
                if req.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return

                qs = parse_qs(req.query)
                if "error" in qs:
                    result_box["error"] = qs["error"][0]
                elif "code" in qs:
                    result_box["code"] = qs["code"][0]
                    result_box["state"] = qs.get("state", [""])[0]

                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                body = (
                    "<html><body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;"
                    "text-align:center;padding-top:60px;'>"
                    "<h2>Spotify conectado ao Panda!</h2>"
                    "<p>Você já pode fechar esta aba e voltar ao assistente.</p>"
                    "</body></html>"
                )
                self.wfile.write(body.encode("utf-8"))
                done_event.set()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                del format, args

        try:
            server = HTTPServer((host, port), _CallbackHandler)
        except OSError as exc:
            raise SpotifyOAuthError(
                f"Não foi possível abrir o servidor local em {host}:{port}: {exc}"
            ) from exc

        server.timeout = 0.5
        params = urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "scope": SPOTIFY_SCOPES,
                "state": state,
            }
        )
        auth_url = f"{SPOTIFY_AUTH_URL}?{params}"

        def _serve() -> None:
            deadline = time.monotonic() + timeout_s
            while not done_event.is_set() and time.monotonic() < deadline:
                server.handle_request()

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        try:
            self._url_opener(auth_url)
            if not done_event.wait(timeout=timeout_s):
                raise SpotifyOAuthError("Tempo esgotado aguardando autorização no navegador.")
        finally:
            server.server_close()

        if "error" in result_box:
            raise SpotifyOAuthError(f"Autorização negada pelo Spotify: {result_box['error']}")
        if result_box.get("state") != state or "code" not in result_box:
            raise SpotifyOAuthError("Resposta OAuth inválida ou estado divergente.")

        with self._build_client() as client:
            resp = client.post(
                SPOTIFY_TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "grant_type": "authorization_code",
                    "code": result_box["code"],
                    "redirect_uri": self.redirect_uri,
                    "code_verifier": verifier,
                },
            )
        if resp.status_code >= 400:
            raise SpotifyOAuthError(
                f"Falha ao obter token do Spotify (HTTP {resp.status_code}): {resp.text}"
            )

        payload = resp.json()
        expires_in = float(payload.get("expires_in", 3600))
        self._save_tokens(
            {
                "client_id": self.client_id,
                "access_token": payload["access_token"],
                "scope": payload.get("scope", SPOTIFY_SCOPES),
                "refresh_token": payload.get("refresh_token", ""),
                "expires_at": time.time() + expires_in,
            }
        )
        return True

    def get_valid_access_token(self) -> str:
        with self._lock:
            tokens = self._load_tokens()
            if not self.client_id or tokens.get("client_id") != self.client_id:
                raise SpotifyOAuthError("Spotify não está conectado. Conecte na aba Preferências.")

            access_token = str(tokens.get("access_token") or "")
            expires_at = float(tokens.get("expires_at") or 0.0)
            if access_token and expires_at > time.time() + 30.0:
                return access_token

            refresh_token = str(tokens.get("refresh_token") or "")
            if not refresh_token:
                raise SpotifyOAuthError("Sessão do Spotify expirada. Reconecte na aba Preferências.")

            with self._build_client() as client:
                resp = client.post(
                    SPOTIFY_TOKEN_URL,
                    data={
                        "client_id": self.client_id or str(tokens.get("client_id") or ""),
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                )
            if resp.status_code >= 400:
                raise SpotifyOAuthError(
                    f"Falha ao renovar token do Spotify (HTTP {resp.status_code}). Reconecte em Preferências."
                )

            payload = resp.json()
            new_access = str(payload["access_token"])
            new_refresh = str(payload.get("refresh_token") or refresh_token)
            expires_in = float(payload.get("expires_in", 3600))
            self._save_tokens(
                {
                    "client_id": self.client_id or str(tokens.get("client_id") or ""),
                    "access_token": new_access,
                    "scope": payload.get("scope", tokens.get("scope", "")),
                    "refresh_token": new_refresh,
                    "expires_at": time.time() + expires_in,
                }
            )
            return new_access

    def has_playlist_access(self) -> bool:
        return PLAYLIST_SCOPES.issubset(str(self._load_tokens().get("scope", "")).split())

    @staticmethod
    def _find_playlist(client: httpx.Client, headers: dict[str, str], query: str) -> tuple[str, str]:
        key = _playlist_key(query)
        if not key:
            raise SpotifyOAuthError("Diga o nome da playlist ou informe o link do Spotify.")
        matches: dict[str, str] = {}
        offset = 0
        while True:
            response = client.get(
                f"{SPOTIFY_API_BASE}/me/playlists",
                params={"limit": 50, "offset": offset}, headers=headers,
            )
            if response.status_code in (401, 403):
                raise SpotifyOAuthError("Reconecte o Spotify em Preferências para permitir a leitura das playlists.")
            if response.status_code >= 400:
                raise SpotifyOAuthError(f"Erro ao consultar playlists (HTTP {response.status_code}).")
            page = response.json()
            items = page.get("items") or []
            for item in items:
                if not item:
                    continue
                name, uri = item.get("name") or "", item.get("uri") or ""
                if uri.startswith("spotify:playlist:") and _playlist_key(name) == key:
                    matches[uri] = name
            if not page.get("next") or not items:
                break
            offset += len(items)
        if not matches:
            raise SpotifyOAuthError(f"Não encontrei a playlist '{query}' na sua biblioteca. Confira o nome ou use o link.")
        if len(matches) > 1:
            raise SpotifyOAuthError("Há playlists com o mesmo nome. Informe o link do Spotify para escolher uma.")
        uri, name = next(iter(matches.items()))
        return name, uri

    def search_and_play(self, query: str, *, playlist: bool = False) -> tuple[str, str]:
        token = self.get_valid_access_token()
        headers = {"Authorization": f"Bearer {token}"}

        with self._build_client() as client:
            if playlist:
                if query.startswith("spotify:playlist:"):
                    label, uri = "playlist", query
                else:
                    if not self.has_playlist_access():
                        raise SpotifyOAuthError("Reconecte o Spotify em Preferências para autorizar a leitura das playlists.")
                    label, uri = self._find_playlist(client, headers, query)
                play_body = {"context_uri": uri}
            else:
                search_resp = client.get(
                    f"{SPOTIFY_API_BASE}/search",
                    params={"q": query, "type": "track,artist,playlist", "limit": 1},
                    headers=headers,
                )
                if search_resp.status_code >= 400:
                    raise SpotifyOAuthError(
                        f"Erro ao buscar '{query}' no Spotify (HTTP {search_resp.status_code})."
                    )
                search_data = search_resp.json()

                label = query
                uri = ""

                tracks = (search_data.get("tracks") or {}).get("items") or []
                artists_items = (search_data.get("artists") or {}).get("items") or []
                artist = next((item for item in artists_items if item and item.get("uri")
                               and str(item.get("name", "")).casefold() == query.strip().casefold()), None)
                if artist:
                    uri = artist["uri"]
                    label = artist["name"]
                    play_body = {"context_uri": uri}
                elif tracks:
                    top = tracks[0]
                    uri = str(top["uri"])
                    track_name = str(top.get("name") or query)
                    artists = ", ".join(
                        str(a.get("name") or "") for a in (top.get("artists") or []) if a.get("name")
                    )
                    label = f"{track_name} — {artists}" if artists else track_name
                    play_body = {"uris": [uri]}
                else:
                    playlists = (search_data.get("playlists") or {}).get("items") or []
                    fallback_item = artists_items[0] if artists_items else (playlists[0] if playlists else None)
                    if fallback_item is None:
                        raise SpotifyOAuthError(f"Nenhum resultado encontrado no Spotify para '{query}'.")
                    uri = str(fallback_item["uri"])
                    label = str(fallback_item.get("name") or query)
                    play_body = {"context_uri": uri}

            dev_resp = client.get(f"{SPOTIFY_API_BASE}/me/player/devices", headers=headers)
            if dev_resp.status_code >= 400:
                raise SpotifyOAuthError(f"Erro ao consultar dispositivos do Spotify (HTTP {dev_resp.status_code}).")
            device_id: str | None = None
            if dev_resp.status_code == 200:
                devices = (dev_resp.json() or {}).get("devices") or []
                devices = [d for d in devices if d.get("id") and not d.get("is_restricted")]
                active = next((d for d in devices if d.get("is_active")), None)
                computer = next(
                    (d for d in devices if str(d.get("type", "")).lower() == "computer" and not d.get("is_restricted")),
                    None,
                )
                chosen = active or computer or next((d for d in devices if not d.get("is_restricted")), None)
                if chosen and chosen.get("id"):
                    device_id = str(chosen["id"])

            if not device_id:
                raise SpotifyOAuthError(
                    "Nenhum dispositivo Spotify ativo encontrado. Abra o Spotify Desktop no computador."
                )

            play_resp = client.put(
                f"{SPOTIFY_API_BASE}/me/player/play",
                params={"device_id": device_id},
                json=play_body,
                headers=headers,
            )
            if play_resp.status_code == 403:
                raise SpotifyOAuthError(
                    "O Spotify recusou o comando de play (a Web API exige conta Spotify Premium)."
                )
            if play_resp.status_code >= 400:
                raise SpotifyOAuthError(
                    f"Erro ao iniciar reprodução no Spotify (HTTP {play_resp.status_code})."
                )

            return label, uri


__all__ = ["SpotifyOAuthClient", "SpotifyOAuthError"]
