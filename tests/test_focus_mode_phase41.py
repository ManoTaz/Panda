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


def test_browser_in_allowed_apps_still_filters_distraction_tabs():
    svc = FocusModeService()
    svc.start_session("Estudar cibersegurança", duration_minutes=40, allowed_apps=["chrome.exe"])
    assert svc.evaluate_window("chrome.exe", "Curso de cibersegurança Google") == "focused"
    assert svc.evaluate_window("chrome.exe", "Instagram - Feed") == "distracted"
    assert svc.evaluate_window("chrome.exe", "YouTube") == "distracted"
    assert svc.evaluate_window("steam.exe", "Steam") == "distracted"

    svc.start_session("Estudar cibersegurança", duration_minutes=40, allowed_apps=["zen.exe"])
    assert svc.evaluate_window("zen.exe", "Curso de cibersegurança Google") == "focused"
    assert svc.evaluate_window("zen.exe", "YouTube - Gameplay") == "distracted"


def test_focus_allowed_apps_is_overridable_in_config():
    from panda.config import OVERRIDABLE_SETTING_KEYS

    assert "focus_allowed_apps" in OVERRIDABLE_SETTING_KEYS


def test_focus_avatar_red_mode_and_status_append_system_message():
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from panda.core.orchestrator import AssistantState
    from panda.gui.avatar_art import draw_avatar

    app = QApplication.instance() or QApplication([])
    assert app is not None
    img = QImage(88, 88, QImage.Format.Format_ARGB32)
    img.fill(0)
    with QPainter(img) as p:
        draw_avatar(p, AssistantState.IDLE, 0.0, 0.0, False, focus_mode=True)
    # Verifica que o anel/bolinha vermelha foi pintado no canvas.
    red_pixels = 0
    for y in range(88):
        for x in range(88):
            c = img.pixelColor(x, y)
            if c.alpha() > 100 and c.red() > 200 and c.green() < 130:
                red_pixels += 1
    assert red_pixels > 50


def test_countdown_badge_formats_and_updates_focus_and_timer():
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from panda.gui.floating_avatar import _format_countdown
    from panda.services.reminders import RemindersService

    assert _format_countdown(45) == "00:45"
    assert _format_countdown(255) == "04:15"
    assert _format_countdown(3661) == "1:01:01"

    svc = FocusModeService()
    svc.start_session("Estudar", duration_minutes=10)
    assert 590 <= svc.remaining_seconds() <= 600

    now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    fake_repo = Mock()
    fake_entry = Mock(kind="timer", title="Pausa", trigger_at=(now + timedelta(minutes=3, seconds=10)).isoformat())
    fake_repo.list_pending.return_value = [fake_entry]
    rem = RemindersService(fake_repo)
    nxt = rem.next_timer_remaining(now=now)
    assert nxt == ("Pausa", 190)

    # Renderiza _CountdownBadgePopup de verdade para garantir zero NameError no paintEvent.
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from panda.gui.floating_avatar import _CountdownBadgePopup

    app = QApplication.instance() or QApplication([])
    assert app is not None
    popup = _CountdownBadgePopup()
    assert popup.update_values(2400, 300) is True
    rendered = popup.grab()
    img = rendered.toImage()
    opaque = sum(
        1 for y in range(img.height()) for x in range(img.width())
        if img.pixelColor(x, y).alpha() > 100
    )
    assert opaque > 100


def test_parse_timer_command_variants_and_exclusions():
    from panda.services.reminders import parse_timer_command

    assert parse_timer_command("Inicie um timer de cinco minutos.") == (5.0, "Temporizador")
    assert parse_timer_command("Panda, coloca um temporizador de 2 minutos para pausa") == (2.0, "Pausa")
    assert parse_timer_command("Marca um timer de meia hora") == (30.0, "Temporizador")
    assert parse_timer_command("Timer de 30 segundos") == (0.5, "Temporizador")
    assert parse_timer_command("cria um timer de 2 minutos e meio") == (2.5, "Temporizador")
    assert parse_timer_command("como funciona um timer de 5 minutos?") is None
    assert parse_timer_command("coloca um timer de 5 minutos e abre o Chrome") is None


def test_parse_stop_focus_command_variants():
    from panda.services.focus_mode import parse_stop_focus_command

    for phrase in (
        "Panda, cancela o modo foco",
        "Encerra o modo foco",
        "Para o foco por favor",
        "Sai do modo foco",
        "Desativa a sessão de foco",
    ):
        assert parse_stop_focus_command(phrase) is True, phrase

    for other in ("Ativa o modo foco", "Como está o modo foco?", "Cancela o timer"):
        assert parse_stop_focus_command(other) is False, other


def test_focus_nudge_messages_rotate_and_include_friendly_window_name():
    now = [0.0]
    svc = FocusModeService(clock=lambda: now[0])
    svc.start_session("Estudar cibersegurança", duration_minutes=20, allowed_apps=["code.exe"])

    messages: list[str] = []
    for proc, title in [("steam.exe", "Steam"), ("chrome.exe", "YouTube"), ("chrome.exe", "Instagram - Feed")]:
        svc.tick(proc, title, elapsed_s=4.0)
        now[0] += 20.0
        res = svc.tick(proc, title, elapsed_s=4.0)
        assert res.nudge_message is not None
        messages.append(res.nudge_message)
        # Respeita cooldown antes do próximo aviso
        now[0] += 80.0
        svc.tick("code.exe", "main.py", elapsed_s=4.0)

    assert len(set(messages)) == 3
    assert "Steam" in messages[0]
    assert "YouTube" in messages[1]
    assert "Instagram" in messages[2]
    assert all("Estudar cibersegurança" in m for m in messages)


