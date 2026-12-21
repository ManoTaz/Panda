"""Teste Windows opt-in. Executar diretamente, sem arquivos ou aplicativos do usuário."""
import ctypes
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def sample():
    from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QCheckBox, QPushButton, QLineEdit
    from PySide6.QtCore import QTimer
    app = QApplication([])
    w = QWidget()
    w.setWindowTitle("Panda teste isolado de acessibilidade")
    layout = QVBoxLayout(w)
    box = QCheckBox("Ativo")
    field = QLineEdit()
    field.setAccessibleName("Nome")
    btn = QPushButton("Aplicar")
    btn.clicked.connect(lambda: btn.setText("Aplicado"))
    for item in (box, field, btn):
        layout.addWidget(item)
    w.show()
    w.activateWindow()
    import os
    print(int(w.winId()), os.getpid(), flush=True)
    QTimer.singleShot(90000, app.quit)
    app.exec()


def check(hwnd, pid, folder):
    from panda.core.orchestrator import PandaOrchestrator
    from panda.ai.ollama_client import OllamaInterpreter
    from panda.config import PandaConfig
    from panda.registry.registry import FunctionRegistry
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import AppsRepo, HistoryRepo, RoutinesRepo, SettingsRepo, SitesRepo
    from panda.tts.base import NullTTSEngine
    from panda.services.ui_automation import inspect_window_elements, _com_session, _try_get_pattern
    from panda.services.demonstration import window_pid
    import json

    assert window_pid(hwnd) == pid
    cfg = PandaConfig(data_dir=folder, db_path=folder / "test.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    model = OllamaInterpreter()
    orch = PandaOrchestrator(config=cfg, db=db, settings_repo=SettingsRepo(db),
        apps_repo=AppsRepo(db), sites_repo=SitesRepo(db), routines_repo=RoutinesRepo(db),
        history_repo=HistoryRepo(db), registry=FunctionRegistry(), confirmation_gate=ConfirmationGate(),
        interpreter=model, tts_engine=NullTTSEngine())

    def command(text):
        assert ctypes.windll.user32.GetForegroundWindow() == hwnd and window_pid(hwnd) == pid
        response = orch.process_text(text, speak=False)
        print(text, response.status, response.message, flush=True)
        return response

    try:
        time.sleep(.4)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        time.sleep(.25)
        with _com_session():
            result = inspect_window_elements(hwnd)
            print(result.snapshot.coverage, result.snapshot.notes,
                  [(e.role, e.name, e.supported_actions) for e in result.elements], flush=True)
            assert command("Iniciar demonstração exemplo").confirmation_token
            assert command("sim").status == "reply"
            idx = next(i for i, e in enumerate(result.elements) if e.name == "Ativo")
            pattern = _try_get_pattern(result.raw_elements[idx], 10015)
            pattern.Toggle()
            time.sleep(.6)
            assert command("terminar demonstração").confirmation_token
            command("sim")
            pattern.Toggle()
            time.sleep(.25)
            assert command("executar procedimento exemplo").confirmation_token
            command("sim")
            assert pattern.CurrentToggleState == 1

            def plan(prompt):
                return json.dumps({"goal":"teste", "steps":[
                    {"action":"set_text_field","arguments":{"role":"textbox","name":"Nome","value":"Ana"}},
                    {"action":"click_element","arguments":{"role":"button","name":"Aplicar"}}]})
            if "--ollama" not in sys.argv:
                model.plan_ui = plan
            start = time.monotonic()
            first = command("Preencha o formulário com Ana no campo Nome e clique em Aplicar")
            print("planning_ms", round(1000*(time.monotonic()-start)))
            assert first.confirmation_token and "Nome" in first.message and "Ana" in first.message
            second = command("sim")
            assert second.confirmation_token and "Aplicar" in second.message
            assert command("sim").status == "reply"
            time.sleep(.3)
            nodes = inspect_window_elements(hwnd).elements
            assert any(n.value == "Ana" for n in nodes)
            assert any(n.name == "Aplicado" for n in nodes)
    finally:
        orch.emergency_stop()
        db.close()


if __name__ == "__main__":
    if "--sample" in sys.argv:
        sample()
    else:
        with TemporaryDirectory() as folder:
            child = subprocess.Popen([sys.executable, __file__, "--sample"], stdout=subprocess.PIPE)
            try:
                check(*map(int, child.stdout.readline().split()), Path(folder))
            finally:
                child.terminate()
                child.wait()

