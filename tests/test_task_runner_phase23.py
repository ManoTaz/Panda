"""Testes da Fase 2.3 — Motor de tarefas multi-etapas (planejamento, pausa e retomada)."""

from __future__ import annotations

from panda.core.task_runner import (
    StepResult,
    TaskRunner,
    TaskStatus,
    build_research_write_plan,
    parse_composite_task,
)
from panda.services.ui_automation import UIElementSnapshot, UIWindowSnapshot
from panda.verification import VerificationStatus


def _win(
    *,
    hwnd: int = 100,
    process_name: str = "ruby.exe",
    coverage: str = "full",
    value_preview: str | None = None,
    has_modal_dialog: bool = False,
) -> UIWindowSnapshot:
    return UIWindowSnapshot(
        hwnd=hwnd,
        title=process_name,
        process_name=process_name,
        focused_element=UIElementSnapshot(
            name="Editor",
            control_type="Edit",
            is_editable=True,
            value_preview=value_preview,
            has_focus=True,
        ),
        has_modal_dialog=has_modal_dialog,
        coverage=coverage,  # type: ignore[arg-type]
    )


def test_parse_composite_task_godot_ruby():
    parsed = parse_composite_task(
        "Pesquise as novidades do Godot, abra o Ruby e escreva um resumo organizado."
    )
    assert parsed is not None
    assert "godot" in parsed["query"].casefold()
    assert parsed["target_app"].casefold() == "ruby"
    assert "resumo" in parsed["writing_prompt"].casefold()

    assert parse_composite_task("Que horas são?") is None


def test_parse_composite_task_natural_speech_variants():
    # Sem vírgula
    p1 = parse_composite_task(
        "Pesquise as novidades do Godot e abra o Ruby e escreva um resumo"
    )
    assert p1 is not None
    assert "godot" in p1["query"].casefold()
    assert p1["target_app"].casefold() == "ruby"
    assert "resumo" in p1["writing_prompt"].casefold()

    # Prefixo natural + conector "depois" + verbo "cria"
    p2 = parse_composite_task(
        "Você pode pesquisar as novidades do Godot depois abra o Ruby e cria uma nota com resumo"
    )
    assert p2 is not None
    assert "godot" in p2["query"].casefold()
    assert p2["target_app"].casefold() == "ruby"
    assert "nota" in p2["writing_prompt"].casefold()

    # Formato direto sem "abra"
    p3 = parse_composite_task(
        "Pesquisa as novidades do Godot e cria uma nota com resumo no Ruby"
    )
    assert p3 is not None
    assert "godot" in p3["query"].casefold()
    assert p3["target_app"].casefold() == "ruby"
    assert "nota" in p3["writing_prompt"].casefold()


def test_research_and_write_task_registered_in_registry(tmp_path):
    from panda.actions.core_actions import register_core_actions
    from panda.config import PandaConfig
    from panda.registry.registry import FunctionRegistry
    from panda.registry.schema import ActionDependencies
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import (
        AppsRepo,
        HistoryRepo,
        RoutinesRepo,
        SettingsRepo,
        SitesRepo,
    )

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
        register_core_actions(registry, deps)
        assert "research_and_write_task" in registry
        spec, validated = registry.validate_call(
            "research_and_write_task",
            {
                "query": "novidades do Godot",
                "target_app": "Ruby",
                "writing_prompt": "cria uma nota com resumo",
            },
        )
        res = spec.handler(validated)
        assert res.success is True
        assert res.data["composite_task"]["target_app"] == "Ruby"
    finally:
        db.close()


