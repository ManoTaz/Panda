"""Janela principal do Panda com navegação lateral e as 7 visões obrigatórias."""

from __future__ import annotations

import threading

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QColor, QKeySequence, QLinearGradient, QPainter, QRadialGradient, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from panda.audio.wake_word import WakeWordListener
from panda.core.orchestrator import (
    AssistantState,
    FollowupCapture,
    PandaOrchestrator,
    PipelineResult,
    PromptFollowupCapture,
    QuestionCapture,
)
from panda.core.task_runner import TaskStatus
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.hotkey import GlobalHotkeyManager
from panda.gui.quick_dialogs import QuickInputDialog, TextDisplayDialog
from panda.gui.theme import (
    apply_windows_backdrop,
    build_app_stylesheet,
    create_bamboo_accent_pixmap,
    create_lucide_icon,
    create_panda_icon,
)
from panda.gui.tray import PandaTrayIcon
from panda.gui.vision import VisionCapture
from panda.gui.views import (
    AppsView,
    HistoryView,
    KnowledgeView,
    PreferencesView,
    RoutinesView,
    SitesView,
    StatusView,
    VoiceAISettingsView,
)
from panda.storage.repositories import MemoriesRepo
from panda.gui.worker import PipelineWorker
from panda.tts.kokoro_tts import KokoroTTSEngine


class _NoirBackdropWidget(QWidget):
    """Fundo escuro com halos radiais verde menta suaves atrás dos cards de vidro."""

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())

        base = QLinearGradient(0.0, 0.0, w, h)
        base.setColorAt(0.0, QColor("#06090a"))
        base.setColorAt(0.5, QColor("#0a1010"))
        base.setColorAt(1.0, QColor("#060809"))
        painter.fillRect(self.rect(), base)

        orb1 = QRadialGradient(QPointF(w * 0.14, h * 0.14), max(w, h) * 0.56)
        orb1.setColorAt(0.0, QColor(112, 244, 177, 46))
        orb1.setColorAt(0.45, QColor(69, 230, 149, 16))
        orb1.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), orb1)

        orb2 = QRadialGradient(QPointF(w * 0.86, h * 0.82), max(w, h) * 0.50)
        orb2.setColorAt(0.0, QColor(69, 230, 149, 36))
        orb2.setColorAt(0.5, QColor(16, 185, 129, 12))
        orb2.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), orb2)

        orb3 = QRadialGradient(QPointF(w * 0.55, h * 0.42), max(w, h) * 0.36)
        orb3.setColorAt(0.0, QColor(255, 255, 255, 18))
        orb3.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), orb3)

        painter.end()
        super().paintEvent(event)


