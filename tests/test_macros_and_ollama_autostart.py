"""Testes da Fase 2.4 — Macros por aplicativo e auto-iniciar Ollama com o Panda."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from panda.actions.routines import MAX_APP_MACRO_STEPS, register_routines_actions
from panda.config import PandaConfig, load_effective_config
from panda.core.task_runner import (
    StepResult,
    TaskRunner,
    TaskStatus,
    build_app_macro_plan,
)
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ToolCall
from panda.registry.security import ConfirmationGate
from panda.services.ollama_launcher import ensure_ollama_running, is_local_ollama_url
from panda.services.ui_automation import UIElementSnapshot, UIWindowSnapshot
from panda.storage.database import DatabaseManager
from panda.storage.models import Routine, RoutineStep
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.verification import VerificationStatus


def _win(hwnd: int = 100, process_name: str = "notepad.exe", has_modal: bool = False) -> UIWindowSnapshot:
    return UIWindowSnapshot(
        hwnd=hwnd,
        title="Editor",
        process_name=process_name,
        focused_element=UIElementSnapshot(name="Editor", control_type="Edit", has_focus=True),
        has_modal_dialog=has_modal,
        coverage="full",
    )


def test_routine_target_app_migration_preview_and_step_limit(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        routines_repo = RoutinesRepo(db)
        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=routines_repo,
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
        )
        register_routines_actions(registry, deps)

        # Salva macro vinculada a app
        macro = routines_repo.add_or_update(
            Routine(
                name="Organizar Notas",
                trigger_phrases=["organizar notas"],
                target_app="notepad.exe",
                steps=[RoutineStep(action_name="list_routines", arguments={})],
            )
        )
        assert macro.target_app == "notepad.exe"

        spec, validated = registry.validate_call("run_routine", {"routine_name": "Organizar Notas"})
        res = spec.handler(validated)
        assert res.success is True
        assert res.data["target_app"] == "notepad.exe"
        assert res.data["requires_preview"] is True
        assert "Prévia da macro" in res.message

        # Excede limite de passos (MAX_APP_MACRO_STEPS)
        too_many = [
            RoutineStep(action_name="list_routines", arguments={})
            for _ in range(MAX_APP_MACRO_STEPS + 1)
        ]
        routines_repo.add_or_update(
            Routine(
                name="Macro Gigante",
                target_app="notepad.exe",
                steps=too_many,
            )
        )
        spec_limit, validated_limit = registry.validate_call("run_routine", {"routine_name": "Macro Gigante"})
        res_limit = spec_limit.handler(validated_limit)
        assert res_limit.success is False
        assert res_limit.error_code == "macro_too_long"

        with pytest.raises(ValueError):
            build_app_macro_plan(
                routine_name="Macro Gigante",
                target_app="notepad.exe",
                steps=[{"action_name": "list_routines"} for _ in range(MAX_APP_MACRO_STEPS + 1)],
            )
    finally:
        db.close()


def test_app_macro_preview_revalidation_inconclusive_no_retry_and_cancel():
    snap_state = {"snap": _win(hwnd=50, process_name="notepad.exe", has_modal=False)}
    executed: list[str] = []
    runner = TaskRunner(uia_observer=lambda: snap_state["snap"])

    runner.register_handler(
        "open_or_focus_app",
        lambda p, s: (p.shared_data.setdefault("target_hwnd", 50), StepResult(output="notepad"))[1],
    )
    runner.register_handler(
        "confirm_preview",
        lambda p, s: StepResult(
            verification=VerificationStatus.WAITING,
            message=s.params["preview_text"],
            pause=True,
            pause_reason="Aguardando confirmação da macro.",
        ),
    )

    def _action(p, s):
        executed.append(s.step_id)
        if s.step_id == "macro_step_1":
            return StepResult(verification=VerificationStatus.INCONCLUSIVE, message="Enviado sem confirmação.")
        return StepResult(verification=VerificationStatus.VERIFIED, message="Feito.")

    runner.register_handler("action", _action)

    plan = build_app_macro_plan(
        routine_name="Preparar Editor",
        target_app="notepad.exe",
        steps=[
            {"action_name": "step_a", "arguments": {}},
            {"action_name": "step_b", "arguments": {}},
        ],
    )
    # 1. Exibe prévia e pausa antes de executar qualquer passo
    r1 = runner.start(plan)
    assert r1.task_status == TaskStatus.PAUSED
    assert "Prévia da macro" in r1.message
    assert executed == []

    # 2. Se diálogo modal aparecer antes de retomar, pausa novamente sem executar
    snap_state["snap"] = _win(hwnd=50, process_name="notepad.exe", has_modal=True)
    r_modal = runner.resume(approved=True)
    assert r_modal.task_status == TaskStatus.PAUSED
    assert executed == []

    # 3. Ao corrigir e retomar, executa cada passo exatamente uma vez (sem repetir INCONCLUSIVE)
    snap_state["snap"] = _win(hwnd=50, process_name="notepad.exe", has_modal=False)
    r_done = runner.resume()
    assert r_done.task_status == TaskStatus.COMPLETED
    assert executed == ["macro_step_1", "macro_step_2"]

    # 4. Cancelamento de macro pausada não executa nenhum passo
    plan2 = build_app_macro_plan(
        routine_name="Cancelar Teste",
        target_app="notepad.exe",
        steps=[{"action_name": "step_a", "arguments": {}}],
    )
    executed.clear()
    assert runner.start(plan2).task_status == TaskStatus.PAUSED
    r_cancel = runner.cancel()
    assert r_cancel.task_status == TaskStatus.CANCELLED
    assert executed == []


def test_ollama_auto_start_config_and_reload(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    assert cfg.ollama_auto_start is True

    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        repo = SettingsRepo(db)
        repo.set("ollama_auto_start", False)
        reloaded = load_effective_config(cfg, repo)
        assert reloaded.ollama_auto_start is False
    finally:
        db.close()


def test_ensure_ollama_running_behaviors():
    assert is_local_ollama_url("http://127.0.0.1:11434") is True
    assert is_local_ollama_url("http://localhost:11434") is True
    assert is_local_ollama_url("https://meu-servidor.exemplo.com:11434") is False

    popen_mock = MagicMock()

    # 1. Desativado -> não inicia
    assert ensure_ollama_running(
        "http://127.0.0.1:11434",
        auto_start=False,
        popen=popen_mock,
    ) is False
    popen_mock.assert_not_called()

    # 2. Host remoto -> não inicia
    assert ensure_ollama_running(
        "https://ollama.exemplo.com",
        auto_start=True,
        popen=popen_mock,
    ) is False
    popen_mock.assert_not_called()

    # 3. Já está respondendo ao ping -> não inicia
    online_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"models": []}))
    )
    assert ensure_ollama_running(
        "http://127.0.0.1:11434",
        auto_start=True,
        http_client=online_client,
        popen=popen_mock,
    ) is True
    popen_mock.assert_not_called()
    online_client.close()

    # 4. Offline -> inicia `ollama serve` com shell=False e CREATE_NO_WINDOW
    offline_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ConnectError("offline")))
    )
    started = ensure_ollama_running(
        "http://127.0.0.1:11434",
        auto_start=True,
        http_client=offline_client,
        executable_finder=lambda: r"C:\Ollama\ollama.exe",
        popen=popen_mock,
    )
    assert started is True
    popen_mock.assert_called_once()
    call_args, call_kwargs = popen_mock.call_args
    assert call_args[0] == [r"C:\Ollama\ollama.exe", "serve"]
    assert call_kwargs["shell"] is False
    assert call_kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert call_kwargs["stdout"] is subprocess.DEVNULL
    assert call_kwargs["stderr"] is subprocess.DEVNULL

    # 5. Binário ausente -> retorna False sem lançar exceção
    popen_mock.reset_mock()
    assert ensure_ollama_running(
        "http://127.0.0.1:11434",
        auto_start=True,
        http_client=offline_client,
        executable_finder=lambda: None,
        popen=popen_mock,
    ) is False
    popen_mock.assert_not_called()
    offline_client.close()
