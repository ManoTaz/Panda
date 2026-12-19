import json
import time

import httpx
import pytest

from panda.ai.base import InterpretationContext
from panda.ai.ollama_client import OllamaInterpreter
from panda.services.music_service import SpotifyDesktopService
from panda.services.spotify_oauth import SPOTIFY_SCOPES, SpotifyOAuthClient


@pytest.mark.parametrize("case", ["library", "link", "duplicate", "missing", "old", "denied"])
def test_personal_playlist(tmp_path, case):
    played, offsets, opened = [], [], []

    def respond(req):
        if req.url.path == "/v1/me/playlists":
            offset = int(req.url.params["offset"])
            offsets.append(offset)
            if case == "denied":
                return httpx.Response(403)
            if not offset:
                first = {"name": "Treino", "uri": "spotify:playlist:other"}
                if case == "duplicate":
                    first["name"] = "Rock Brasil"
                return httpx.Response(200, json={"items": [first], "next": "next-page"})
            item = {"name": "Róck Brasil 🎸", "uri": "spotify:playlist:abc"}
            return httpx.Response(200, json={"items": [None, item] if case != "missing" else []})
        if req.url.path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": [{"id": "pc", "is_active": True}]})
        assert req.url.path == "/v1/me/player/play"
        played.append(json.loads(req.content))
        return httpx.Response(204)

    client = SpotifyOAuthClient(tmp_path, client_id="test", transport=httpx.MockTransport(respond))
    client._save_tokens(dict(client_id="test", access_token="mock", expires_at=time.time()+500,
                             scope="" if case == "old" else SPOTIFY_SCOPES))
    svc = SpotifyDesktopService(oauth_client=client, uri_opener=opened.append)
    if case == "link":
        result = svc.play_query("https://open.spotify.com/playlist/abc?si=123")
    else:
        result = svc.play_query("rock brasil", playlist=True)
    assert not opened
    if case in ("link", "library"):
        assert result.success
        assert played == [{"context_uri": "spotify:playlist:abc"}]
        assert offsets == ([] if case == "link" else [0, 1])
    else:
        assert not result.success and not played
        if case in ("old", "denied"):
            assert "Reconecte" in result.message
        if case == "duplicate":
            assert "mesmo nome" in result.message
        if case == "missing":
            assert "Não encontrei" in result.message


def test_gemma_playlist_question():
    call = {"name": "clarification", "arguments": {
        "question": "Qual playlist?", "options": ["Inventada"], "missing_slots": ["playlist"]
    }}
    response = {"message": {"tool_calls": [{"function": call}]}}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response))
    with httpx.Client(transport=transport) as client:
        ai = OllamaInterpreter(client=client)
        result = ai.interpret(InterpretationContext(user_text="Toca minha playlist"), [])
        assert result.kind == "clarification"
        assert result.question == "Qual playlist?"
        assert result.options == []