def test_avatar_stop_focus_menu_action_tracks_focus_state():
    from PySide6.QtWidgets import QApplication

    from panda.gui.floating_avatar import FloatingAvatarWidget

    app = QApplication.instance() or QApplication([])
    assert app is not None
    av = FloatingAvatarWidget()
    assert av._action_stop_focus.isVisible() is False
    av.set_focus_badge(15)
    assert av._action_stop_focus.isVisible() is True
    av.set_focus_badge(None)
    assert av._action_stop_focus.isVisible() is False


def test_parse_start_focus_command_variants_and_exclusions():
    from panda.services.focus_mode import parse_start_focus_command

    assert parse_start_focus_command("Inicia o modo foco por 40 minutos para estudar cibersegurança.") == (
        "estudar cibersegurança",
        40,
    )
    assert parse_start_focus_command("Panda, ativa o modo foco de meia hora pra estudar Python") == (
        "estudar Python",
        30,
    )
    assert parse_start_focus_command("Começa o modo foco") == ("foco", 25)
    assert parse_start_focus_command("Ativa o modo foco por 10 minutos e abre o VS Code") is None
    assert parse_start_focus_command("Ativa o modo foco, apps liberados é só o navegador") is None


def test_parse_cancel_timer_command_and_cancel_pending_timers():
    from unittest.mock import Mock

    from panda.services.reminders import RemindersService, parse_cancel_timer_command

    for phrase in (
        "Panda, cancela o timer",
        "Encerra os timers",
        "Para o temporizador por favor",
        "Apaga todos os timers",
    ):
        assert parse_cancel_timer_command(phrase) is True, phrase

    assert parse_cancel_timer_command("Cancela o modo foco") is False
    assert parse_cancel_timer_command("Inicia um timer de 5 minutos") is False

    repo = Mock()
    t1 = Mock(id=1, kind="timer")
    t2 = Mock(id=2, kind="reminder")
    t3 = Mock(id=3, kind="timer")
    repo.list_pending.return_value = [t1, t2, t3]
    repo.cancel.return_value = True
    svc = RemindersService(repo)
    assert svc.cancel_pending_timers() == 2
    assert repo.cancel.call_args_list[0].args == (1,)
    assert repo.cancel.call_args_list[1].args == (3,)


def test_browser_closes_only_tab_and_never_chain_closes_windows():
    from types import SimpleNamespace

    now = [0.0]
    win_closed: list[int] = []
    tabs_closed: list[tuple[int, str]] = []
    cfg = SimpleNamespace(focus_auto_close_enabled=True, focus_grace_seconds=15, focus_nudge_cooldown_s=75)
    svc = FocusModeService(
        config=cfg,
        gentle_closer=lambda hwnd: (win_closed.append(hwnd) or True),
        tab_closer=lambda hwnd, title: (tabs_closed.append((hwnd, title)) or True),
        clock=lambda: now[0],
    )
    svc.start_session("Estudar programação", duration_minutes=20, allowed_apps=["code.exe"])

    # 1. Fica 15s no YouTube -> avisa, ainda NÃO fecha.
    svc.tick("chrome.exe", "YouTube - Vídeo aleatório", elapsed_s=4.0, hwnd=101)
    now[0] += 16.0
    r_nudge = svc.tick("chrome.exe", "YouTube - Vídeo aleatório", elapsed_s=4.0, hwnd=101)
    assert r_nudge.nudge_message is not None
    assert r_nudge.gentle_closed is False
    assert tabs_closed == [] and win_closed == []

    # 2. Continua na mesma aba -> fecha APENAS a aba (tab_closer), nunca WM_CLOSE no navegador!
    now[0] += 4.0
    r_close = svc.tick("chrome.exe", "YouTube - Vídeo aleatório", elapsed_s=4.0, hwnd=101)
    assert r_close.gentle_closed is True
    assert tabs_closed == [(101, "YouTube - Vídeo aleatório")]
    assert win_closed == []

    # 3. Imediatamente revela outra aba distraída (Instagram) -> NÃO fecha em cadeia!
    now[0] += 4.0
    r_next = svc.tick("chrome.exe", "Instagram - Feed", elapsed_s=4.0, hwnd=101)
    assert r_next.gentle_closed is False
    assert len(tabs_closed) == 1

    # 4. Abre outra janela distraída (Steam) -> NÃO fecha instantaneamente!
    now[0] += 4.0
    r_steam = svc.tick("steam.exe", "Steam", elapsed_s=4.0, hwnd=202)
    assert r_steam.gentle_closed is False
    assert win_closed == []


def test_classify_focus_screen_sends_window_title_and_json_schema():
    from unittest.mock import patch

    class _Img:
        closed = False

        def close(self):
            self.closed = True

    img = _Img()
    captured_kwargs: dict = {}

    def _fake_analyze(_interp, _prompt, _imgs, **kwargs):
        captured_kwargs.update(kwargs)
        return '{"verdict": "DISTRACAO"}'

    with patch("panda.vision_model.analyze", side_effect=_fake_analyze):
        verdict = classify_focus_screen(
            "estudar programação",
            "The Grinch #32 - YouTube — Zen Browser",
            interpreter=object(),
            image=img,
        )
    assert verdict == "distracted"
    assert "The Grinch #32" in captured_kwargs.get("text", "")
    assert "schema" in captured_kwargs
    assert img.closed is True

