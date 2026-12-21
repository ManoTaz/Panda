"""Integração do orquestrador real. Somente a fronteira UIA e a resposta do modelo são simuladas."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from panda.ai.ollama_client import OllamaInterpreter
from panda.core import ui_workflow
from panda.core.orchestrator import PandaOrchestrator
from panda.services.procedures import LearnedProcedure, ProcedureStep
from panda.services.ui_automation import UIElementNode, UIWindowElementsResult, UIWindowSnapshot
from panda.registry.security import ConfirmationGate
from panda.tts.base import NullTTSEngine


@pytest.fixture
def assistant(panda_config, db_manager, settings_repo, apps_repo, sites_repo, routines_repo,
              history_repo, registry):
    return PandaOrchestrator(config=panda_config, db=db_manager, settings_repo=settings_repo,
        apps_repo=apps_repo, sites_repo=sites_repo, routines_repo=routines_repo,
        history_repo=history_repo, registry=registry, confirmation_gate=ConfirmationGate(),
        interpreter=OllamaInterpreter(), tts_engine=NullTTSEngine())


@pytest.fixture
def form(assistant, monkeypatch):
    data = SimpleNamespace(value="", toggle=False, writes=0, pid=27, modal=False,
                           password=False, duplicate=False, calls=0)
    monkeypatch.setattr(ui_workflow, "target", lambda: (42, data.pid, "Demo.exe"))
    monkeypatch.setattr(ui_workflow, "_com_session", nullcontext)
    service = assistant.ui_workflow.service
    service._hwnd_provider = lambda: 42

    class Pattern:
        def GetCurrentPattern(self, kind):
            return self

        def SetValue(self, value):
            data.value = value
            data.writes += 1

        def Toggle(self):
            data.toggle = not data.toggle

    def inspect(hwnd):
        nodes = [UIElementNode(name="Nome", role="textbox", value=data.value,
                    is_password=data.password, supported_actions=("set_value",)),
                 UIElementNode(name="Ativo", role="checkbox", states={"checked": data.toggle},
                    supported_actions=("toggle",))]
        if data.duplicate:
            nodes.append(nodes[1])
        snap = UIWindowSnapshot(hwnd=42, process_name="Demo.exe", coverage="partial",
                                has_modal_dialog=data.modal)
        return UIWindowElementsResult(snap, nodes, [Pattern() for _ in nodes])

    service.perception._uia_inspector = inspect

    def model(prompt):
        data.calls += 1
        return json.dumps(dict(goal="teste", steps=[
            dict(action="set_text_field", arguments=dict(role="textbox", name="Nome", value="Ana")),
            dict(action="toggle_checkbox", arguments=dict(role="checkbox", name="Ativo", desired_state=True))]))
    monkeypatch.setattr(assistant.interpreter, "plan_ui", model)
    proc = LearnedProcedure(name="cadastro", application="Demo.exe", parameters=["nome"],
        steps=[ProcedureStep(action="set_text_field", role="textbox", name="Nome",
                             value_template="{nome}.png")])
    assistant.ui_workflow.store.save(proc, user_confirmed=True)
    return data


@pytest.mark.parametrize("level", [1, 2, 3])
def test_dynamic(assistant, form, level):
    assistant.config.autonomy_level = level
    reply = assistant.process_text("Preencha o formulário com Ana e marque Ativo", "voice", False)
    assert reply.confirmation_token, reply.message
    assert not form.writes
    second = assistant.process_text("Sim", source="voice", speak=False)
    assert form.value == "Ana" and second.confirmation_token
    assert assistant.confirm_pending(reply.confirmation_token, True, False).status == "cancelled"
    assert not form.toggle
    final = assistant.process_text("sim", speak=False)
    assert form.toggle and final.status == "reply", final.message
    assert form.calls == form.writes == 1


def test_procedure(assistant, form):
    reply = assistant.process_text("execute procedimento cadastro com nome=Bia", speak=False)
    assert reply.confirmation_token, reply.message
    done = assistant.process_text("sim", speak=False)
    assert form.value == "Bia.png" and done.status == "reply", done.message
    assert form.calls == 0


@pytest.mark.parametrize("response", ["não", "era só isso", "emergency"])
def test_stop(assistant, form, response):
    reply = assistant.process_text("execute procedimento cadastro com nome=Bia", speak=False)
    assert reply.confirmation_token
    if response == "emergency":
        assistant.emergency_stop()
    else:
        assistant.process_text(response, speak=False)
    assert assistant.task_runner.active_task is None
    assert assistant.confirm_pending(reply.confirmation_token, True, False).status == "cancelled"
    assert form.writes == 0


@pytest.mark.parametrize("issue", ["pid", "modal", "password"])
def test_target_change(assistant, form, issue):
    assistant.process_text("execute procedimento cadastro com nome=Bia", speak=False)
    setattr(form, issue, True)
    assistant.process_text("sim", speak=False)
    assert form.writes == 0


def test_observer(assistant, form):
    assistant.config.autonomy_level = 0
    result = assistant.process_text("execute procedimento cadastro com nome=Bia", speak=False)
    assert result.status == "execution_error" and not form.writes


def test_late_model(assistant, form, monkeypatch):
    original = assistant.interpreter.plan_ui
    def delayed(prompt):
        assistant.emergency_stop()
        return original(prompt)
    monkeypatch.setattr(assistant.interpreter, "plan_ui", delayed)
    assistant.process_text("Preencha o formulário com Ana e marque Ativo", speak=False)
    assert form.calls == 1 and not form.writes and assistant.task_runner.active_task is None


def test_emergency_controls_and_progress(assistant, form):
    from PySide6.QtWidgets import QApplication
    from panda.gui.main_window import MainWindow
    from panda.gui.floating_avatar import FloatingAvatarWidget
    app = QApplication.instance() or QApplication([])
    assistant.config.wake_word_enabled = False
    avatar = FloatingAvatarWidget()
    window = MainWindow(assistant, floating_avatar=avatar)
    try:
        panel = window.status_view.task_progress
        for trigger in (avatar._action_emergency.trigger, window.emergency_key.hotkey_triggered.emit,
                        panel.emergency_button.click):
            response = assistant.process_text("execute procedimento cadastro com nome=Bia", speak=False)
            assert response.confirmation_token
            window._refresh_progress()
            assert not panel.isHidden()
            trigger()
            assert assistant.task_runner.active_task is None
            assert panel.isHidden()
            assert not form.writes
    finally:
        window.shutdown()


def test_ambiguous_element_never_applies(assistant, form):
    form.duplicate = True
    assistant.process_text("Preencha o formulário com Ana e marque Ativo", speak=False)
    second = assistant.process_text("sim", speak=False)
    assert "ambíguo" in second.message
    assistant.process_text("sim", speak=False)
    assert not form.toggle and form.writes == 1


def test_remote_memory_omitted(assistant, db_manager, monkeypatch):
    from panda.ai.base import DirectReply
    from panda.storage.repositories import MemoriesRepo
    captured = []
    monkeypatch.setattr(assistant.interpreter, "is_local", lambda: False)
    monkeypatch.setattr(assistant.interpreter, "interpret",
                        lambda ctx, tools: captured.append(ctx) or DirectReply(message="ok"))
    monkeypatch.setattr(MemoriesRepo, "list_all", lambda self, limit: [
        SimpleNamespace(category="info", title="", content="privado")])
    assistant.process_text("tudo bem?", speak=False)
    assert assistant._build_interpretation_context("teste").memories == []
    assert all(not ctx.memories for ctx in captured)



@pytest.mark.parametrize("phrase", [
    "Panda, clique no botão sete.",
    "Panda, clique no botão sete na calculadora.",
    "Pressione o botão 7.",
    "Aperta no botão sete da calculadora.",
    "Aperte 7 na calculadora.",
    "Clica no botão sete, por favor.",
])
def test_calculator_button(assistant, form, phrase):
    class Seven:
        def GetCurrentPattern(self, kind):
            return self

        def Invoke(self):
            form.value += "7"

    def inspect(hwnd):
        nodes = [UIElementNode(name="Sete", role="button", automation_id="num7Button",
                               supported_actions=("invoke",)),
                 UIElementNode(name=form.value or "0", role="text", automation_id="CalculatorResults")]
        return UIWindowElementsResult(UIWindowSnapshot(hwnd=42, process_name="Demo.exe", coverage="partial"),
                                      nodes, [Seven(), None])

    assistant.ui_workflow.service.perception._uia_inspector = inspect
    first = assistant.process_text(phrase, source="voice", speak=False)
    assert first.message == "Clicar em Sete na Calculadora?"
    assert not form.value
    final = assistant.process_text("Sim", source="voice", speak=False)
    assert final.status == "reply" and final.verification == "verified"
    assert form.value == "7" and not form.calls


def test_calc_scope(assistant, form):
    result = assistant.process_text("Clique no botão sete na calculadora", speak=False)
    assert result.status == "execution_error"
    assert "Não identifiquei a Calculadora" in result.message
    assert not form.calls


def test_uwp_children():
    from panda.services.ui_automation import _blocks_window
    root = SimpleNamespace(CurrentClassName="ApplicationFrameWindow")
    for cls in ("ApplicationFrameTitleBarWindow", "Windows.UI.Core.CoreWindow"):
        child = SimpleNamespace(CurrentClassName=cls)
        assert not _blocks_window(root, child, 1, "Window")
        assert _blocks_window(root, child, 2, "Window")
        child.CurrentIsDialog = True
        assert _blocks_window(root, child, 1, "Window")
    assert _blocks_window(root, SimpleNamespace(CurrentClassName="#32770"), 1, "Window")


def test_keyboard_distinct_from_button():
    from panda.desktop_input import parse_input
    for command in ("pressione a tecla 7", "aperte Control mais S"):
        assert not ui_workflow.button_request(command)
        assert parse_input(command) is not None
