"""Tela 1: Status do Assistente, entrada de voz/texto, confirmação e esclarecimento."""

from __future__ import annotations

import math
from html import escape

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QInputDialog,
    QMenu,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from panda.core.orchestrator import AssistantState, PipelineResult
from panda.gui.task_progress import TaskProgressWidget
from panda.gui.theme import ToggleSwitch, create_bamboo_accent_pixmap

STATE_LABELS_PTBR: dict[str, tuple[str, str]] = {
    AssistantState.IDLE.value: ("Pronto", "#70f4b1"),
    AssistantState.LISTENING.value: ("Ouvindo...", "#70f4b1"),
    AssistantState.TRANSCRIBING.value: ("Transcrevendo...", "#38bdf8"),
    AssistantState.INTERPRETING.value: ("Interpretando...", "#a78bfa"),
    AssistantState.AWAITING_CONFIRMATION.value: ("Aguardando Confirmação", "#fbbf24"),
    AssistantState.AWAITING_FOLLOWUP.value: ("Aguardando complemento...", "#2dd4bf"),
    AssistantState.AWAITING_CLARIFICATION.value: ("Aguardando Esclarecimento", "#7dd3fc"),
    AssistantState.EXECUTING.value: ("Executando...", "#fbbf24"),
    AssistantState.RESPONDING.value: ("Respondendo...", "#34d399"),
    AssistantState.VISION.value: ("Analisando • Esc cancela", "#2dd4bf"),
    AssistantState.RESEARCH.value: ("Pesquisando...", "#70f4b1"),
}


