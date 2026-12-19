"""Tests for Spotify OAuth PKCE client, Web API playback, and PreferencesView persistence."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator
from panda.gui.main_window import MainWindow
from panda.services.music_service import SpotifyDesktopService
from panda.services.spotify_oauth import SpotifyOAuthClient
from panda.tts import NullTTSEngine


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_spotify_oauth_refresh_and_search_and_play(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path == "/api/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access-tok",
                    "refresh_token": "new-refresh-tok",
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/v1/search":
            return httpx.Response(
                200,
                json={
                    "tracks": {
                        "items": [
                            {
                                "name": "Everlong",
                                "uri": "spotify:track:5UWwZ5lm5PKu6eKsHAGxOk",
                                "artists": [{"name": "Foo Fighters"}],
                            }
                        ]
                    }
                },
            )
        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {
                            "id": "dev-pc-1",
                            "name": "DESKTOP-PC",
                            "type": "Computer",
                            "is_active": True,
                            "is_restricted": False,
                        }
                    ]
                },
            )
        if request.url.path == "/v1/me/player/play":
            assert request.url.params["device_id"] == "dev-pc-1"
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"uris": ["spotify:track:5UWwZ5lm5PKu6eKsHAGxOk"]}
            return httpx.Response(204)
        return httpx.Response(404)

    oauth = SpotifyOAuthClient(
        tmp_path,
        client_id="cid-123",
        redirect_uri="http://127.0.0.1:8888/callback",
        transport=httpx.MockTransport(_handler),
    )
    # Save expired token with refresh_token to trigger refresh
    oauth._save_tokens(
        {
            "client_id": "cid-123",
            "access_token": "old-expired",
            "refresh_token": "ref-123",
            "expires_at": time.time() - 60,
        }
    )
    assert oauth.is_connected() is True

    service = SpotifyDesktopService(oauth_client=oauth)
    res = service.play_query("Everlong")
    assert res.success is True
    assert "Everlong — Foo Fighters" in res.message
    assert res.data["launched_via"] == "spotify_web_api"
    assert any(method == "PUT" and "/v1/me/player/play" in url for method, url in calls)


def test_preferences_view_persists_spotify_credentials(tmp_path: Path) -> None:
    _ensure_qapp()
    orch, db = build_orchestrator(data_dir=tmp_path)
    orch.tts_engine = NullTTSEngine()
    win = MainWindow(orch, minimize_to_tray=False)

    try:
        pref = win.preferences_view
        pref.spotify_client_id_input.setText("my-spotify-client-id")
        pref.spotify_redirect_uri_input.setText("http://127.0.0.1:8888/callback")
        assert pref.save_preferences() is True
        assert orch.config.spotify_client_id == "my-spotify-client-id"
        client = pref._get_spotify_oauth_client()
        assert client is orch.action_deps.spotify_service._oauth_client
        assert client.client_id == "my-spotify-client-id"
        assert orch.config.spotify_redirect_uri == "http://127.0.0.1:8888/callback"
    finally:
        win.force_quit = True
        win.shutdown()
        win.close()
        db.close()
        QApplication.processEvents()


def test_exact_artist_uses_context_and_reports_playback_denial(tmp_path):
    requests = []
    def handler(request):
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={
                "artists": {"items": [{"name": "Nirvana", "uri": "spotify:artist:example"}]},
                "tracks": {"items": [{"name": "Nirvana", "uri": "spotify:track:other"}]},
            })
        if request.url.path.endswith("/devices"):
            return httpx.Response(200, json={"devices": [{"id": "desk", "type": "Computer"}]})
        requests.append(json.loads(request.content))
        return httpx.Response(403)

    client = SpotifyOAuthClient(tmp_path, client_id="test", transport=httpx.MockTransport(handler))
    client._save_tokens(dict(client_id="test", access_token="fake", expires_at=time.time()+500))
    searches = []
    result = SpotifyDesktopService(oauth_client=client, uri_opener=searches.append).play_query("nirvana")
    assert requests == [{"context_uri": "spotify:artist:example"}]
    assert searches == ["spotify:search:nirvana"]
    assert "Premium" in result.message
    client.update_credentials("other", "")
    assert not client.is_connected()