def test_routing_order_open_and_write_before_writing_input(tmp_path, monkeypatch):
    """Regressão: com active_target()==None, 'Abre o Ruby e digita boa noite' deve acionar TaskRunner."""
    from panda import desktop_input
    from panda.actions.apps import OpenAppArgs
    from panda.ai.base import CommandInterpreter, DirectReply
    from panda.config import PandaConfig
    from panda.core.orchestrator import AssistantState, PandaOrchestrator
    from panda.core.task_runner import parse_open_and_write_task
    from panda.registry.registry import FunctionRegistry
    from panda.registry.schema import ActionResult, SafetyLevel
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import (
        AppsRepo,
        HistoryRepo,
        RoutinesRepo,
        SettingsRepo,
        SitesRepo,
    )
    from panda.tts.base import NullTTSEngine

    p_nota = parse_open_and_write_task("Abre o Ruby e crie uma nova nota pra mim")
    assert p_nota is not None
    assert p_nota["target_app"].casefold() == "ruby"

    monkeypatch.setattr(desktop_input, "active_target", lambda: None)

    opened_apps: list[str] = []

    class _DummyInterp(CommandInterpreter):
        def interpret(self, ctx, tools):
            return DirectReply(message="não deve cair aqui")

    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        registry = FunctionRegistry()
        registry.register(
            name="open_app",
            description="fake",
            args_model=OpenAppArgs,
            handler=lambda args: (opened_apps.append(args.app_name), ActionResult(success=True, message="ok"))[1],
            safety_level=SafetyLevel.SAFE,
        )
        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
            interpreter=_DummyInterp(),
            tts_engine=NullTTSEngine(),
        )
        res = orch.process_text("Abre o Ruby e digita boa noite", source="text", speak=False)
        assert "Deixe a janela de destino em foco" not in res.message
        assert res.state == AssistantState.AWAITING_CONFIRMATION
        assert res.confirmation_token is not None and res.confirmation_token.startswith("task:")
        assert opened_apps == ["Ruby"]
        assert orch.task_runner.active_task is not None
    finally:
        db.close()