class _WaveformOrbWidget(QWidget):
    """Orb circular em vidro escuro com onda vertical animada em verde menta."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(80, 80)
        self._phase = 0.0
        self._energy = 0.42
        self._accent = QColor("#70f4b1")
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_activity(self, state_key: str, color_hex: str) -> None:
        self._accent = QColor(color_hex) if QColor(color_hex).isValid() else QColor("#70f4b1")
        if state_key in {
            AssistantState.LISTENING.value,
            AssistantState.RESPONDING.value,
            AssistantState.AWAITING_FOLLOWUP.value,
        }:
            self._energy = 1.0
        elif state_key in {
            AssistantState.TRANSCRIBING.value,
            AssistantState.INTERPRETING.value,
            AssistantState.EXECUTING.value,
            AssistantState.RESEARCH.value,
            AssistantState.VISION.value,
        }:
            self._energy = 0.78
        else:
            self._energy = 0.42
        self.update()

    def _tick(self) -> None:
        step = 0.24 if self._energy > 0.6 else 0.09
        self._phase = (self._phase + step) % (math.pi * 2.0)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        cx, cy = w / 2.0, h / 2.0

        # Halo radial forte
        glow = QRadialGradient(QPointF(cx, cy), w * 0.52)
        c_glow = QColor(self._accent)
        c_glow.setAlpha(110 if self._energy > 0.6 else 72)
        glow.setColorAt(0.0, c_glow)
        glow.setColorAt(0.65, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 18))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), glow)

        # Círculo interno escuro + borda menta luminosa
        painter.setBrush(QBrush(QColor(9, 18, 17, 232)))
        border_c = QColor(self._accent)
        border_c.setAlpha(215 if self._energy > 0.6 else 155)
        painter.setPen(QPen(border_c, 1.8))
        r = w * 0.38
        painter.drawEllipse(QRectF(cx - r, cy - r, r * 2.0, r * 2.0))

        # 5 barras verticais animadas
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(self._accent))
        bar_w = 3.6
        gap = 4.5
        total_w = 5 * bar_w + 4 * gap
        start_x = cx - total_w / 2.0
        for i in range(5):
            wave = 0.45 + 0.55 * math.sin(self._phase + i * 0.82)
            base_h = 8.0
            extra_h = (22.0 if i in (1, 2, 3) else 14.0) * self._energy * wave
            bh = base_h + extra_h
            bx = start_x + i * (bar_w + gap)
            by = cy - bh / 2.0
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w / 2.0, bar_w / 2.0)

        painter.end()


class StatusView(QWidget):
    """Visão principal de interação em tempo real com o assistente Panda."""

    voice_requested = Signal()
    text_submitted = Signal(str)
    confirmation_responded = Signal(str, bool)
    clarification_replied = Signal(str)
    silent_mode_toggled = Signal(bool)
    wake_word_toggled = Signal(bool)
    emergency_stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pending_token: str | None = None
        self._busy = False
        self._build_ui()
        self.set_state(AssistantState.IDLE)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        # Cabeçalho Hero Noir Sanctuary com Orb Waveform animada
        hero_card = QFrame()
        hero_card.setObjectName("HeroCard")
        hero_layout = QHBoxLayout(hero_card)
        hero_layout.setContentsMargins(20, 16, 20, 16)
        hero_layout.setSpacing(18)

        self.waveform_orb = _WaveformOrbWidget()
        hero_layout.addWidget(self.waveform_orb)

        hero_text_col = QVBoxLayout()
        hero_text_col.setSpacing(6)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        self.state_badge = QLabel("Pronto")
        self.state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge_row.addWidget(self.state_badge)

        self.focus_badge = QLabel("")
        self.focus_badge.setStyleSheet(
            "background: rgba(112, 244, 177, 0.14); color: #70f4b1; border: 1px solid rgba(112, 244, 177, 0.38); "
            "border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
        )
        self.focus_badge.hide()
        badge_row.addWidget(self.focus_badge)
        badge_row.addStretch(1)
        hero_text_col.addLayout(badge_row)

        title = QLabel("Como posso ajudar agora?")
        title.setObjectName("PageTitle")
        hero_text_col.addWidget(title)

        toggles_row = QHBoxLayout()
        toggles_row.setSpacing(18)
        self.wake_word_checkbox = ToggleSwitch('Escuta contínua ("Panda")')
        self.wake_word_checkbox.toggled.connect(self.wake_word_toggled.emit)
        toggles_row.addWidget(self.wake_word_checkbox)

        self.silent_checkbox = ToggleSwitch("Modo silencioso")
        self.silent_checkbox.toggled.connect(self.silent_mode_toggled.emit)
        toggles_row.addWidget(self.silent_checkbox)
        toggles_row.addStretch(1)
        hero_text_col.addLayout(toggles_row)

        self.hotkey_info_label = QLabel("Atalho global: não registrado")
        self.hotkey_info_label.setObjectName("MutedLabel")
        self.hotkey_info_label.setStyleSheet("font-size: 11px; color: #8fa09a; background: transparent;")
        hero_text_col.addWidget(self.hotkey_info_label)
        hero_layout.addLayout(hero_text_col, 1)

        hero_actions_col = QVBoxLayout()
        hero_actions_col.setSpacing(8)
        self.listen_button = QPushButton("Ouvir agora")
        self.listen_button.setObjectName("PrimaryButton")
        self.listen_button.setMinimumWidth(148)
        self.listen_button.setMinimumHeight(38)
        self.listen_button.clicked.connect(self.voice_requested.emit)
        hero_actions_col.addWidget(self.listen_button)

        self.conversation_button = QPushButton("Iniciar conversa")
        self.conversation_button.setToolTip("Iniciar ou encerrar a conversa (Ctrl+Shift+C)")
        self.conversation_button.setMinimumWidth(148)
        self.conversation_button.setMinimumHeight(34)
        hero_actions_col.addWidget(self.conversation_button)
        hero_layout.addLayout(hero_actions_col)
        root.addWidget(hero_card)

        # Banner de atalho global / avisos
        self.hotkey_banner = QLabel("")
        self.hotkey_banner.setObjectName("FeedbackWarning")
        self.hotkey_banner.setWordWrap(True)
        self.hotkey_banner.hide()
        root.addWidget(self.hotkey_banner)

        # Controles de entrada de texto e ações rápidas
        input_card = QFrame()
        input_card.setObjectName("CardFrame")
        input_layout = QVBoxLayout(input_card)
        input_layout.setContentsMargins(16, 12, 16, 12)
        input_layout.setSpacing(10)

        cmd_row = QHBoxLayout()
        self.command_input = QLineEdit()
        self.command_input.setMinimumHeight(36)
        self.command_input.setPlaceholderText(
            "Digite um comando para a Panda (ex.: 'Que horas são?', 'Abrir Spotify')..."
        )
        self.command_input.returnPressed.connect(self._on_send_clicked)
        cmd_row.addWidget(self.command_input, 1)

        self.send_button = QPushButton("Enviar")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.setMinimumHeight(36)
        self.send_button.clicked.connect(self._on_send_clicked)
        cmd_row.addWidget(self.send_button)
        input_layout.addLayout(cmd_row)

        conversation_row = QHBoxLayout()
        conversation_row.setSpacing(8)
        self.vision_button = QPushButton("Visão")
        self.vision_button.setToolTip("Escolha o que mostrar ao Panda. Esc cancela a seleção.")
        menu = QMenu(self.vision_button)
        for command in (
            "Analise minha tela", "Analise a janela ativa", "Analise uma região",
            "Analise um arquivo de imagem", "Compare duas imagens",
            "Extraia o texto da seleção", "Traduza a seleção", "Copie o texto da seleção",
        ):
            menu.addAction(command).triggered.connect(
                lambda checked=False, text=command: self.text_submitted.emit(text)
            )
        self.vision_button.setMenu(menu)
        conversation_row.addWidget(self.vision_button)

        self.procedures_button = QPushButton("Procedimentos")
        procedures = QMenu(self.procedures_button)
        procedures.addAction("Iniciar demonstração…").triggered.connect(self._new_demo)
        procedures.addAction("Terminar e revisar").triggered.connect(
            lambda: self.text_submitted.emit("terminar demonstração"))
        procedures.addAction("Descartar gravação").triggered.connect(
            lambda: self.text_submitted.emit("cancelar demonstração"))
        procedures.addSeparator()
        procedures.addAction("Listar procedimentos").triggered.connect(
            lambda: self.text_submitted.emit("listar procedimentos"))
        self.procedures_button.setMenu(procedures)
        conversation_row.addWidget(self.procedures_button)

        self.interrupt_button = QPushButton("Interromper fala")
        self.interrupt_button.setEnabled(False)
        conversation_row.addWidget(self.interrupt_button)

        self.conversation_label = QLabel()
        self.conversation_label.setObjectName("MutedLabel")
        conversation_row.addWidget(self.conversation_label, 1)
        input_layout.addLayout(conversation_row)

        root.addWidget(input_card)

        # Painel compacto de progresso de tarefas multi-etapas (oculto quando ocioso)
        self.task_progress = TaskProgressWidget()
        self.task_progress.emergency_stop_requested.connect(self.emergency_stop_requested.emit)
        root.addWidget(self.task_progress)

        # Cartão de Confirmação
        self.confirmation_card = QFrame()
        self.confirmation_card.setObjectName("ConfirmationCard")
        conf_layout = QVBoxLayout(self.confirmation_card)
        conf_layout.setContentsMargins(14, 12, 14, 12)
        conf_layout.setSpacing(8)

        conf_title = QLabel("Confirmação Necessária")
        conf_title.setStyleSheet("font-weight: 700; color: #e3b341; background: transparent;")
        conf_layout.addWidget(conf_title)

        self.confirmation_prompt_label = QLabel("")
        self.confirmation_prompt_label.setTextFormat(Qt.PlainText)
        self.confirmation_prompt_label.setWordWrap(True)
        self.confirmation_prompt_label.setStyleSheet("background: transparent;")
        conf_layout.addWidget(self.confirmation_prompt_label)

        conf_btns = QHBoxLayout()
        conf_btns.addStretch(1)
        self.cancel_confirm_button = QPushButton("Cancelar")
        self.cancel_confirm_button.setObjectName("DangerButton")
        self.cancel_confirm_button.clicked.connect(lambda: self._respond_confirmation(False))
        conf_btns.addWidget(self.cancel_confirm_button)

        self.confirm_button = QPushButton("Confirmar")
        self.confirm_button.setObjectName("SuccessButton")
        self.confirm_button.clicked.connect(lambda: self._respond_confirmation(True))
        conf_btns.addWidget(self.confirm_button)
        conf_layout.addLayout(conf_btns)

        self.confirmation_card.hide()
        root.addWidget(self.confirmation_card)

        # Cartão de Esclarecimento
        self.clarification_card = QFrame()
        self.clarification_card.setObjectName("ClarificationCard")
        clar_layout = QVBoxLayout(self.clarification_card)
        clar_layout.setContentsMargins(14, 12, 14, 12)
        clar_layout.setSpacing(8)

        clar_title = QLabel("Esclarecimento Solicitado")
        clar_title.setStyleSheet("font-weight: 700; color: #79c0ff; background: transparent;")
        clar_layout.addWidget(clar_title)

        self.clarification_question_label = QLabel("")
        self.clarification_question_label.setWordWrap(True)
        self.clarification_question_label.setStyleSheet("background: transparent;")
        clar_layout.addWidget(self.clarification_question_label)

        self.clarification_options_layout = QHBoxLayout()
        self.clarification_options_layout.setSpacing(8)
        clar_layout.addLayout(self.clarification_options_layout)

        clar_reply_row = QHBoxLayout()
        self.clarification_input = QLineEdit()
        self.clarification_input.setPlaceholderText("Digite sua resposta de esclarecimento...")
        self.clarification_input.returnPressed.connect(self._on_clarification_send)
        clar_reply_row.addWidget(self.clarification_input, 1)

        self.clarification_send_button = QPushButton("Responder")
        self.clarification_send_button.setObjectName("PrimaryButton")
        self.clarification_send_button.clicked.connect(self._on_clarification_send)
        clar_reply_row.addWidget(self.clarification_send_button)
        clar_layout.addLayout(clar_reply_row)

        self.clarification_card.hide()
        root.addWidget(self.clarification_card)

        # Transcrição & Resposta
        output_card = QFrame()
        output_card.setObjectName("CardFrame")
        output_layout = QVBoxLayout(output_card)
        output_layout.setContentsMargins(14, 14, 14, 14)
        output_layout.setSpacing(10)

        transcript_caption = QLabel("Última Transcrição / Entrada")
        transcript_caption.setObjectName("MutedLabel")
        output_layout.addWidget(transcript_caption)

        self.transcript_label = QLabel("—")
        self.transcript_label.setWordWrap(True)
        self.transcript_label.setStyleSheet("font-size: 14px; font-weight: 500; background: transparent;")
        output_layout.addWidget(self.transcript_label)

        resp_header = QHBoxLayout()
        resp_header.setSpacing(6)
        bamboo_resp = QLabel()
        bamboo_resp.setPixmap(create_bamboo_accent_pixmap(14))
        bamboo_resp.setFixedSize(14, 14)
        resp_header.addWidget(bamboo_resp)
        response_caption = QLabel("RESPOSTA DA PANDA")
        response_caption.setStyleSheet(
            "font-size: 11px; font-weight: 700; letter-spacing: 0.8px; color: #70f4b1; background: transparent;"
        )
        resp_header.addWidget(response_caption)
        resp_header.addStretch(1)
        output_layout.addLayout(resp_header)

        self.response_display = QTextBrowser()
        self.response_display.setOpenExternalLinks(True)
        self.response_display.setReadOnly(True)
        self.response_display.setPlaceholderText("As respostas e execuções do Panda aparecerão aqui.")
        output_layout.addWidget(self.response_display, 1)

        self.actions_label = QLabel("")
        self.actions_label.setObjectName("MutedLabel")
        self.actions_label.setWordWrap(True)
        output_layout.addWidget(self.actions_label)

        root.addWidget(output_card, 1)

    def _new_demo(self):
        name, ok = QInputDialog.getText(self, "Demonstração", "Nome do procedimento")
        if ok and name.strip():
            self.text_submitted.emit("iniciar demonstração " + name.strip()[:120])

    def _on_send_clicked(self) -> None:
        text = self.command_input.text().strip()
        if not text:
            return
        self.transcript_label.setText(text)
        self.command_input.clear()
        self.text_submitted.emit(text)

    def _respond_confirmation(self, approved: bool) -> None:
        if not self._pending_token:
            return
        token = self._pending_token
        self.confirmation_card.hide()
        self._pending_token = None
        self.confirmation_responded.emit(token, approved)

    def _on_clarification_send(self) -> None:
        reply = self.clarification_input.text().strip()
        if not reply:
            return
        self.clarification_input.clear()
        self.clarification_card.hide()
        self.clarification_replied.emit(reply)

    def _clear_clarification_options(self) -> None:
        while self.clarification_options_layout.count():
            item = self.clarification_options_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def set_focus_badge(self, remaining_minutes: int | None) -> None:
        if remaining_minutes is None:
            self.focus_badge.hide()
            return
        self.focus_badge.setText(f"Modo Foco: {remaining_minutes} min")
        self.focus_badge.show()

    def append_system_message(self, message: str) -> None:
        """Exibe avisos do sistema (como lembretes do Modo Foco) na aba Status."""
        text = str(message or "").strip()
        if not text:
            return
        self.response_display.setPlainText(text)

    def set_state(self, state: AssistantState | str) -> None:
        key = state.value if isinstance(state, AssistantState) else str(state)
        self.interrupt_button.setEnabled(key == AssistantState.RESPONDING.value)
        label, color = STATE_LABELS_PTBR.get(key, (key, "#6e7681"))
        self.state_badge.setText(label)
        qc = QColor(color)
        self.state_badge.setStyleSheet(
            f"background-color: rgba({qc.red()}, {qc.green()}, {qc.blue()}, 0.16); "
            f"color: {color}; "
            f"border: 1px solid rgba({qc.red()}, {qc.green()}, {qc.blue()}, 0.45); "
            "border-radius: 11px; padding: 3px 12px; font-size: 11px; font-weight: 700;"
        )
        if hasattr(self, "waveform_orb"):
            self.waveform_orb.set_activity(key, color)

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.listen_button.setEnabled(not busy)
        self.vision_button.setEnabled(not busy)
        self.procedures_button.setEnabled(not busy)
        self.send_button.setEnabled(not busy)
        self.command_input.setEnabled(not busy)
        self.confirm_button.setEnabled(not busy)
        self.cancel_confirm_button.setEnabled(not busy)
        self.clarification_send_button.setEnabled(not busy)

    def set_silent_mode(self, silent: bool) -> None:
        self.silent_checkbox.blockSignals(True)
        self.silent_checkbox.setChecked(bool(silent))
        self.silent_checkbox.blockSignals(False)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        self.wake_word_checkbox.blockSignals(True)
        self.wake_word_checkbox.setChecked(bool(enabled))
        self.wake_word_checkbox.blockSignals(False)

    def set_hotkey_status(self, hotkey_str: str, registered: bool, error_message: str | None = None) -> None:
        if registered:
            self.hotkey_info_label.setText(f"Atalho global ativo: {hotkey_str}")
            self.hotkey_banner.hide()
        else:
            self.hotkey_info_label.setText(f"Atalho global inativo: {hotkey_str}")
            if error_message:
                self.hotkey_banner.setText(error_message)
                self.hotkey_banner.show()

    def apply_result(self, result: PipelineResult) -> None:
        self.set_state(result.state)

        if result.transcript is not None:
            self.transcript_label.setText(result.transcript or "(silêncio)")

        if result.sources:
            links = "<br>".join(
                f'<a href="{escape(url)}">[{i}] {escape(title)}</a>'
                for i, (title, url) in enumerate(result.sources, 1)
                if url.startswith(("https://", "http://"))
            )
            answer = escape(result.message).replace("\n", "<br>")
            self.response_display.setHtml(f"{answer}<p><b>Fontes</b><br>{links}</p>")
        elif result.message:
            self.response_display.clear()
            self.response_display.setPlainText(result.message)

        outcomes = {"verified": "Resultado verificado", "sent": "Executado sem verificação",
                    "waiting": "Aguardando resposta", "failed": "Falha",
                    "inconclusive": "Verificação inconclusiva"}
        if result.outcome or result.actions_executed:
            label = outcomes.get(result.outcome, "Ações executadas")
            detail = ", ".join(result.actions_executed)
            self.actions_label.setText(f"{label} · {detail}" if detail else label)
        elif result.error_message:
            self.actions_label.setText(f"Detalhe: {result.error_message}")
        else:
            self.actions_label.setText("")

        # Atualiza cartões interativos
        if (
            result.state == AssistantState.AWAITING_CONFIRMATION
            and result.confirmation_token
        ):
            self._pending_token = result.confirmation_token
            self.confirm_button.setText(result.confirmation_label)
            self.confirmation_prompt_label.setText(
                result.confirmation_prompt or result.message
            )
            self.confirmation_card.show()
        else:
            self._pending_token = None
            self.confirmation_card.hide()

        if result.state == AssistantState.AWAITING_CLARIFICATION:
            self.clarification_question_label.setText(
                result.clarification_question or result.message
            )
            self._clear_clarification_options()
            for opt in result.clarification_options:
                btn = QPushButton(opt)
                btn.clicked.connect(lambda _checked=False, choice=opt: self._pick_clarification_option(choice))
                self.clarification_options_layout.addWidget(btn)
            if result.clarification_options:
                self.clarification_options_layout.addStretch(1)
            self.clarification_card.show()
        else:
            self._clear_clarification_options()
            self.clarification_card.hide()

    def _pick_clarification_option(self, option: str) -> None:
        self.clarification_card.hide()
        self.clarification_replied.emit(option)

    def show_error(self, message: str) -> None:
        self.response_display.setPlainText(f"Erro: {message}")
        self.actions_label.setText(f"Erro: {message}")


__all__ = ["STATE_LABELS_PTBR", "StatusView"]
