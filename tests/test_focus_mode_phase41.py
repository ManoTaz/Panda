"""Testes unitários e de integração da Fase 4.1 — Modo Foco."""

from __future__ import annotations

from pathlib import Path

from panda.actions.focus import register_focus_actions
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.focus_mode import FocusModeService, classify_focus_screen
from panda.storage.database import DatabaseManager
from panda.storage.repositories import FocusRepo


def _make_repo(tmp_path: Path) -> tuple[DatabaseManager, FocusRepo]:
    db = DatabaseManager(tmp_path / "focus.db")
    db.initialize()
    return db, FocusRepo(db)


def test_focus_session_persistence_and_summary(tmp_path: Path):
    db, repo = _make_repo(tmp_path)
    try:
        assert db.applied_migrations() == [1, 2, 3, 4, 5]
        now = [0.0]
        svc = FocusModeService(focus_repo=repo, config=PandaConfig(), clock=lambda: now[0])
        svc.start_session("Estudar Godot", duration_minutes=1)

        now[0] += 30.0
        r1 = svc.tick("code.exe", "player.gd - VS Code", elapsed_s=30.0)
        assert r1.verdict == "focused"
        assert r1.session_completed is False

        now[0] += 35.0
        r2 = svc.tick("code.exe", "enemy.gd - VS Code", elapsed_s=35.0)
        assert r2.session_completed is True
        assert "concluída" in (r2.completion_message or "").casefold()

        summary = repo.get_summary(days=7)
        assert summary["session_count"] == 1
        assert summary["completed_count"] == 1
        assert summary["focused_seconds"] == 65.0
        assert svc.active_session is None
    finally:
        db.close()


def test_youtube_hybrid_classification_visual_cache_grace_and_cooldown(tmp_path: Path):
    db, repo = _make_repo(tmp_path)
    try:
        now = [0.0]
        visual_calls: list[tuple[str, str]] = []

        def _visual(goal: str, title: str):
            visual_calls.append((goal, title))
            return "focused"

        cfg = PandaConfig(
            focus_grace_seconds=15,
            focus_nudge_cooldown_s=75,
            focus_visual_check_enabled=True,
        )
        svc = FocusModeService(
            focus_repo=repo,
            config=cfg,
            visual_classifier=_visual,
            clock=lambda: now[0],
        )
        svc.start_session("Estudar Godot", duration_minutes=25)

        # Título contém termo do objetivo -> focused sem chamar visão.
        assert svc.evaluate_window("chrome.exe", "YouTube - Tutorial Godot 4") == "focused"
        assert visual_calls == []

        # Título ambíguo -> chama visão apenas 1 vez (cache na sessão).
        assert svc.evaluate_window("chrome.exe", "YouTube") == "focused"
        assert svc.evaluate_window("chrome.exe", "YouTube") == "focused"
        assert len(visual_calls) == 1

        # Distração clara respeita grace_seconds e cooldown.
        t0 = svc.tick("chrome.exe", "Reddit - r/memes", elapsed_s=4.0)
        assert t0.verdict == "distracted" and t0.nudge_message is None

        now[0] += 16.0
        t1 = svc.tick("chrome.exe", "Reddit - r/memes", elapsed_s=16.0)
        assert t1.nudge_message is not None and "Godot" in t1.nudge_message

        # Dentro do cooldown de 75s -> não repete aviso.
        now[0] += 20.0
        t2 = svc.tick("chrome.exe", "Reddit - r/memes", elapsed_s=20.0)
        assert t2.nudge_message is None
    finally:
        db.close()