def test_real_contracts_research_focus_insert_tts_and_creative_write(tmp_path, monkeypatch):
    """Valida os 6 bugs corrigidos usando os contratos reais de apps, research, writing e writing_input."""
    from panda import research, writing, writing_input
    from panda.actions.apps import OpenAppArgs
    from panda.actions.windows import WindowTargetArgs
    from panda.ai.base import CommandInterpreter, DirectReply
    from panda.config import PandaConfig
    from panda.core.orchestrator import AssistantState, PandaOrchestrator
    from panda.registry.registry import FunctionRegistry
    from panda.registry.schema import ActionResult, SafetyLevel
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import (
        AppsRepo,
        HistoryRepo,
        RoutinesRepo,
        SettingsRepo,
        SitesRepo,
    )

    focused_calls: list[str] = []
    opened_calls: list[str] = []
    spoken_msgs: list[str] = []
    inserted: list[tuple[writing_input.Target, str]] = []
    interp_calls: list[str] = []

    class _SpyTTS:
        def speak(self, text: str) -> None:
            spoken_msgs.append(text)

    class _SpyInterp(CommandInterpreter):
        def interpret(self, ctx, tools):
            interp_calls.append(ctx.user_text)
            return DirectReply(message="não deveria chamar Ollama")

    # research.search com assinatura REAL retornando SearchResult REAL
    def _fake_search(query, endpoint, interpreter, cancelled, *, deep=False, links=(), document=""):
        assert deep is True
        return research.SearchResult(
            answer="Godot 4.4 trouxe melhorias de renderização e GDScript.",
            sources=[("Godot Blog", "https://godotengine.org")],
        )

    monkeypatch.setattr(research, "search", _fake_search)

    # writing.generate gerando poesia real
    def _fake_generate(interpreter, req, *, original="", evidence="", revision="", on_chunk, cancelled):
        return "No brilho da tela, nasce a poesia."

    monkeypatch.setattr(writing, "generate", _fake_generate)

    # writing_input.target() e insert() com tipo REAL Target
    real_target = writing_input.Target(window=(4321, 99, "Ruby"), focus=111, flutter=True)
    target_behavior = {"fail": True}

    def _fake_target():
        if target_behavior["fail"]:
            raise RuntimeError("Coloque o cursor em um campo de texto.")
        return real_target

    def _fake_insert(target, text, original=""):
        assert isinstance(target, writing_input.Target)
        inserted.append((target, text))
        return True

    monkeypatch.setattr(writing_input, "target", _fake_target)
    monkeypatch.setattr(writing_input, "insert", _fake_insert)

    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        registry = FunctionRegistry()
        registry.register(
            name="focus_window",
            description="fake focus",
            args_model=WindowTargetArgs,
            handler=lambda args: (focused_calls.append(args.app_name), ActionResult(success=False, message="não aberto"))[1],
            safety_level=SafetyLevel.SAFE,
        )
        registry.register(
            name="open_app",
            description="fake open",
            args_model=OpenAppArgs,
            handler=lambda args: (opened_calls.append(args.app_name), ActionResult(success=True, message="aberto"))[1],
            safety_level=SafetyLevel.SAFE,
        )
        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
            interpreter=_SpyInterp(),
            tts_engine=_SpyTTS(),
        )

        # A) Pesquisa + escrita -> usa focus_window(app_name) -> open_app(app_name) -> TTS curto -> pausa se target() falhar
        r1 = orch.process_text(
            "Pesquise as novidades do Godot, abra o Ruby e escreva um resumo organizado.",
            source="voice",
            speak=True,
        )
        assert r1.state == AssistantState.AWAITING_CONFIRMATION
        assert r1.confirmation_token is not None and r1.confirmation_token.startswith("task:")
        assert focused_calls == ["Ruby"]
        assert opened_calls == ["Ruby"]
        assert "Godot 4.4" in r1.message
        # TTS da prévia é curto (não recita o rascunho inteiro)
        assert "Godot 4.4" not in spoken_msgs[-1]
        assert "Posso inserir?" in spoken_msgs[-1]

        # Fala desconexa enquanto pausado NÃO vaza para o Ollama
        r_hold = orch.process_text("talvez depois eu veja isso", source="voice", speak=False)
        assert r_hold.state == AssistantState.AWAITING_CONFIRMATION
        assert interp_calls == []

        # Se writing_input.target() lançar RuntimeError ao confirmar, pausa pedindo foco (não quebra)
        r_need_cursor = orch.process_text("Sim, pode inserir", source="voice", speak=False)
        assert r_need_cursor.state == AssistantState.AWAITING_CONFIRMATION
        assert inserted == []

        # Usuário coloca o cursor e clica no botão "Inserir" (confirm_pending("task:..."))
        target_behavior["fail"] = False
        r_done = orch.confirm_pending(r_need_cursor.confirmation_token, approved=True, speak=False)
        assert r_done.verification == "verified"
        assert len(inserted) == 1
        assert isinstance(inserted[0][0], writing_input.Target)

        # B) "Abre o Ruby e escreva uma poesia" gera texto via writing.generate (não cola literal)
        r_poem = orch.process_text("Abre o Ruby e escreva uma poesia", source="voice", speak=False)
        assert r_poem.state == AssistantState.AWAITING_CONFIRMATION
        assert "No brilho da tela, nasce a poesia." in r_poem.message
        assert orch.confirm_pending(r_poem.confirmation_token, approved=False, speak=False).status == "cancelled"
    finally:
        db.close()


