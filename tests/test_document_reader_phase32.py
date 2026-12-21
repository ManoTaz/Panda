"""Testes da Fase 3.2 — Leitura de Documentos (PDF, Word, Markdown) + Fix DirectReply vazio."""

from __future__ import annotations

import builtins
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

from panda.actions.documents import register_documents_actions
from panda.ai.base import CommandInterpreter, DirectReply
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.services import document_reader
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)


def _create_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(
        f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))


def test_empty_direct_reply_end_session_returns_silence_without_speaking(tmp_path: Path):
    spoken: list[str] = []

    class _EmptyReplyInterp(CommandInterpreter):
        def interpret(self, ctx, tools):
            return DirectReply(message="", end_session=True, expects_reply=False)

    class _SpyTTS:
        def speak(self, text: str) -> None:
            spoken.append(text)

    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=FunctionRegistry(),
            confirmation_gate=ConfirmationGate(),
            interpreter=_EmptyReplyInterp(),
            tts_engine=_SpyTTS(),
        )
        res = orch.process_text("conversa paralela aleatoria", source="voice", speak=True)
        assert res.state == AssistantState.IDLE
        assert res.status == "silence"
        assert res.end_session is True
        assert spoken == []
        assert orch.context_window.get_recent_turns() == []
    finally:
        db.close()


def test_read_md_docx_and_pdf_with_citations(tmp_path: Path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()

    # Markdown
    md = docs / "receita.md"
    md.write_text("# Estrogonofe\nIngredientes: frango e creme de leite.\n", encoding="utf-8")
    r_md = document_reader.read_document("receita", [docs])
    assert r_md.ok is True
    assert r_md.file_name == "receita.md"
    assert "Seção: Estrogonofe" in r_md.content
    assert "frango" in r_md.content

    # DOCX gerado em memória via zipfile
    docx = docs / "contrato.docx"
    _create_docx(docx, ["Cláusula Primeira: vigência de 12 meses.", "Cláusula Segunda: pagamento mensal."])
    r_docx = document_reader.read_document("contrato.docx", [docs])
    assert r_docx.ok is True
    assert "vigência de 12 meses" in r_docx.content

    # PDF com mock de pypdf
    pdf = docs / "manual.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    class _FakePage:
        def __init__(self, text: str) -> None:
            self._text = text

        def extract_text(self) -> str:
            return self._text

    class _FakePdfReader:
        def __init__(self, _path: str) -> None:
            self.pages = [_FakePage("Introdução ao sistema."), _FakePage("Capítulo 2: segurança.")]

    orig_import_module = document_reader.importlib.import_module
    monkeypatch.setattr(
        document_reader.importlib,
        "import_module",
        lambda name: SimpleNamespace(PdfReader=_FakePdfReader) if name == "pypdf" else orig_import_module(name),
    )
    r_pdf = document_reader.read_document("manual.pdf", [docs])
    assert r_pdf.ok is True
    assert "[Página 1]" in r_pdf.content
    assert "[Página 2]" in r_pdf.content
    assert "segurança" in r_pdf.content

    # Ausência de pypdf -> erro limpo sem crashar
    def _no_pdf(name: str):
        if name in {"pypdf", "PyPDF2"}:
            raise ImportError(name)
        return orig_import_module(name)

    monkeypatch.setattr(document_reader.importlib, "import_module", _no_pdf)
    r_missing = document_reader.read_document("manual.pdf", [docs])
    assert r_missing.ok is False
    assert r_missing.error_code == "missing_dependency"
    assert "pypdf" in r_missing.message.casefold()


def test_security_blocks_traversal_outside_root_and_credentials(tmp_path: Path):
    authorized = tmp_path / "allowed"
    authorized.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("segredo fora da pasta", encoding="utf-8")
    env_file = authorized / ".env"
    env_file.write_text("API_KEY=123", encoding="utf-8")
    secret_file = authorized / "my_secret_notes.md"
    secret_file.write_text("nao ler", encoding="utf-8")

    # Path traversal
    r1 = document_reader.read_document("../outside.md", [authorized])
    assert r1.ok is False
    assert r1.error_code == "path_traversal"

    # Caminho absoluto fora da pasta autorizada
    r2 = document_reader.read_document(str(outside), [authorized])
    assert r2.ok is False
    assert r2.error_code == "outside_authorized_roots"

    # Credenciais
    r3 = document_reader.read_document(".env", [authorized])
    assert r3.ok is False
    assert r3.error_code == "credential_blocked"

    r4 = document_reader.read_document("my_secret_notes.md", [authorized])
    assert r4.ok is False
    assert r4.error_code == "credential_blocked"


def test_search_and_compare_documents(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()
    v1 = docs / "plano_v1.md"
    v2 = docs / "plano_v2.md"
    v1.write_text("# Plano\nMeta: entregar versão alfa em junho.\n", encoding="utf-8")
    v2.write_text("# Plano\nMeta: entregar versão beta em julho.\nNovo item: testes E2E.\n", encoding="utf-8")

    found = document_reader.search_in_document("plano_v1", "alfa", [docs])
    assert found["ok"] is True
    assert len(found["matches"]) == 1
    assert "Seção: Plano" in found["matches"][0]["location"]

    diff = document_reader.compare_documents("plano_v1.md", "plano_v2.md", [docs])
    assert diff["ok"] is True
    assert diff["identical"] is False
    assert "alfa" in diff["diff"]
    assert "beta" in diff["diff"]


def test_document_actions_registered_and_in_tool_catalog(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
        )
        register_documents_actions(registry, deps)
        for name in ("read_document", "search_in_document", "compare_documents"):
            spec = registry.get(name)
            assert spec.safety_level == SafetyLevel.SAFE
            assert spec.requires_confirmation is False

        tools = [
            {"function": {"name": name}}
            for name in ("read_document", "search_in_document", "compare_documents", "set_volume")
        ]
        sel = {t["function"]["name"] for t in select_tools("Compare a versão do documento PDF", tools)}
        assert {"read_document", "search_in_document", "compare_documents"}.issubset(sel)
    finally:
        db.close()
