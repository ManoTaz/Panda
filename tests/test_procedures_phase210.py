"""Testes unitários da Etapa 2.10 — Procedimentos aprendidos (Cenário H)."""

from __future__ import annotations

from pathlib import Path

import pytest

from panda.core.task_runner import StepResult, TaskPlan, TaskRunner, TaskStatus, TaskStep
from panda.services.procedures import (
    DemonstrationRecorder,
    ProceduresStore,
    build_procedure_plan,
)
from panda.services.ui_automation import UIElementNode, UIElementRect
from panda.verification import VerificationStatus


def test_demonstration_recorder_requires_auth_blocks_passwords_and_scopes_app():
    rec = DemonstrationRecorder("aseprite.exe", "Exportar Pixel Art", description="Exporta sprite em PNG")
    with pytest.raises(PermissionError):
        rec.start(user_authorized=False)

    rec.start(user_authorized=True)
    # Ignora evento de outro aplicativo (ex.: navegador aberto).
    assert rec.record_step(source_app="chrome.exe", action="click_element", role="button", name="Outro") is False
    # Ignora campo de senha.
    assert rec.record_step(source_app="aseprite.exe", action="set_text_field", role="textbox", name="Senha", is_password=True) is False
    # Grava ações semânticas válidas.
    assert rec.record_step(source_app="aseprite.exe", action="click_element", role="button", name="Exportar") is True
    assert rec.record_step(
        source_app="aseprite.exe",
        action="set_text_field",
        role="textbox",
        name="Nome do arquivo",
        value_template="{arquivo}.png",
        parameter_name="arquivo",
    ) is True
    rec.stop()

    proc = rec.build_procedure()
    assert len(proc.steps) == 2
    assert proc.parameters == ["arquivo"]
    assert "Exportar" in rec.summarize()


def test_procedures_store_crud_and_layout_shift_replay(tmp_path: Path):
    store = ProceduresStore(tmp_path)
    rec = DemonstrationRecorder("testapp.exe", "Exportar desenho")
    rec.start(user_authorized=True)
    rec.record_step(source_app="testapp.exe", action="click_element", role="button", name="Exportar", automation_id="btn_export")
    rec.record_step(
        source_app="testapp.exe",
        action="set_text_field",
        role="textbox",
        name="Nome",
        parameter_name="nome",
        value_template="{nome}.png",
    )
    rec.stop()
    proc = rec.build_procedure()

    # Exige confirmação explícita para salvar.
    with pytest.raises(PermissionError):
        store.save(proc, user_confirmed=False)

    saved_path = store.save(proc, user_confirmed=True)
    assert saved_path == (tmp_path / "Procedimentos" / "testapp" / "exportar_desenho.json").resolve()

    loaded = store.load("testapp.exe", "Exportar desenho")
    assert loaded is not None and loaded.name == "Exportar desenho"
    assert len(store.list_procedures("testapp.exe")) == 1

    # Cenário H: posições mudaram levemente, mas referências semânticas ainda encontram os elementos.
    shifted_elements = [
        UIElementNode(name="Exportar", role="button", automation_id="btn_export", rect=UIElementRect(520, 410, 90, 32)),
        UIElementNode(name="Nome", role="textbox", value="", rect=UIElementRect(180, 260, 200, 28)),
    ]
    executed: list[tuple[str, str | None]] = []

    def _semantic_handler(_plan: TaskPlan, step: TaskStep) -> StepResult:
        found = [
            el for el in shifted_elements
            if el.role == step.params["role"] and (
                el.name == step.params["name"] or el.automation_id == step.params["automation_id"]
            )
        ]
        if not found:
            return StepResult(verification=VerificationStatus.WAITING, pause=True, message="Elemento não encontrado.")
        executed.append((step.params["action"], step.params.get("value")))
        return StepResult(verification=VerificationStatus.VERIFIED, message="OK")

    plan = build_procedure_plan(loaded, params={"nome": "heroi"})
    runner = TaskRunner(
        handlers={
            "open_or_focus_app": lambda _p, _s: StepResult(verification=VerificationStatus.VERIFIED),
            "semantic_ui_step": _semantic_handler,
        }
    )
    res = runner.start(plan)
    assert res.task_status == TaskStatus.COMPLETED
    assert executed == [("click_element", None), ("set_text_field", "heroi.png")]

    assert store.delete("testapp.exe", "Exportar desenho") is True
    assert store.load("testapp.exe", "Exportar desenho") is None