def test_open_and_write_task_parser_flow_and_registry(tmp_path):
    from panda.actions.core_actions import register_core_actions
    from panda.config import PandaConfig
    from panda.core.task_runner import build_open_and_write_plan, parse_open_and_write_task
    from panda.registry.registry import FunctionRegistry
    from panda.registry.schema import ActionDependencies
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import (
        AppsRepo,
        HistoryRepo,
        RoutinesRepo,
        SettingsRepo,
        SitesRepo,
    )

    # 1. Parser: "Abre o Ruby e digita boa noite"
    p1 = parse_open_and_write_task("Abre o Ruby e digita boa noite")
    assert p1 is not None
    assert p1["target_app"].casefold() == "ruby"
    assert p1["text"] == "boa noite"

    # 2. Parser: "Vai no Ruby e digita boa noite na minha nota do Godot"
    p2 = parse_open_and_write_task("Vai no Ruby e digita boa noite na minha nota do Godot")
    assert p2 is not None
    assert p2["target_app"].casefold() == "ruby"
    assert p2["text"] == "boa noite"

    # Não deve capturar pedidos de pesquisa
    assert parse_open_and_write_task("Pesquise Godot e abra o Ruby e escreva um resumo") is None

    # 3. Fluxo completo: abrir/focar -> prévia/confirmação -> inserção única
    insert_calls = 0
    runner = TaskRunner(uia_observer=lambda: _win(hwnd=400, process_name="ruby.exe", value_preview="boa noite"))
    runner.register_handler(
        "open_or_focus_app",
        lambda p, s: (p.shared_data.setdefault("target_hwnd", 400), StepResult(output="ruby"))[1],
    )
    runner.register_handler(
        "confirm_preview",
        lambda p, s: StepResult(
            verification=VerificationStatus.WAITING,
            message=f"Prévia: {p.shared_data['draft_text']}",
            pause=True,
            pause_reason="Aguardando confirmação.",
        ),
    )

    def _insert(p, s):
        nonlocal insert_calls
        insert_calls += 1
        return StepResult(verification=VerificationStatus.VERIFIED, message="Inserido.")

    runner.register_handler("insert_text", _insert)

    plan = build_open_and_write_plan(
        goal="Abre o Ruby e digita boa noite",
        target_app=p1["target_app"],
        draft_text=p1["text"],
    )
    r1 = runner.start(plan)
    assert r1.task_status == TaskStatus.PAUSED
    assert insert_calls == 0

    r2 = runner.resume(approved=True)
    assert r2.task_status == TaskStatus.COMPLETED
    assert r2.verification == VerificationStatus.VERIFIED
    assert insert_calls == 1

    # 4. Ação registrada no FunctionRegistry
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
        register_core_actions(registry, deps)
        assert "open_and_write_task" in registry
        spec, validated = registry.validate_call(
            "open_and_write_task",
            {"target_app": "Ruby", "text": "boa noite"},
        )
        res = spec.handler(validated)
        assert res.success is True
        assert res.data["open_and_write_task"] == {"target_app": "Ruby", "text": "boa noite"}
    finally:
        db.close()


def test_e2e_composite_task_verified_and_inconclusive_no_duplicate():
    for scenario in ("native_verified", "ruby_inconclusive"):
        insert_calls = 0
        current_snap = _win(hwnd=200, process_name="ruby.exe", coverage="full", value_preview="")

        def _observer() -> UIWindowSnapshot:
            return current_snap

        runner = TaskRunner(uia_observer=_observer)

        def _research(plan, step):
            plan.shared_data["research_summary"] = "- Godot 4.4 lançado"
            return StepResult(output="- Godot 4.4 lançado", message="Pesquisa ok.")

        def _prepare(plan, step):
            draft = f"Novidades:\n{plan.shared_data['research_summary']}"
            plan.shared_data["draft_text"] = draft
            return StepResult(output=draft, message="Prévia pronta.")

        def _open(plan, step):
            plan.shared_data["target_hwnd"] = 200
            return StepResult(output="ruby", message="Ruby focado.")

        def _confirm(plan, step):
            return StepResult(
                verification=VerificationStatus.WAITING,
                message=f"Prévia:\n{plan.shared_data['draft_text']}\nPosso inserir?",
                pause=True,
                pause_reason="Aguardando confirmação da prévia.",
            )

        def _insert(plan, step):
            nonlocal insert_calls, current_snap
            insert_calls += 1
            if scenario == "native_verified":
                current_snap = _win(
                    hwnd=200,
                    process_name="ruby.exe",
                    coverage="full",
                    value_preview=plan.shared_data["draft_text"],
                )
                return StepResult(
                    verification=VerificationStatus.VERIFIED,
                    message="Texto inserido e conferido no editor.",
                )
            return StepResult(
                verification=VerificationStatus.INCONCLUSIVE,
                message="Texto enviado, mas o aplicativo não expõe o conteúdo para confirmação automática.",
            )

        runner.register_handler("research", _research)
        runner.register_handler("prepare_text", _prepare)
        runner.register_handler("open_or_focus_app", _open)
        runner.register_handler("confirm_preview", _confirm)
        runner.register_handler("insert_text", _insert)

        plan = build_research_write_plan(
            goal="Pesquise as novidades do Godot, abra o Ruby e escreva um resumo organizado.",
            query="novidades do Godot",
            target_app="ruby",
            writing_prompt="escreva um resumo organizado",
        )
        r1 = runner.start(plan)
        assert r1.task_status == TaskStatus.PAUSED
        assert insert_calls == 0

        r2 = runner.resume(approved=True)
        assert r2.task_status == TaskStatus.COMPLETED
        assert insert_calls == 1
        assert runner.active_task is None
        if scenario == "native_verified":
            assert r2.verification == VerificationStatus.VERIFIED
        else:
            assert r2.verification == VerificationStatus.INCONCLUSIVE