class _TopHeaderFrame(QFrame):
    """Cabeçalho arrastável para janela sem barra nativa (duplo clique maximiza/restaura)."""

    def __init__(self, window: QMainWindow, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._win = window
        self._drag_offset = None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is None or isinstance(child, QLabel):
                wh = self._win.windowHandle()
                if wh is not None and wh.startSystemMove():
                    event.accept()
                    return
                self._drag_offset = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is None or isinstance(child, QLabel):
                if self._win.isMaximized():
                    self._win.showNormal()
                else:
                    self._win.showMaximized()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    """Janela principal PySide6 integrando as 7 visões, worker, bandeja e atalho global."""

    _show_text_window_sig = Signal(str, str)
    _request_user_input_sig = Signal(str, str, object, object)

    def __init__(
        self,
        orchestrator: PandaOrchestrator,
        *,
        hotkey_manager: GlobalHotkeyManager | None = None,
        mute_hotkey_manager: GlobalHotkeyManager | None = None,
        tray_icon: PandaTrayIcon | None = None,
        floating_avatar: FloatingAvatarWidget | None = None,
        minimize_to_tray: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.orchestrator = orchestrator
        if isinstance(orchestrator.tts_engine, KokoroTTSEngine) and not orchestrator.silent_mode:
            orchestrator.tts_engine.preload()
        self.hotkey_manager = hotkey_manager
        self.mute_hotkey_manager = mute_hotkey_manager
        self.tray_icon = tray_icon
        self.floating_avatar = floating_avatar
        self.force_quit = False
        self._minimize_to_tray = minimize_to_tray
        self._tray_notified = False
        self._is_shut_down = False
        self._typed_turn = None
        self._question_count = 0
        self._followup_request: PipelineResult | None = None
        self._followup_capture: threading.Event | None = None
        self._followup_blocked = False
        self._restart_voice_after_interrupt = False
        self._was_conversing = False
        self._next_turn = QTimer(self)
        self._next_turn.setSingleShot(True)
        self._next_turn.setInterval(350)
        self._next_turn.timeout.connect(self._listen_next_turn)
        self.conversation_shortcut = QShortcut(QKeySequence("Ctrl+Shift+C"), self)
        self.conversation_shortcut.setAutoRepeat(False)
        self.conversation_shortcut.activated.connect(self.toggle_conversation)

        self.setWindowTitle("Panda — Assistente de Voz Desktop")
        self.setWindowIcon(create_panda_icon())
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setMouseTracking(True)
        self.resize(1060, 700)
        self.setMinimumSize(860, 560)
        self._glass_active = apply_windows_backdrop(self, enabled=True, style="acrylic")
        if self._glass_active:
            app_inst = QApplication.instance()
            if isinstance(app_inst, QApplication):
                app_inst.setStyleSheet(build_app_stylesheet(glass=True))

        self.vision = VisionCapture(self)
        self.cancel_vision_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.cancel_vision_shortcut.setContext(Qt.ApplicationShortcut)
        self.cancel_vision_shortcut.setEnabled(False)
        self.cancel_vision_shortcut.activated.connect(self._cancel_vision)
        self.orchestrator.vision_capture = self.vision.capture
        self._show_text_window_sig.connect(self._open_text_display_dialog)
        self._request_user_input_sig.connect(self._open_quick_input_dialog)
        self._text_dialogs: list[TextDisplayDialog] = []
        self.orchestrator.on_show_text_window = self._emit_show_text_window
        self.orchestrator.on_request_user_input = self._request_user_input_blocking
        if self.floating_avatar is not None:
            self.orchestrator.on_move_avatar = lambda pos: QTimer.singleShot(
                0, self.floating_avatar, lambda p=pos: self.floating_avatar.move_to_position(p)
            )
            self.orchestrator.on_pause_avatar_motion = lambda mins: QTimer.singleShot(
                0, self.floating_avatar, lambda m=mins: self.floating_avatar.pause_motion(m)
            )
            self.orchestrator.on_resume_avatar_motion = lambda: QTimer.singleShot(
                0, self.floating_avatar, self.floating_avatar.resume_motion
            )
        self.worker = PipelineWorker(self.orchestrator)
        self._writing = False
        self._writing_stopped = False
        self.worker.start()

        cfg = self.orchestrator.config
        wake_force_cpu = bool(getattr(cfg, "wake_word_force_cpu", True))
        self.wake_listener = WakeWordListener(
            wake_words=cfg.wake_words,
            whisper_model=cfg.wake_word_whisper_model,
            device="cpu" if wake_force_cpu else cfg.whisper_device,
            compute_type="int8" if wake_force_cpu else cfg.whisper_compute_type,
            language=cfg.whisper_language,
            input_device=cfg.audio_input_device,
            sample_rate=cfg.audio_sample_rate,
        )

        self._build_ui()
        self._connect_signals()
        self._sync_initial_state()
        self.emergency_key = GlobalHotkeyManager(hotkey_id=0x5041)
        self.emergency_key.install_filter()
        self.emergency_key.hotkey_triggered.connect(self._emergency_stop)
        self.preferences_view.emergency_changed.connect(self._register_emergency)
        self._register_emergency(cfg.emergency_stop_hotkey)
        self.status_view.emergency_stop_requested.connect(self._emergency_stop)
        if self.floating_avatar is not None:
            self.floating_avatar.emergency_stop_requested.connect(self._emergency_stop)
            self.floating_avatar.stop_focus_requested.connect(self._on_stop_focus_from_avatar)
            self.floating_avatar.free_vram_requested.connect(self._on_free_vram)
        if self.tray_icon is not None and hasattr(self.tray_icon, "free_vram_requested"):
            self.tray_icon.free_vram_requested.connect(self._on_free_vram)
        progress = self.status_view.task_progress
        progress.pause_requested.connect(self._pause_task)
        progress.resume_requested.connect(self._resume_task)
        self.progress_timer = QTimer(self)
        self.progress_timer.timeout.connect(self._refresh_progress)
        self.progress_timer.start(150)
        self._focus_timer = QTimer(self)
        self._focus_timer.setInterval(4000)
        self._focus_timer.timeout.connect(self._poll_focus_mode)
        self._focus_visual_busy = False
        self._reminders_timer = QTimer(self)
        self._reminders_timer.setInterval(5000)
        self._reminders_timer.timeout.connect(self._poll_reminders)
        QTimer.singleShot(0, self._check_overdue_reminders_startup)
        self._reminders_timer.start()
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._refresh_countdown_badge)
        self._countdown_timer.start()
        tts_eng = getattr(self.orchestrator, "tts_engine", None)
        if tts_eng is not None and callable(getattr(tts_eng, "warm_up_async", None)):
            tts_eng.warm_up_async()

    def _register_emergency(self, shortcut):
        ok, error = self.emergency_key.re_register(shortcut)
        if not ok:
            self.status_view.hotkey_banner.setText(f"Parada de emergência indisponível: {error}")
            self.status_view.hotkey_banner.show()

    def _on_free_vram(self) -> None:
        msg = self.orchestrator.free_vram()
        self.status_view.append_system_message(msg)
        if self.floating_avatar is not None:
            self.floating_avatar.show_bubble(msg, title="VRAM")

    def _pause_task(self):
        plan = self.orchestrator.task_runner.active_task
        if plan and plan.status == TaskStatus.RUNNING:
            plan.pause_requested = True

    def _resume_task(self):
        plan = self.orchestrator.task_runner.active_task
        if plan and plan.status == TaskStatus.PAUSED and plan.pause_requested:
            self.submit_confirmation(f"task:{plan.confirmation_id}", True)

    def _reminders_service(self):
        deps = getattr(self.orchestrator, "action_deps", None)
        return getattr(deps, "reminders_service", None) if deps is not None else None

    def _notify_reminder(self, title: str, message: str) -> None:
        self.status_view.append_system_message(message)
        if self.floating_avatar is not None:
            self.floating_avatar.bubble.show_message(message)
        if self.tray_icon is not None and hasattr(self.tray_icon, "notify"):
            try:
                self.tray_icon.notify(title, message)
            except Exception:
                pass
        if not getattr(self.orchestrator, "silent_mode", False):
            try:
                self.orchestrator._speak_safely(message)
            except Exception:
                pass

    def _check_overdue_reminders_startup(self) -> None:
        svc = self._reminders_service()
        if svc is None:
            return
        try:
            res = svc.check_overdue_on_startup()
        except Exception:
            return
        for entry in res.due_now:
            label = "Alarme" if entry.kind == "alarm" else ("Temporizador" if entry.kind == "timer" else "Lembrete")
            self._notify_reminder(label, f"{label}: {entry.title}!")
        if res.summary_message:
            self._notify_reminder("Lembretes perdidos", res.summary_message)

    def _poll_reminders(self) -> None:
        svc = self._reminders_service()
        if svc is None:
            return
        try:
            due = svc.poll_due()
        except Exception:
            return
        for entry in due:
            label = "Alarme" if entry.kind == "alarm" else ("Temporizador" if entry.kind == "timer" else "Lembrete")
            self._notify_reminder(label, f"{label}: {entry.title}!")

    def _focus_service(self):
        deps = getattr(self.orchestrator, "action_deps", None)
        svc = getattr(deps, "focus_service", None) if deps is not None else None
        if svc is not None and getattr(svc, "_visual_classifier", None) is None:
            from panda.services.focus_mode import classify_focus_screen

            svc._visual_classifier = lambda goal, title: classify_focus_screen(
                goal,
                title,
                interpreter=self.orchestrator.interpreter,
                capture_fn=self._grab_primary_screen_pil,
            )
        return svc

    @staticmethod
    def _grab_primary_screen_pil():
        import io

        from PIL import Image
        from PySide6.QtCore import QBuffer, QIODevice

        screen = QApplication.primaryScreen()
        if screen is None:
            return None
        pixmap = screen.grabWindow(0)
        if pixmap.isNull():
            return None
        qbuf = QBuffer()
        qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
        pixmap.save(qbuf, "PNG")
        data = bytes(qbuf.data())
        qbuf.close()
        return Image.open(io.BytesIO(data)).convert("RGB")

    def _on_stop_focus_from_avatar(self) -> None:
        svc = self._focus_service()
        if svc is None or not svc.is_active:
            self._set_focus_badges(None)
            self._refresh_countdown_badge()
            return
        rec = svc.stop_session(completed=False)
        self._set_focus_badges(None)
        self._focus_timer.stop()
        self._refresh_countdown_badge()
        focused_min = round((rec.focused_seconds if rec else 0.0) / 60.0, 1)
        msg = f"Modo Foco encerrado. Você ficou focado por {focused_min} minuto(s)."
        self.status_view.append_system_message(msg)
        if self.floating_avatar is not None:
            self.floating_avatar.show_bubble(msg, title="Panda — Modo Foco", timeout_ms=7000)
        self._speak_focus_message(msg)

    def _set_focus_badges(self, remaining_minutes: int | None) -> None:
        self.status_view.set_focus_badge(remaining_minutes)
        if self.floating_avatar is not None and hasattr(self.floating_avatar, "set_focus_badge"):
            self.floating_avatar.set_focus_badge(remaining_minutes)

    def _refresh_countdown_badge(self) -> None:
        if self.floating_avatar is None or not hasattr(self.floating_avatar, "set_countdowns"):
            return
        focus_s: int | None = None
        svc = self._focus_service()
        if svc is not None and svc.is_active:
            focus_s = svc.remaining_seconds() if hasattr(svc, "remaining_seconds") else svc.remaining_minutes() * 60
        timer_s: int | None = None
        rem_svc = self._reminders_service()
        if rem_svc is not None and hasattr(rem_svc, "next_timer_remaining"):
            try:
                nxt = rem_svc.next_timer_remaining()
                if nxt is not None:
                    timer_s = nxt[1]
            except Exception:
                timer_s = None
        self.floating_avatar.set_countdowns(focus_s, timer_s)

    def _speak_focus_message(self, message: str) -> None:
        if not message or getattr(self.orchestrator, "silent_mode", False):
            return
        tts = getattr(self.orchestrator, "tts_engine", None)
        if tts is None or not callable(getattr(tts, "speak", None)):
            return
        import threading

        def _speak_bg() -> None:
            try:
                tts.speak(message)
            except Exception:
                pass

        threading.Thread(target=_speak_bg, daemon=True).start()

    def _poll_focus_mode(self) -> None:
        svc = self._focus_service()
        if svc is None or not svc.is_active:
            self._set_focus_badges(None)
            self._focus_timer.stop()
            return
        self._set_focus_badges(svc.remaining_minutes())
        try:
            from panda.services.ui_automation import _get_foreground_window_info

            hwnd, title, proc = _get_foreground_window_info()
        except Exception:
            hwnd, title, proc = 0, "", ""
        if not proc:
            return
        # Classificação visual de abas ambíguas em thread separada para nunca travar a GUI.
        if svc.needs_visual_check(proc, title):
            if self._focus_visual_busy:
                return
            img = self._grab_primary_screen_pil()
            if img is not None:
                import threading

                from panda.services.focus_mode import classify_focus_screen

                goal = svc.active_session.goal if svc.active_session else ""
                self._focus_visual_busy = True

                def _classify_bg() -> None:
                    try:
                        verdict = classify_focus_screen(
                            goal,
                            title,
                            interpreter=self.orchestrator.interpreter,
                            image=img,
                        )
                        svc.cache_visual_verdict(proc, title, verdict)
                    finally:
                        self._focus_visual_busy = False

                threading.Thread(target=_classify_bg, daemon=True).start()
                return
        res = svc.tick(proc, title, elapsed_s=4.0, hwnd=hwnd or None)
        msg = res.completion_message or res.nudge_message
        if msg:
            self.status_view.append_system_message(msg)
            if self.floating_avatar is not None:
                self.floating_avatar.show_bubble(msg, title="Panda — Modo Foco", timeout_ms=8000)
            self._speak_focus_message(msg)
        if res.session_completed:
            self._set_focus_badges(None)
            self._focus_timer.stop()

    def _refresh_progress(self):
        svc = self._focus_service()
        if svc is not None and svc.is_active:
            self._set_focus_badges(svc.remaining_minutes())
            if not self._focus_timer.isActive():
                self._focus_timer.start()
        elif self._focus_timer.isActive():
            self._set_focus_badges(None)
            self._focus_timer.stop()
        plan = self.orchestrator.task_runner.active_task
        demo = self.orchestrator.ui_workflow.demo
        button = self.status_view.procedures_button
        label = ("● Gravando" if demo.recorder.active else "Revisar gravação") if demo else "Procedimentos"
        if button.text() != label:
            button.setText(label)
        widget = self.status_view.task_progress
        widget.update_from_plan(plan)
        if plan:
            widget.pause_button.setEnabled(plan.status == TaskStatus.RUNNING and not plan.pause_requested)
            widget.resume_button.setEnabled(plan.status == TaskStatus.PAUSED and plan.pause_requested)

    def _emergency_stop(self):
        self._next_turn.stop()
        self._cancel_followup()
        self._typed_turn = None
        self._restart_voice_after_interrupt = False
        self._followup_blocked = True
        self.orchestrator.emergency_stop()
        self._sync_conversation()
        if self.floating_avatar is not None:
            self.floating_avatar.bubble.hide()
        self._refresh_progress()
        self.status_view.confirmation_card.hide()
        self.status_view.response_display.setPlainText("Parada de emergência acionada.")

    def _build_ui(self) -> None:
        central = _NoirBackdropWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top header Noir Sanctuary: pandinha + command bar Ctrl+K + navegação em pílulas + fechar (×)
        header_frame = _TopHeaderFrame(self)
        header_frame.setObjectName("TopHeaderFrame")
        header_layout = QVBoxLayout(header_frame)
        header_layout.setContentsMargins(14, 11, 14, 9)
        header_layout.setSpacing(9)

        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(10)

        brand_icon = QLabel()
        brand_icon.setObjectName("BrandIconLabel")
        brand_icon.setPixmap(create_panda_icon(38).pixmap(38, 38))
        brand_icon.setFixedSize(38, 38)
        brand_row.addWidget(brand_icon)

        brand_box = QVBoxLayout()
        brand_box.setContentsMargins(0, 0, 0, 0)
        brand_box.setSpacing(0)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(5)
        brand_title = QLabel("Panda")
        brand_title.setObjectName("BrandTitle")
        title_row.addWidget(brand_title)
        bamboo_label = QLabel()
        bamboo_label.setObjectName("BrandIconLabel")
        bamboo_label.setPixmap(create_bamboo_accent_pixmap(14))
        bamboo_label.setFixedSize(14, 14)
        title_row.addWidget(bamboo_label)
        title_row.addStretch(1)
        brand_box.addLayout(title_row)
        brand_sub = QLabel("Assistente Desktop pt-BR")
        brand_sub.setObjectName("BrandSubtitle")
        brand_box.addWidget(brand_sub)
        brand_row.addLayout(brand_box)
        top_row.addLayout(brand_row)

        top_row.addStretch(1)

        cmd_shell = QFrame()
        cmd_shell.setObjectName("CommandBarShell")
        cmd_shell.setMinimumWidth(280)
        cmd_shell.setMaximumWidth(460)
        cmd_shell.setFixedHeight(36)
        cmd_shell_layout = QHBoxLayout(cmd_shell)
        cmd_shell_layout.setContentsMargins(12, 0, 8, 0)
        cmd_shell_layout.setSpacing(6)

        cmd_icon = QLabel()
        cmd_icon.setPixmap(create_lucide_icon("search", "#70f4b1", 15).pixmap(15, 15))
        cmd_icon.setFixedSize(16, 16)
        cmd_icon.setStyleSheet("background: transparent;")
        cmd_shell_layout.addWidget(cmd_icon)

        self.command_bar = QLineEdit()
        self.command_bar.setObjectName("GlobalCommandBar")
        self.command_bar.setPlaceholderText("Pesquisar aba ou executar comando...")
        self.command_bar.setClearButtonEnabled(True)
        self.command_bar.returnPressed.connect(self._on_command_bar_submit)
        cmd_shell_layout.addWidget(self.command_bar, 1)

        cmd_hint = QLabel("Ctrl+K")
        cmd_hint.setObjectName("ShortcutHint")
        cmd_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cmd_hint.setFixedHeight(20)
        cmd_hint.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        cmd_shell_layout.addWidget(cmd_hint, 0, Qt.AlignmentFlag.AlignVCenter)

        top_row.addWidget(cmd_shell, 2)

        top_row.addStretch(1)

        self.close_window_button = QPushButton()
        self.close_window_button.setObjectName("WindowCloseButton")
        self.close_window_button.setIcon(create_lucide_icon("close", "#b7c4bf", 15))
        self.close_window_button.setToolTip("Fechar")
        self.close_window_button.setFixedSize(32, 32)
        self.close_window_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_window_button.setStyleSheet(
            "QPushButton#WindowCloseButton { background: rgba(255, 255, 255, 0.05); "
            "border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 10px; padding: 0px; }"
            "QPushButton#WindowCloseButton:hover { background: rgba(248, 113, 113, 0.24); "
            "border-color: rgba(248, 113, 113, 0.55); }"
            "QPushButton#WindowCloseButton:pressed { background: rgba(248, 113, 113, 0.36); }"
        )
        self.close_window_button.clicked.connect(self.close)
        top_row.addWidget(self.close_window_button, 0, Qt.AlignmentFlag.AlignVCenter)

        header_layout.addLayout(top_row)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("TopPillNav")
        self.nav_list.setFlow(QListView.Flow.LeftToRight)
        self.nav_list.setWrapping(False)
        self.nav_list.setIconSize(QSize(15, 15))
        self.nav_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_list.setFixedHeight(36)
        self._nav_labels = [
            "Status",
            "Aplicativos",
            "Sites",
            "Rotinas",
            "Conhecimento",
            "Histórico",
            "Voz e IA",
            "Preferências",
        ]
        self._nav_icon_names = [
            "status",
            "apps",
            "sites",
            "routines",
            "knowledge",
            "history",
            "voice",
            "preferences",
        ]
        for icon_name, label in zip(self._nav_icon_names, self._nav_labels):
            item = QListWidgetItem(create_lucide_icon(icon_name, "#9aa8a3", 15), label)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.nav_list.addItem(item)
        header_layout.addWidget(self.nav_list)

        self._command_bar_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._command_bar_shortcut.activated.connect(self.command_bar.setFocus)

        root.addWidget(header_frame)

        # Área principal (8 telas)
        self.stack = QStackedWidget()
        self.stack.setObjectName("MainContentArea")
        self.status_view = StatusView()
        self.apps_view = AppsView(self.orchestrator.apps_repo)
        self.sites_view = SitesView(self.orchestrator.sites_repo)
        self.routines_view = RoutinesView(
            self.orchestrator.routines_repo,
            self.orchestrator.registry,
        )
        self.knowledge_view = KnowledgeView(
            self.orchestrator.settings_repo,
            MemoriesRepo(self.orchestrator.db),
            self.orchestrator,
        )
        self.history_view = HistoryView(self.orchestrator.history_repo, lazy_load=True)
        self.voice_ai_settings_view = VoiceAISettingsView(
            self.orchestrator.settings_repo,
            self.orchestrator,
        )
        self.preferences_view = PreferencesView(
            self.orchestrator.settings_repo,
            self.orchestrator,
        )

        self.views: list[QWidget] = [
            self.status_view,
            self.apps_view,
            self.sites_view,
            self.routines_view,
            self.knowledge_view,
            self.history_view,
            self.voice_ai_settings_view,
            self.preferences_view,
        ]
        for view in self.views:
            self.stack.addWidget(view)

        root.addWidget(self.stack, 1)

        self.nav_list.setCurrentRow(0)
        self._refresh_nav_icons(0)

    def _connect_signals(self) -> None:
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)

        # StatusView -> PipelineWorker
        self.status_view.voice_requested.connect(self.trigger_voice_command)
        self.status_view.conversation_button.clicked.connect(self.toggle_conversation)
        self.status_view.interrupt_button.clicked.connect(self._interrupt_speech)
        self.status_view.text_submitted.connect(self.submit_text_command)
        self.status_view.confirmation_responded.connect(self.submit_confirmation)
        self.status_view.clarification_replied.connect(self.submit_clarification)
        self.status_view.silent_mode_toggled.connect(self._on_silent_toggled_from_ui)
        self.status_view.wake_word_toggled.connect(self.set_wake_word_enabled)

        # PipelineWorker -> StatusView & HistoryView
        self.worker.state_changed.connect(self.status_view.set_state)
        self.worker.state_changed.connect(self._writing_state)
        self.worker.state_changed.connect(self._update_vision_shortcut)
        self.worker.state_changed.connect(self._allow_manual_turn)
        self.worker.busy_changed.connect(self.status_view.set_busy)
        self.worker.busy_changed.connect(self._sync_conversation)
        self.worker.result_ready.connect(self._on_pipeline_result)
        self.worker.writing_preview.connect(self._preview_writing)
        self.worker.error_occurred.connect(self._on_worker_error)

        # WakeWordListener
        self.wake_listener.wake_word_detected.connect(self.trigger_voice_command)
        self.wake_listener.command_detected.connect(self._submit_wake_command)
        self.wake_listener.error_occurred.connect(self._on_wake_word_error)

        # VoiceAISettingsView -> GlobalHotkeyManager & FloatingAvatar
        self.voice_ai_settings_view.hotkey_changed.connect(self._on_hotkey_changed)
        self.voice_ai_settings_view.mute_hotkey_changed.connect(self._on_mute_hotkey_changed)
        self.voice_ai_settings_view.settings_saved.connect(self._sync_avatar_from_config)
        self.voice_ai_settings_view.settings_saved.connect(self._sync_wake_word_from_config)

        # GlobalHotkeyManager
        if self.hotkey_manager is not None:
            self.hotkey_manager.hotkey_triggered.connect(self.handle_hotkey_pressed)
            self.hotkey_manager.registration_failed.connect(self._on_hotkey_failed)
            self.hotkey_manager.registration_succeeded.connect(self._on_hotkey_succeeded)

        if self.mute_hotkey_manager is not None:
            self.mute_hotkey_manager.hotkey_triggered.connect(self.toggle_wake_word)

        # PandaTrayIcon
        if self.tray_icon is not None:
            self.tray_icon.open_requested.connect(self.restore_and_focus)
            self.tray_icon.listen_requested.connect(self.trigger_voice_command)
            self.tray_icon.wake_word_toggled.connect(self.set_wake_word_enabled)
            self.tray_icon.avatar_toggle_requested.connect(self.toggle_floating_avatar)
            self.tray_icon.silent_toggled.connect(self.status_view.set_silent_mode)
            self.tray_icon.quit_requested.connect(self.request_quit)

        # FloatingAvatarWidget
        if self.floating_avatar is not None:
            self.floating_avatar.set_audio_source(self.orchestrator)
            self.floating_avatar.listen_requested.connect(self.handle_avatar_click)
            self.floating_avatar.conversation_requested.connect(self.toggle_conversation)
            self.floating_avatar.interrupt_requested.connect(self._interrupt_speech)
            self.floating_avatar.bubble.writing_cancelled.connect(self._interrupt_speech)
            self.floating_avatar.wake_word_toggled.connect(self.set_wake_word_enabled)
            self.floating_avatar.open_panel_requested.connect(self.restore_and_focus)
            self.floating_avatar.silent_toggled.connect(self.status_view.set_silent_mode)
            self.floating_avatar.confirmation_responded.connect(self.submit_confirmation)
            self.floating_avatar.quit_requested.connect(self.request_quit)
            self.worker.state_changed.connect(self.floating_avatar.set_state)

    def _sync_initial_state(self) -> None:
        self.status_view.set_state(self.orchestrator.state)
        self.status_view.set_silent_mode(self.orchestrator.silent_mode)
        self._sync_avatar_from_config()
        self._sync_conversation()
        self._sync_wake_word_from_config()
        if self.hotkey_manager is not None:
            self.status_view.set_hotkey_status(
                self.orchestrator.config.global_hotkey,
                self.hotkey_manager.is_registered,
                self.hotkey_manager.last_error,
            )

    @Slot(int)
    def _on_command_bar_submit(self) -> None:
        query = self.command_bar.text().strip()
        if not query:
            return
        self.command_bar.clear()
        low = query.casefold()
        for idx, label in enumerate(self._nav_labels):
            if label.casefold().startswith(low) or low in label.casefold():
                self.nav_list.setCurrentRow(idx)
                return
        self.nav_list.setCurrentRow(0)
        self._refresh_nav_icons(0)
        self.status_view.transcript_label.setText(query)
        self.submit_text_command(query)

    def _refresh_nav_icons(self, active_index: int) -> None:
        if not hasattr(self, "_nav_icon_names"):
            return
        for idx, icon_name in enumerate(self._nav_icon_names):
            item = self.nav_list.item(idx)
            if item is not None:
                color = "#70f4b1" if idx == active_index else "#9aa8a3"
                item.setIcon(create_lucide_icon(icon_name, color, 15))

    def _on_nav_changed(self, index: int) -> None:
        self._refresh_nav_icons(index)
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            current = self.stack.widget(index)
            if current is self.history_view:
                self.history_view.refresh_if_dirty()
            elif current is self.apps_view:
                self.apps_view.refresh()
            elif current is self.sites_view:
                self.sites_view.refresh()
            elif current is self.knowledge_view:
                self.knowledge_view.refresh()
            elif current is self.routines_view:
                self.routines_view.refresh_actions_catalog()
                self.routines_view.refresh()

    def _emit_show_text_window(self, title: str, content: str) -> None:
        self._show_text_window_sig.emit(str(title), str(content))

    @Slot(str, str)
    def _open_text_display_dialog(self, title: str, content: str) -> None:
        dlg = TextDisplayDialog(title, content, self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._text_dialogs.append(dlg)
        dlg.destroyed.connect(lambda *_a, d=dlg: self._text_dialogs.remove(d) if d in self._text_dialogs else None)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _request_user_input_blocking(self, prompt: str, mode: str = "text") -> str | None:
        if self._is_shut_down:
            return None
        done = threading.Event()
        holder: dict[str, str | None] = {"value": None}
        if threading.current_thread() is threading.main_thread():
            self._open_quick_input_dialog(prompt, mode, holder, done)
            return holder["value"]
        self._request_user_input_sig.emit(str(prompt), str(mode), holder, done)
        done.wait()
        return holder["value"]

    @Slot(str, str, object, object)
    def _open_quick_input_dialog(self, prompt: str, mode: str, holder: dict, done: threading.Event) -> None:
        try:
            safe_mode = mode if mode in {"text", "folder", "file"} else "text"
            dlg = QuickInputDialog(prompt, mode=safe_mode, parent=self)  # type: ignore[arg-type]
            dlg.exec()
            holder["value"] = dlg.result_text()
        finally:
            done.set()

    @Slot()
    def _interrupt_speech(self) -> None:
        if self._writing:
            self._writing_stopped = True
            self.orchestrator.cancel_writing()
            self.status_view.interrupt_button.setEnabled(False)
            self.status_view.response_display.setPlainText("Cancelando escrita…")
            if self.floating_avatar is not None:
                self.floating_avatar.bubble.hide()
            return
        self.orchestrator.interrupt_speech()

    @Slot(str)
    def _preview_writing(self, text: str) -> None:
        if self._is_shut_down or self._writing_stopped:
            return
        first = not self._writing
        self._writing = True
        view = self.status_view
        view.confirmation_card.hide()
        view.interrupt_button.setText("Interromper escrita")
        view.interrupt_button.setEnabled(True)
        preview = text or "Preparando o texto…"
        view.response_display.setPlainText(preview)
        scroll = view.response_display.verticalScrollBar()
        scroll.setValue(scroll.maximum())
        if self.floating_avatar is not None:
            self.floating_avatar.preview_writing(preview, first)

    @Slot(str)
    def _writing_state(self, state: str) -> None:
        if self._writing:
            if state in (AssistantState.INTERPRETING.value, AssistantState.RESEARCH.value):
                self.status_view.interrupt_button.setEnabled(not self._writing_stopped)
            else:
                self._finish_writing_preview()

    def _finish_writing_preview(self) -> None:
        if self._writing:
            self._writing = self._writing_stopped = False
            self.status_view.interrupt_button.setText("Interromper fala")
            self.status_view.interrupt_button.setEnabled(False)
            if self.floating_avatar is not None:
                self.floating_avatar.bubble.hide()

    @Slot()
    def toggle_conversation(self) -> None:
        if self._is_shut_down:
            return
        if self.orchestrator.conversation_active:
            self._next_turn.stop()
            self._typed_turn = None
            self.orchestrator.stop_conversation()
        elif not self.worker.is_busy():
            self._followup_request = None
            self.wake_listener.set_paused(True)
            self.orchestrator.start_conversation()
        self._sync_conversation()

    @Slot()
    def _sync_conversation(self) -> None:
        # Re-read the worker lock because queued busy signals can arrive late.
        self._next_turn.stop()
        if self._is_shut_down:
            return
        active = self.orchestrator.conversation_active
        busy = self.worker.is_busy()
        if not busy:
            self._followup_capture = None
            if self.floating_avatar is not None:
                self.floating_avatar.stop_countdown()
        self.wake_listener.set_paused(
            active or busy or self._followup_request is not None or self._followup_capture is not None
        )
        view = self.status_view
        if self._was_conversing and not active:
            view.confirmation_card.hide()
            view.clarification_card.hide()
            if self.orchestrator.config.conversation_temporary:
                view.transcript_label.clear()
                view.response_display.clear()
                view.actions_label.clear()
            if self.floating_avatar is not None:
                self.floating_avatar.bubble.hide()
        self._was_conversing = active
        view.conversation_button.setText("Encerrar conversa" if active else "Iniciar conversa")
        view.conversation_button.setEnabled(active or not busy)
        view.listen_button.setEnabled(not busy and not active)
        self.voice_ai_settings_view.save_button.setEnabled(not active and not busy)
        privacy = "sem histórico" if self.orchestrator.config.conversation_temporary else "com histórico"
        view.conversation_label.setText(f"Conversa ativa · {privacy}" if active else "Ctrl+Shift+C")
        if self.orchestrator.dictating:
            kind = "Ditado inteligente" if self.orchestrator.smart_dictating else "Ditado literal"
            view.conversation_label.setText(kind + " · sem histórico")
            view.conversation_button.setText("Parar ditado")
        if self.floating_avatar is not None:
            self.floating_avatar.set_conversation_active(active)
        if not busy and self._restart_voice_after_interrupt:
            self._restart_voice_after_interrupt = False
            self.trigger_voice_command()
            return
        if not busy and self._typed_turn is not None:
            submit, args = self._typed_turn
            self._typed_turn = None
            submit(*args)
            return
        if not busy and (active or self._followup_request is not None):
            # Give the speaker output and wake-word stream time to drain.
            self._next_turn.start(350 if active else 300)

    @Slot(str)
    def _allow_manual_turn(self, state: str) -> None:
        if (self.orchestrator.conversation_active or self._followup_capture is not None) and self.worker.is_busy():
            listening = (
                state in (AssistantState.LISTENING.value, AssistantState.AWAITING_FOLLOWUP.value)
                and self._typed_turn is None
            )
            view = self.status_view
            for widget in (view.vision_button, view.send_button, view.command_input, view.confirm_button,
                           view.cancel_confirm_button, view.clarification_send_button):
                widget.setEnabled(listening)

    @Slot()
    def _listen_next_turn(self) -> None:
        if self._is_shut_down or self.worker.is_busy():
            return
        if not self.orchestrator.conversation_active:
            request, self._followup_request = self._followup_request, None
            if request is None:
                return
            if request.confirmation_token:
                if request.confirmation_token.startswith("task:"):
                    active_task = self.orchestrator.task_runner.active_task
                    if (
                        active_task is None
                        or active_task.status != TaskStatus.PAUSED
                        or f"task:{active_task.confirmation_id}" != request.confirmation_token
                    ):
                        self._sync_conversation()
                        return
                else:
                    pending = self.orchestrator.confirmation_gate.get_active()
                    if pending is None or pending.token != request.confirmation_token:
                        self._sync_conversation()
                        return
            if request.expects_reply and not request.retry_listening:
                self._question_count += 1
                self._followup_capture = QuestionCapture()
                duration_s = float(self.orchestrator.config.followup_question_timeout_s)
            elif request.status in {"awaiting_confirmation", "awaiting_clarification"}:
                self._followup_capture = PromptFollowupCapture()
                duration_s = float(self.orchestrator.config.followup_question_timeout_s)
            elif self.orchestrator.config.followup_enabled:
                self._followup_capture = FollowupCapture()
                duration_s = float(self.orchestrator.config.followup_timeout_s)
            else:
                self._followup_capture = threading.Event()
                duration_s = 0.0
            self.wake_listener.set_paused(True)
            if self.floating_avatar is not None and duration_s > 0:
                self.floating_avatar.start_countdown(duration_s)
            self.worker.submit_voice(speak=not self.orchestrator.silent_mode,
                                     followup=self._followup_capture)
            return
        if self.orchestrator.expire_conversation():
            self._sync_conversation()
            self.status_view.conversation_label.setText("Encerrada por inatividade")
            return
        self.worker.submit_voice(speak=not self.orchestrator.silent_mode, conversation=True)

    @Slot(str)
    def _submit_wake_command(self, text: str) -> None:
        if (not self._is_shut_down and not self.orchestrator.conversation_active
                and self._followup_request is None and not self.worker.is_busy()):
            self._followup_blocked = False
            self.orchestrator.notify_listening()
            self.worker.submit_text(text, source="voice", speak=not self.orchestrator.silent_mode)

    def _cancel_followup(self) -> None:
        if self._followup_request is not None:
            self._followup_request = None
            self._next_turn.stop()
            self.wake_listener.set_paused(self.worker.is_busy() or self.orchestrator.conversation_active)
        if self._followup_capture is not None:
            self._followup_capture.set()
        if self.floating_avatar is not None:
            self.floating_avatar.stop_countdown()

    @Slot()
    def handle_hotkey_pressed(self) -> None:
        """Comportamento contextual do atalho global (Ctrl+Alt+Space)."""
        if self._is_shut_down or self.orchestrator.conversation_active:
            return
        state = self.orchestrator.state
        cfg = self.orchestrator.config
        in_followup = (
            state == AssistantState.AWAITING_FOLLOWUP
            or self._followup_request is not None
            or self._followup_capture is not None
        )
        if in_followup:
            if not cfg.interrupt_by_hotkey:
                return
            was_busy = self.worker.is_busy()
            self._cancel_followup()
            if was_busy:
                self._restart_voice_after_interrupt = True
            else:
                self.trigger_voice_command()
            return
        if self.worker.is_busy():
            if not cfg.interrupt_by_hotkey:
                return
            self._restart_voice_after_interrupt = True
            self._interrupt_speech()
            if state == AssistantState.LISTENING:
                self.orchestrator.interrupt_listening()
            return
        self.trigger_voice_command()

    @Slot()
    def handle_avatar_click(self) -> None:
        """Comportamento contextual do clique no avatar flutuante."""
        if self._is_shut_down or self.orchestrator.conversation_active:
            return
        state = self.orchestrator.state
        cfg = self.orchestrator.config
        in_followup = (
            state == AssistantState.AWAITING_FOLLOWUP
            or self._followup_request is not None
            or self._followup_capture is not None
        )
        if in_followup:
            self._cancel_followup()
            if self.floating_avatar is not None:
                self.floating_avatar.set_state(AssistantState.IDLE)
            self.status_view.set_state(AssistantState.IDLE)
            return
        if self.worker.is_busy():
            if not cfg.interrupt_by_avatar:
                return
            self._restart_voice_after_interrupt = True
            self._interrupt_speech()
            return
        self.trigger_voice_command()

    def _manual_reply(self) -> bool:
        self._cancel_followup()
        return self.worker.is_busy() and (
            self._followup_capture is not None or self.orchestrator.interrupt_listening()
        )

    @Slot()
    def trigger_voice_command(self) -> None:
        if self._is_shut_down or self.orchestrator.conversation_active or self.worker.is_busy():
            return
        self._cancel_followup()
        self._followup_blocked = False
        self.nav_list.setCurrentRow(0)
        self._refresh_nav_icons(0)
        self.wake_listener.set_paused(True)
        self.worker.submit_voice(speak=not self.orchestrator.silent_mode)

    @Slot(str)
    def submit_text_command(self, text: str) -> None:
        if self._manual_reply():
            self._typed_turn = (self.submit_text_command, (text,))
            self._allow_manual_turn("waiting")
            return
        if self.worker.is_busy():
            return
        from panda.core.ui_workflow import COMMAND, button_request
        import re
        cmd = re.sub(r"^(?:(?:ei|ok)\s+)?panda[,\s]+", "", text.strip(), flags=re.I)
        plan = self.orchestrator.task_runner.active_task
        if plan and self.orchestrator.confirmation_gate.is_affirmative_ptbr(text):
            self._restore_task_target(plan)
        elif not plan and (button_request(cmd) or COMMAND.match(cmd) or re.match(
                r"(?:iniciar?|começar?|gravar?) (?:a )?demonstra[cç][aã]o |"
                r"(?:executar?|execute|rodar?) (?:o )?procedimento ", cmd, re.I)):
            if not self._choose_task_target():
                return
        self.worker.submit_text(text, source="text", speak=not self.orchestrator.silent_mode)

    def _choose_task_target(self):
        from PySide6.QtWidgets import QInputDialog
        from panda.services.window_manager import Win32WindowManager
        manager = Win32WindowManager()
        windows = manager.list_windows()
        if not windows:
            self.status_view.response_display.setPlainText("Nenhuma janela de destino disponível.")
            return False
        labels = [f"{i+1}. {w.process_name} — {w.title}" for i, w in enumerate(windows)]
        generation = self.orchestrator._generation
        label, ok = QInputDialog.getItem(self, "Automação", "Escolha a janela de destino", labels, 0, False)
        if not ok or generation != self.orchestrator._generation:
            return False
        window = windows[labels.index(label)]
        if manager.get_window_pid(window.hwnd) != window.pid or not manager.focus_window(window.hwnd):
            self.status_view.response_display.setPlainText("Não consegui focar a janela selecionada.")
            return False
        self.orchestrator.ui_workflow.selected_window = (window.hwnd, window.pid, window.process_name)
        return True

    def _restore_task_target(self, plan):
        identity = plan.shared_data.get("identity")
        if identity and plan.shared_data.get("ui_workflow"):
            from panda.services.window_manager import Win32WindowManager
            manager = Win32WindowManager()
            if manager.get_window_pid(identity[0]) == identity[1]:
                manager.focus_window(identity[0])

    @Slot(str, bool)
    def submit_confirmation(self, token: str, approved: bool) -> None:
        if self._manual_reply():
            self._typed_turn = (self.submit_confirmation, (token, approved))
            self._allow_manual_turn("waiting")
            return
        plan = self.orchestrator.task_runner.active_task
        if approved and plan and token == f"task:{plan.confirmation_id}":
            self._restore_task_target(plan)
        self.worker.submit_confirm(token, approved, speak=not self.orchestrator.silent_mode)

    @Slot(str)
    def submit_clarification(self, reply: str) -> None:
        self.submit_text_command(reply)

    @Slot(bool)
    def _on_silent_toggled_from_ui(self, enabled: bool) -> None:
        self.orchestrator.set_silent_mode(enabled)
        if self.tray_icon is not None:
            self.tray_icon.sync_silent_state(enabled)
        if self.floating_avatar is not None:
            self.floating_avatar.set_silent_mode(enabled)

    @Slot()
    def _sync_avatar_from_config(self) -> None:
        if self.floating_avatar is None:
            return
        cfg = self.orchestrator.config
        self.floating_avatar.set_bubbles_enabled(cfg.speech_bubbles_enabled)
        self.floating_avatar.set_silent_mode(self.orchestrator.silent_mode)
        self.floating_avatar.set_countdown_enabled(cfg.followup_countdown_ring)
        if cfg.floating_avatar_enabled:
            self.floating_avatar.show()
        else:
            self.floating_avatar.hide_with_bubble()

    @Slot()
    def _sync_wake_word_from_config(self) -> None:
        cfg = self.orchestrator.config
        self.wake_listener.update_settings(
            wake_words=cfg.wake_words,
            whisper_model=cfg.wake_word_whisper_model,
            device=cfg.whisper_device,
            compute_type=cfg.whisper_compute_type,
            language=cfg.whisper_language,
            input_device=cfg.audio_input_device,
            sample_rate=cfg.audio_sample_rate,
        )
        self._apply_wake_word_ui_and_listener(bool(cfg.wake_word_enabled))

    def _apply_wake_word_ui_and_listener(self, enabled: bool) -> None:
        self.status_view.set_wake_word_enabled(enabled)
        if self.tray_icon is not None:
            self.tray_icon.sync_wake_word_state(enabled)
        if self.floating_avatar is not None:
            self.floating_avatar.set_wake_word_enabled(enabled)
        self.wake_listener.set_enabled(enabled)
        if enabled and not self.wake_listener.isRunning():
            self.wake_listener.start()

    @Slot(bool)
    def set_wake_word_enabled(self, enabled: bool) -> None:
        if not enabled:
            self.orchestrator.clear_research()
            self._followup_blocked = True
            self._cancel_followup()
        if not enabled and self.orchestrator.conversation_active:
            self.toggle_conversation()
        self.orchestrator.settings_repo.set("wake_word_enabled", bool(enabled))
        self.orchestrator.reload_settings()
        self._apply_wake_word_ui_and_listener(bool(enabled))
        self.voice_ai_settings_view.load_from_config()
        msg = (
            "Escuta contínua ativada (diga 'Panda')."
            if enabled
            else "Escuta contínua pausada (mutada)."
        )
        if self.floating_avatar is not None and self.floating_avatar.isVisible():
            self.floating_avatar.show_bubble(msg, title="Panda", timeout_ms=3500)

    @Slot()
    def toggle_wake_word(self) -> None:
        if self.orchestrator.conversation_active:
            self.set_wake_word_enabled(False)
            return
        self.set_wake_word_enabled(not self.wake_listener.is_enabled())

    @Slot(str)
    def _on_wake_word_error(self, message: str) -> None:
        self._apply_wake_word_ui_and_listener(False)
        self.status_view.show_error(message)
        if self.floating_avatar is not None and self.floating_avatar.isVisible():
            self.floating_avatar.show_bubble(message, title="Panda — Aviso", timeout_ms=5000)

    @Slot(str)
    def _on_mute_hotkey_changed(self, hotkey_str: str) -> None:
        if self.mute_hotkey_manager is not None:
            self.mute_hotkey_manager.re_register(hotkey_str)

    @Slot()
    def toggle_floating_avatar(self) -> None:
        if self.floating_avatar is None:
            return
        if self.floating_avatar.isVisible():
            self.floating_avatar.hide_with_bubble()
        else:
            self.floating_avatar.show()
            self.floating_avatar.raise_()

    @Slot(object)
    def _on_pipeline_result(self, result: PipelineResult) -> None:
        self._finish_writing_preview()
        waiting = result.status in {"awaiting_confirmation", "awaiting_clarification"}
        retry = result.retry_listening and self._followup_capture is None
        if self._followup_capture is None:
            self._question_count = 0
        config = self.orchestrator.config
        question = (result.expects_reply and not result.retry_listening and config.followup_enabled
                    and self._question_count < config.followup_limit)
        normal_followup = (
            config.followup_enabled
            and not result.end_session
            and not result.retry_listening
            and result.status in {"executed", "reply", "ok", "success"}
        )
        if result.end_session:
            self._followup_request = None
            self._next_turn.stop()
            if self.orchestrator.conversation_active:
                self.toggle_conversation()
        elif (
            (waiting or retry or question or normal_followup)
            and not self.orchestrator.conversation_active
            and result.transcript is not None
            and not self._followup_blocked
            and self._typed_turn is None
            and not self._is_shut_down
        ):
            self._followup_request = result
        if (result.status == "execution_error" and result.transcript is None
                and self.orchestrator.conversation_active):
            self.toggle_conversation()
        if result.status == "silence":
            self._followup_request = None
            self._next_turn.stop()
            return
        self.status_view.apply_result(result)
        self.history_view.refresh()
        self._refresh_countdown_badge()
        if self.floating_avatar is not None:
            self.floating_avatar.apply_result(result)

    @Slot(str)
    def _on_worker_error(self, message: str) -> None:
        self.orchestrator.clear_research()
        self._finish_writing_preview()
        if self.orchestrator.conversation_active:
            self.toggle_conversation()
        self.status_view.show_error(message)
        if self.floating_avatar is not None:
            self.floating_avatar.show_bubble(message, title="Panda — Erro")

    @Slot(str)
    def _on_hotkey_changed(self, hotkey_str: str) -> None:
        if self.hotkey_manager is None:
            self.status_view.set_hotkey_status(hotkey_str, False, None)
            return
        ok, err = self.hotkey_manager.re_register(hotkey_str)
        self.status_view.set_hotkey_status(hotkey_str, ok, err)

    @Slot(str)
    def _on_hotkey_failed(self, error_msg: str) -> None:
        self.status_view.set_hotkey_status(
            self.orchestrator.config.global_hotkey,
            False,
            error_msg,
        )
        if self.tray_icon is not None:
            self.tray_icon.notify("Atalho Global do Panda", error_msg)

    @Slot(str)
    def _on_hotkey_succeeded(self, hotkey_str: str) -> None:
        self.status_view.set_hotkey_status(hotkey_str, True, None)

    @Slot()
    def restore_and_focus(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    @Slot()
    def request_quit(self) -> None:
        self.force_quit = True
        self.shutdown()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _update_vision_shortcut(self, state):
        self.cancel_vision_shortcut.setEnabled(state == AssistantState.VISION)

    def _cancel_vision(self):
        if self.vision.dialog is not None:
            self.vision.dialog.reject()
        self.orchestrator.cancel_vision()

    def shutdown(self) -> None:
        if self._is_shut_down:
            return
        self._is_shut_down = True
        self.progress_timer.stop()
        self.emergency_key.unregister()
        self.emergency_key.remove_filter()
        self.orchestrator.emergency_stop()
        self.orchestrator.on_show_text_window = None
        self.orchestrator.on_request_user_input = None
        self.orchestrator.on_move_avatar = None
        self.orchestrator.on_pause_avatar_motion = None
        self.orchestrator.on_resume_avatar_motion = None
        tts_eng = getattr(self.orchestrator, "tts_engine", None)
        if tts_eng is not None and callable(getattr(tts_eng, "close", None)):
            try:
                tts_eng.close()
            except Exception:
                pass
        free_fn = getattr(self.orchestrator, "free_vram", None)
        if callable(free_fn):
            try:
                free_fn()
            except Exception:
                pass
        for dlg in list(self._text_dialogs):
            try:
                dlg.close()
            except RuntimeError:
                pass
        self._text_dialogs.clear()
        if self._writing:
            self.orchestrator.cancel_writing()
        self._cancel_followup()
        self.vision.shutdown()
        self.orchestrator.cancel_vision()
        self._next_turn.stop()
        if self.orchestrator.conversation_active:
            self.orchestrator.stop_conversation()
        if self.floating_avatar is not None:
            self.floating_avatar.hide_with_bubble()
            self.floating_avatar.close()
        self.wake_listener.shutdown()
        self.apps_view.shutdown()
        self.knowledge_view.shutdown()
        self.worker.shutdown()

    def _edge_at(self, pos) -> Qt.Edge:
        margin = 6
        edges = Qt.Edge(0)
        if pos.x() <= margin:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - margin:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= margin:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - margin:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self.isMaximized():
            edges = self._edge_at(event.position().toPoint())
            if edges != Qt.Edge(0):
                wh = self.windowHandle()
                if wh is not None and wh.startSystemResize(edges):
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self.isMaximized():
            edges = self._edge_at(event.position().toPoint())
            if edges in (
                Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
                Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
            ):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif edges in (
                Qt.Edge.RightEdge | Qt.Edge.TopEdge,
                Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
            ):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.force_quit and self._minimize_to_tray:
            event.ignore()
            self.hide()
            if self.tray_icon is not None and not self._tray_notified:
                self.tray_icon.notify(
                    "Panda",
                    "O Panda continua ativo em segundo plano na bandeja do sistema.",
                )
                self._tray_notified = True
            return

        self.shutdown()
        super().closeEvent(event)


def apply_dark_theme(app: QApplication) -> None:
    """Aplica tema escuro e ícone padrão ao QApplication."""
    app.setStyleSheet(build_app_stylesheet())
    app.setWindowIcon(create_panda_icon())


__all__ = ["MainWindow", "apply_dark_theme"]