def test_temp_exception_and_gentle_auto_close_safety(tmp_path: Path):
    db, repo = _make_repo(tmp_path)
    try:
        now = [0.0]
        closed_hwnds: list[int] = []
        cfg = PandaConfig(
            focus_grace_seconds=0,
            focus_nudge_cooldown_s=60,
            focus_auto_close_enabled=False,  # default seguro
        )
        svc = FocusModeService(
            focus_repo=repo,
            config=cfg,
            gentle_closer=lambda h: closed_hwnds.append(h) or True,
            clock=lambda: now[0],
        )
        svc.start_session("Trabalhar", duration_minutes=25)
        svc.add_temp_exception("discord", minutes=5)
        assert svc.evaluate_window("discord.exe", "Discord") == "focused"

        # Após expirar a exceção, volta a detectar distração.
        now[0] += 301.0
        assert svc.evaluate_window("discord.exe", "Discord") == "distracted"

        # Com focus_auto_close_enabled=False, nunca fecha janela.
        res_no_close = svc.tick("discord.exe", "Discord", hwnd=42)
        assert res_no_close.nudge_message is not None
        assert closed_hwnds == []

        # Habilitando auto_close gentil: fecha app comum após avisar, mas NUNCA processo crítico.
        cfg.focus_auto_close_enabled = True
        now[0] += 10.0
        res_close = svc.tick("discord.exe", "Discord", hwnd=42)
        assert res_close.gentle_closed is True
        assert closed_hwnds == [42]

        res_sys = svc.tick("csrss.exe", "System", hwnd=99)
        assert res_sys.gentle_closed is False
        assert closed_hwnds == [42]
    finally:
        db.close()


def test_focus_actions_registration_and_tool_catalog(tmp_path: Path):
    db, _repo = _make_repo(tmp_path)
    try:
        reg = FunctionRegistry()
        deps = ActionDependencies(
            config=PandaConfig(data_dir=tmp_path, db_path=tmp_path / "focus.db"),
            db=db,
            settings_repo=None,  # type: ignore[arg-type]
            apps_repo=None,  # type: ignore[arg-type]
            sites_repo=None,  # type: ignore[arg-type]
            routines_repo=None,  # type: ignore[arg-type]
            history_repo=None,  # type: ignore[arg-type]
            registry=reg,
            confirmation_gate=None,  # type: ignore[arg-type]
        )
        register_focus_actions(reg, deps)
        for name in ("start_focus_mode", "stop_focus_mode", "focus_temp_exception", "focus_status"):
            assert name in reg
            assert reg.get(name).requires_confirmation is False

        tools = [{"function": {"name": s.name}} for s in reg.list_specs()] + [
            {"function": {"name": "change_volume"}},
        ]
        sel_focus = {t["function"]["name"] for t in select_tools("ativa o modo foco por 25 minutos", tools)}
        assert "start_focus_mode" in sel_focus
        sel_exc = {t["function"]["name"] for t in select_tools("me da 5 minutos no discord", tools)}
        assert "focus_temp_exception" in sel_exc
        sel_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
        assert "start_focus_mode" not in sel_vol
    finally:
        db.close()


def test_classify_focus_screen_mappings_error_fallback_and_closes_image():
    class _FakeImage:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    # FOCO -> focused
    img1 = _FakeImage()
    v1 = classify_focus_screen(
        "Estudar Godot",
        "YouTube",
        interpreter=object(),
        capture_fn=lambda: img1,
        analyzer=lambda _interp, _prompt, _imgs: "FOCO",
    )
    assert v1 == "focused"
    assert img1.closed is True

    # DISTRAÇÃO / DISTRACAO -> distracted
    img2 = _FakeImage()
    v2 = classify_focus_screen(
        "Estudar Godot",
        "YouTube",
        interpreter=object(),
        capture_fn=lambda: img2,
        analyzer=lambda _interp, _prompt, _imgs: "DISTRAÇÃO",
    )
    assert v2 == "distracted"
    assert img2.closed is True

    # Erro / timeout / modelo não local -> degrada com segurança para focused e fecha imagem
    img3 = _FakeImage()

    def _boom(_interp, _prompt, _imgs):
        raise RuntimeError("timeout do modelo local")

    v3 = classify_focus_screen(
        "Estudar Godot",
        "YouTube",
        interpreter=object(),
        capture_fn=lambda: img3,
        analyzer=_boom,
    )
    assert v3 == "focused"
    assert img3.closed is True