def test_pause_on_modal_or_wrong_window_then_resume():
    insert_calls = 0
    snap_state = {"snap": _win(hwnd=300, process_name="notepad.exe", has_modal_dialog=True)}
    runner = TaskRunner(uia_observer=lambda: snap_state["snap"])

    runner.register_handler("research", lambda p, s: StepResult(output="ok"))
    runner.register_handler("prepare_text", lambda p, s: StepResult(output="texto"))
    runner.register_handler(
        "open_or_focus_app",
        lambda p, s: StepResult(output=p.shared_data.setdefault("target_hwnd", 300) or 300),
    )
    runner.register_handler(
        "confirm_preview",
        lambda p, s: StepResult(verification=VerificationStatus.WAITING, pause=True, pause_reason="prévia"),
    )

    def _insert(p, s):
        nonlocal insert_calls
        insert_calls += 1
        return StepResult(verification=VerificationStatus.VERIFIED, message="Inserido.")

    runner.register_handler("insert_text", _insert)

    plan = build_research_write_plan(
        goal="teste modal",
        query="godot",
        target_app="notepad",
        writing_prompt="resumo",
    )
    assert runner.start(plan).task_status == TaskStatus.PAUSED

    # Diálogo modal bloqueia inserção e pausa novamente
    r_modal = runner.resume(approved=True)
    assert r_modal.task_status == TaskStatus.PAUSED
    assert r_modal.verification == VerificationStatus.WAITING
    assert insert_calls == 0

    # Janela errada também pausa
    snap_state["snap"] = _win(hwnd=999, process_name="discord.exe")
    r_wrong = runner.resume()
    assert r_wrong.task_status == TaskStatus.PAUSED
    assert insert_calls == 0

    # Usuário corrige o foco e retoma -> conclui uma única vez
    snap_state["snap"] = _win(hwnd=300, process_name="notepad.exe")
    r_done = runner.resume()
    assert r_done.task_status == TaskStatus.COMPLETED
    assert insert_calls == 1


def test_update_target_during_pause_and_cancel():
    runner = TaskRunner()
    opened: list[str] = []

    runner.register_handler("research", lambda p, s: StepResult(output="ok"))
    runner.register_handler("prepare_text", lambda p, s: StepResult(output="texto"))
    runner.register_handler(
        "open_or_focus_app",
        lambda p, s: (opened.append(p.shared_data["target_app"]), StepResult(output=p.shared_data["target_app"]))[1],
    )
    runner.register_handler(
        "confirm_preview",
        lambda p, s: StepResult(verification=VerificationStatus.WAITING, pause=True, pause_reason="prévia"),
    )
    insert_calls = 0
    runner.register_handler(
        "insert_text",
        lambda p, s: StepResult(verification=VerificationStatus.VERIFIED, message="ok"),
    )

    plan = build_research_write_plan(
        goal="teste troca",
        query="godot",
        target_app="ruby",
        writing_prompt="resumo",
    )
    assert runner.start(plan).task_status == TaskStatus.PAUSED
    assert opened == ["ruby"]

    # Troca destino para notepad
    runner.update_target("notepad")
    r_pause = runner.resume()
    assert r_pause.task_status == TaskStatus.PAUSED
    assert opened == ["ruby", "notepad"]

    # Cancela tarefa pausada sem executar insert_text
    r_cancel = runner.cancel()
    assert r_cancel.task_status == TaskStatus.CANCELLED
    assert runner.active_task is None
    assert insert_calls == 0
