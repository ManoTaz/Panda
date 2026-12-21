"""Testes unitários das correções de segurança e robustez (Auditoria Interna)."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from panda.registry.security import BLOCKED_OPEN_EXTENSIONS, validate_safe_open_path
from panda.services import document_reader
from panda.services.music_service import SpotifyDesktopService
from panda.services.spotify_oauth import SpotifyOAuthClient


def test_extract_docx_rejects_xml_above_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx_path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>" + ("A" * 5000) + "</w:t></w:r></w:p></w:body></w:document>")

    monkeypatch.setattr(document_reader, "MAX_DOCX_XML_BYTES", 1024)
    with pytest.raises(ValueError, match="document_too_large"):
        document_reader._extract_docx(docx_path)


def test_blocked_open_extensions_blocks_new_script_and_link_types(tmp_path: Path) -> None:
    for ext in (".py", ".pyw", ".reg", ".url", ".chm", ".appref-ms", ".psm1", ".psd1"):
        assert ext in BLOCKED_OPEN_EXTENSIONS
        file_path = tmp_path / f"sample{ext}"
        file_path.write_text("test", encoding="utf-8")
        with pytest.raises(ValueError, match="Extensão não permitida"):
            validate_safe_open_path(file_path)


def test_spotify_oauth_rejects_non_loopback_redirect_uri(tmp_path: Path) -> None:
    client = SpotifyOAuthClient(
        tmp_path,
        client_id="client-123",
        redirect_uri="http://0.0.0.0:8888/callback",
        url_opener=lambda _url: None,
    )
    with pytest.raises(ValueError, match="loopback"):
        client.authorize_interactive(timeout_s=1.0)


def test_spotify_find_executable_survives_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def _raise_perm(self: Path) -> bool:
        raise PermissionError("Acesso negado")

    monkeypatch.setattr(Path, "is_file", _raise_perm)
    monkeypatch.setattr("panda.services.music_service.shutil.which", lambda _name: None)

    svc = SpotifyDesktopService()
    assert svc.find_executable() is None
