"""Ponto de entrada dedicado para o executável GUI do Panda (sem janela de console)."""

from __future__ import annotations

import os
import sys


def _ensure_stdio() -> None:
    """Garante stdout/stderr válidos em builds PyInstaller `--windowed`."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    _ensure_stdio()
    if sys.argv[1:] == ["--chime-self-test"]:
        import winsound
        from panda.audio.chime import play_listen_chime

        def play_sync(data):
            winsound.PlaySound(data, winsound.SND_MEMORY)

        return 0 if play_listen_chime(player=play_sync) else 18
    if sys.argv[1:] == ["--migration-self-test"]:
        import logging
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PySide6.QtWidgets import QApplication
        from panda.__main__ import build_orchestrator
        from panda.gui.main_window import MainWindow
        from panda.storage.database import MIGRATIONS, DatabaseManager, _migration_v1
        from panda.storage.repositories import MemoriesRepo

        app = QApplication([])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            old = DatabaseManager(root / "panda.db")
            try:
                with old.transaction() as conn:
                    _migration_v1(conn)
                    conn.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)")
                    conn.execute("INSERT INTO schema_migrations VALUES (1, CURRENT_TIMESTAMP)")
            finally:
                old.close()
            orch, db = build_orchestrator(data_dir=root, silent_mode=True)
            try:
                window = MainWindow(orch)
                try:
                    window.knowledge_view.refresh()
                    expected = [version for version, _ in MIGRATIONS]
                    return 0 if db.applied_migrations() == expected and not MemoriesRepo(db).list_all() else 17
                finally:
                    window.shutdown()
            finally:
                db.close()
                logging.shutdown()
    if sys.argv[1:] == ["--ui-self-test"]:
        from panda.services.ui_automation import _com_session, _create_default_automation
        from panda.core.ui_workflow import UIWorkflow
        from panda.gui.task_progress import TaskProgressWidget
        from PySide6.QtWidgets import QApplication
        app = QApplication([])
        widget = TaskProgressWidget()
        widget.update_from_plan(None)
        with _com_session():
            client, mod = _create_default_automation()
            return 0 if client and mod.IUIAutomationInvokePattern and UIWorkflow else 16
    if sys.argv[1:] == ["--conversation-self-test"]:
        from panda.ai.conversation import spoken, voice_request
        from panda.vision import VisionSession
        req = VisionSession().route("leia a minha tela e me diz quem esta no lobby do discord", False)
        ok = (req and req.focused and req.spatial and not req.verbatim
              and spoken("Resumo [1].") == "Resumo."
              and voice_request("Então, você pode pesquisar Python?") == "pesquisar Python?")
        return 0 if ok else 15
    if sys.argv[1:] == ["--reliability-self-test"]:
        from panda import writing, verification
        for verb in ("Deixa", "Deixe"):
            request = writing.parse_request(f"{verb} isso mais profissional.")
            if not request or not request.selection:
                return 13
        return 0 if verification.parse("Confira se o texto foi inserido.") == "" else 14
    if sys.argv[1:] == ["--writing-self-test"]:
        from panda import writing
        from panda.ai.ollama_client import OllamaInterpreter

        request = writing.parse_request("Panda, digite um texto sobre amor em duas frases.")
        chunks = []
        if not request:
            return 10
        try:
            result = writing.generate(OllamaInterpreter(), request, on_chunk=chunks.append,
                                      cancelled=lambda: False)
        except RuntimeError:
            return 11
        return 0 if chunks and result.strip() == chunks[-1].strip() else 12
    if sys.argv[1:] == ["--personality-self-test"]:
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from panda.ai.base import InterpretationContext
        from panda.ai.personality import load_personality
        from panda.ai.prompts import build_system_prompt

        with TemporaryDirectory() as folder:
            root = Path(folder)
            profile = load_personality(root)
            file = root / "PERSONALITY.md"
            if "tsundere" not in profile or not file.is_file():
                return 8
            file.write_text("Estilo de teste", encoding="utf-8")
            ctx = InterpretationContext(user_text="Oi", personality=load_personality(root))
            return 0 if "Estilo de teste" in build_system_prompt(ctx) else 9
    if sys.argv[1:] == ["--document-self-test"]:
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from panda.desktop_input import parse_input
        from panda.documents import Draft, save_document
        from panda.research import parse_query

        with TemporaryDirectory() as folder:
            request = parse_query("Pesquise sobre Python e salve em Markdown")
            draft = Draft(title="Teste", summary="Teste local.", notes=["Acentuação"])
            path = save_document(Path(folder), draft, [])
            key = parse_input("Pressione Control mais Shift mais S")
            return 0 if (request and request.document and key and key.value == "Ctrl+Shift+S"
                         and "Acentuação" in path.read_text(encoding="utf-8")) else 7
    if sys.argv[1:] == ["--pages-self-test"]:
        from panda.pages import read_page

        page = read_page("https://www.python.org/about/")
        return 0 if len(page.text) > 300 and "Python" in page.text else 6
    if sys.argv[1:] == ["--searxng-self-test"]:
        from panda.research import DEFAULT_URL, SearchFailure, search

        try:
            result = search("Python documentation", DEFAULT_URL, None, lambda: False)
        except SearchFailure:
            return 4
        return 0 if result.sources else 5
    if sys.argv[1:] == ["--vision-self-test"]:
        # Exercise the packaged GUI and OCR without opening a vault or the desktop.
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        import win32clipboard
        import win32ui
        from PIL import Image, ImageDraw, ImageFont
        from PySide6.QtWidgets import QApplication
        from panda.gui.views.status_view import StatusView
        from panda.gui.vision import VisionCapture
        from panda.vision import VisionSession
        from panda.vision_ocr import extract_text

        app = QApplication([])
        view = StatusView()
        capture = VisionCapture(view)
        session = VisionSession()
        from panda.audio.wake_word import normalize_phrase
        actions = view.vision_button.menu().actions()
        if not actions or not all(session.route(normalize_phrase(a.text()), False) for a in actions):
            return 2
        with Image.new("RGB", (500, 130), "white") as frame:
            ImageDraw.Draw(frame).text((20, 20), "PANDA 7524", font=ImageFont.truetype(
                os.path.join(os.environ["SystemRoot"], "Fonts", "arial.ttf"), 48), fill="black")
            text, readable = extract_text(frame)
        capture.shutdown()
        view.close()
        app.quit()
        return 0 if readable and "7524" in text else 3
    from panda.app import main as gui_main

    return gui_main(choose="--choose-data-dir" in sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
