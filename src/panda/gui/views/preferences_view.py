"""Tela 7: Preferências Padrão organizadas em seções com scroll responsivo."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from panda.core.orchestrator import PandaOrchestrator
from panda.gui.theme import ToggleSwitch, create_bamboo_accent_pixmap, create_lucide_icon
from panda.research import DEFAULT_URL, validate_endpoint
from panda.services.spotify_oauth import SpotifyOAuthClient
from panda.storage.repositories import SettingsRepo


class _SpotifyAuthThread(QThread):
    """Thread em segundo plano para autorização OAuth PKCE do Spotify."""

    succeeded = Signal()
    failed = Signal(str)

    def __init__(self, client: SpotifyOAuthClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client

    def run(self) -> None:
        try:
            self._client.authorize_interactive(timeout_s=120.0)
            self.succeeded.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


def _make_section_card(title: str) -> tuple[QFrame, QVBoxLayout]:
    """Cria um card em vidro escuro com folha de bambu e título em caixa alta verde menta."""
    card = QFrame()
    card.setObjectName("CardFrame")
    card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 15, 18, 15)
    layout.setSpacing(10)

    title_row = QHBoxLayout()
    title_row.setSpacing(7)
    bamboo = QLabel()
    bamboo.setPixmap(create_bamboo_accent_pixmap(13))
    bamboo.setFixedSize(13, 13)
    title_row.addWidget(bamboo)
    header = QLabel(title.upper())
    header.setStyleSheet(
        "font-size: 11px; font-weight: 700; letter-spacing: 0.9px; "
        "color: #70f4b1; background: transparent;"
    )
    title_row.addWidget(header)
    title_row.addStretch(1)
    layout.addLayout(title_row)

    body = QVBoxLayout()
    body.setSpacing(9)
    layout.addLayout(body)
    return card, body


def _add_kv_row(parent_layout: QVBoxLayout, label_text: str, control: QWidget) -> QHBoxLayout:
    """Linha limpa: rótulo à esquerda ↔ controle ou switch alinhado à direita."""
    row = QHBoxLayout()
    row.setSpacing(10)
    lbl = QLabel(label_text)
    lbl.setStyleSheet("color: #c7d4d0; background: transparent;")
    row.addWidget(lbl)
    row.addStretch(1)
    row.addWidget(control)
    parent_layout.addLayout(row)
    return row


def _ensure_input_height(widget: QWidget, height: int = 32) -> None:
    widget.setMinimumHeight(height)


class PreferencesView(QWidget):
    emergency_changed = Signal(str)
    """Preferências padrão utilizadas pelo contexto da IA e ações determinísticas."""

    def __init__(
        self,
        settings_repo: SettingsRepo,
        orchestrator: PandaOrchestrator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_repo = settings_repo
        self._orchestrator = orchestrator
        self._loading = False
        self._dirty = False

        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.setInterval(4000)
        self._feedback_timer.timeout.connect(lambda: self.feedback_label.hide())

        self._build_ui()
        self._wire_dirty_tracking()
        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self.save_preferences)
        self.load_preferences()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sem cabeçalho redundante (a pílula "Preferências" já indica a tela ativa)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setObjectName("PrefsScroll")
        self.scroll_area.viewport().setObjectName("PrefsScrollViewport")
        self.scroll_area.setStyleSheet(
            "QScrollArea#PrefsScroll { background: transparent; border: none; }"
            "QWidget#PrefsScrollViewport { background: transparent; }"
        )

        content = QWidget()
        content.setObjectName("PrefsScrollContent")
        content.setStyleSheet("QWidget#PrefsScrollContent { background: transparent; }")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(22, 16, 22, 16)
        content_layout.setSpacing(14)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ── Seção 1: Geral e Pesquisa ───────────────────────────────────────
        general_card, general_body = _make_section_card("Geral e Pesquisa")

        self.browser_combo = QComboBox()
        self.browser_combo.setEditable(True)
        self.browser_combo.setFixedWidth(148)
        self.browser_combo.addItems(["system", "chrome", "msedge", "firefox"])
        _ensure_input_height(self.browser_combo)
        _add_kv_row(general_body, "Navegador", self.browser_combo)

        self.search_engine_combo = QComboBox()
        self.search_engine_combo.setFixedWidth(148)
        self.search_engine_combo.addItems(["google", "duckduckgo", "bing", "youtube"])
        _ensure_input_height(self.search_engine_combo)
        _add_kv_row(general_body, "Buscador", self.search_engine_combo)

        searx_label = QLabel("SearXNG (JSON API)")
        searx_label.setStyleSheet("color: #9aa8a3; font-size: 11px; background: transparent; margin-top: 2px;")
        general_body.addWidget(searx_label)

        self.searxng_url = QLineEdit()
        self.searxng_url.setPlaceholderText(DEFAULT_URL)
        self.searxng_url.setToolTip(
            "URL da instância SearXNG (com API JSON habilitada) para pesquisar sem abrir o navegador."
        )
        _ensure_input_height(self.searxng_url)
        general_body.addWidget(self.searxng_url)
        general_body.addStretch(1)

        general_card.setMinimumHeight(188)
        grid.addWidget(general_card, 0, 0, Qt.AlignmentFlag.AlignTop)

        # ── Seção 2: Escuta e Som ───────────────────────────────────────────
        listen_card, listen_body = _make_section_card("Escuta e Som")

        self.followup_enabled_checkbox = ToggleSwitch("")
        _add_kv_row(listen_body, "Escuta complementar", self.followup_enabled_checkbox)

        self.listen_chime_checkbox = ToggleSwitch("")
        sound_row = _add_kv_row(listen_body, "Som ao abrir microfone", self.listen_chime_checkbox)
        from panda.audio.chime import play_listen_chime
        self.preview_chime = QPushButton()
        self.preview_chime.setIcon(create_lucide_icon("volume", "#70f4b1", 15))
        self.preview_chime.setToolTip("Testar som ao abrir o microfone")
        self.preview_chime.setFixedSize(28, 28)
        self.preview_chime.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_chime.setStyleSheet(
            "QPushButton { background: rgba(112, 244, 177, 0.10); "
            "border: 1px solid rgba(112, 244, 177, 0.28); border-radius: 8px; padding: 0px; }"
            "QPushButton:hover { background: rgba(112, 244, 177, 0.22); }"
        )
        self.preview_chime.clicked.connect(lambda: play_listen_chime())
        sound_row.insertWidget(2, self.preview_chime)

        self.followup_timeout_spin = QDoubleSpinBox()
        self.followup_timeout_spin.setRange(1.0, 30.0)
        self.followup_timeout_spin.setSingleStep(0.5)
        self.followup_timeout_spin.setSuffix(" s")
        self.followup_timeout_spin.setFixedWidth(104)
        _ensure_input_height(self.followup_timeout_spin)
        _add_kv_row(listen_body, "Tempo de espera", self.followup_timeout_spin)

        self.advanced_toggle_button = QPushButton("Opções avançadas ▸")
        self.advanced_toggle_button.setCheckable(True)
        self.advanced_toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.advanced_toggle_button.setStyleSheet(
            "QPushButton { background: transparent; border: none; padding: 4px 0px; "
            "color: #70f4b1; font-weight: 600; text-align: left; }"
            "QPushButton:hover { color: #8ff7c2; }"
        )
        self.advanced_toggle_button.toggled.connect(self._toggle_advanced_continuity)
        adv_btn_row = QHBoxLayout()
        adv_btn_row.addWidget(self.advanced_toggle_button)
        adv_btn_row.addStretch(1)
        listen_body.addLayout(adv_btn_row)

        self.advanced_continuity_panel = QWidget()
        self.advanced_continuity_panel.setObjectName("AdvancedContinuityPanel")
        self.advanced_continuity_panel.setStyleSheet(
            "QWidget#AdvancedContinuityPanel { background: transparent; }"
        )
        adv_body = QVBoxLayout(self.advanced_continuity_panel)
        adv_body.setContentsMargins(0, 4, 0, 2)
        adv_body.setSpacing(8)

        self.followup_question_timeout_spin = QDoubleSpinBox()
        self.followup_question_timeout_spin.setRange(2.0, 60.0)
        self.followup_question_timeout_spin.setSingleStep(1.0)
        self.followup_question_timeout_spin.setSuffix(" s")
        self.followup_question_timeout_spin.setMinimumWidth(104)
        _ensure_input_height(self.followup_question_timeout_spin)
        _add_kv_row(adv_body, "Espera p/ perguntas", self.followup_question_timeout_spin)

        self.farewell_ends_session_checkbox = ToggleSwitch("")
        _add_kv_row(adv_body, "Despedidas encerram chamado", self.farewell_ends_session_checkbox)

        self.followup_countdown_ring_checkbox = ToggleSwitch("")
        _add_kv_row(adv_body, "Anel de contagem no avatar", self.followup_countdown_ring_checkbox)

        self.interrupt_by_hotkey_checkbox = ToggleSwitch("")
        _add_kv_row(adv_body, "Atalho interrompe fala/espera", self.interrupt_by_hotkey_checkbox)

        self.interrupt_by_avatar_checkbox = ToggleSwitch("")
        _add_kv_row(adv_body, "Clique no avatar interrompe fala", self.interrupt_by_avatar_checkbox)

        self.advanced_continuity_panel.hide()
        listen_body.addWidget(self.advanced_continuity_panel)
        listen_body.addStretch(1)

        listen_card.setMinimumHeight(188)
        grid.addWidget(listen_card, 0, 1)

        # ── Seção 3: Segurança e Autonomia ──────────────────────────────────
        safety_card, safety_body = _make_section_card("Segurança e Autonomia")

        self.confirm_close_app_checkbox = ToggleSwitch("")
        _add_kv_row(safety_body, "Confirmar antes de fechar apps", self.confirm_close_app_checkbox)

        self.proactivity_combo = QComboBox()
        self.proactivity_combo.setFixedWidth(186)
        self.proactivity_combo.addItems(["discreta", "equilibrada", "proativa"])
        _ensure_input_height(self.proactivity_combo)
        _add_kv_row(safety_body, "Proatividade", self.proactivity_combo)

        self.autonomy_level_combo = QComboBox()
        self.autonomy_level_combo.setFixedWidth(186)
        self.autonomy_level_combo.addItem("0 — Observadora", 0)
        self.autonomy_level_combo.addItem("1 — Assistida", 1)
        self.autonomy_level_combo.addItem("2 — Supervisionada", 2)
        self.autonomy_level_combo.addItem("3 — Autônoma", 3)
        self.autonomy_level_combo.setToolTip(
            "Define o quanto a Panda pode agir sem pedir confirmação em cada etapa."
        )
        _ensure_input_height(self.autonomy_level_combo)
        _add_kv_row(safety_body, "Autonomia", self.autonomy_level_combo)

        self.emergency_hotkey_input = QLineEdit()
        self.emergency_hotkey_input.setPlaceholderText("Ctrl+Alt+Escape")
        self.emergency_hotkey_input.setFixedWidth(186)
        self.emergency_hotkey_input.setToolTip(
            "Atalho global que interrompe imediatamente qualquer fala, escuta ou tarefa."
        )
        _ensure_input_height(self.emergency_hotkey_input)
        _add_kv_row(safety_body, "Emergência", self.emergency_hotkey_input)
        safety_body.addStretch(1)

        grid.addWidget(safety_card, 1, 0)

        # ── Seção 4: Avatar e Modo Foco ─────────────────────────────────────
        avatar_card, avatar_body = _make_section_card("Avatar e Modo Foco")

        self.avatar_floating_checkbox = ToggleSwitch("")
        _add_kv_row(avatar_body, "Flutuação suave", self.avatar_floating_checkbox)

        self.avatar_contextual_checkbox = ToggleSwitch("")
        _add_kv_row(avatar_body, "Animações contextuais", self.avatar_contextual_checkbox)

        self.focus_visual_check_checkbox = ToggleSwitch("")
        _add_kv_row(avatar_body, "Verificação visual (Modo Foco)", self.focus_visual_check_checkbox)

        self.focus_auto_close_checkbox = ToggleSwitch("")
        self.focus_auto_close_checkbox.setToolTip(
            "Quando ativo, envia WM_CLOSE (pedido gentil de fechamento) após o aviso de distração."
        )
        _add_kv_row(avatar_body, "Fechar distração (WM_CLOSE)", self.focus_auto_close_checkbox)

        focus_apps_lbl = QLabel("Apps permitidos no Modo Foco")
        focus_apps_lbl.setStyleSheet("color: #9aa8a3; font-size: 11px; background: transparent; margin-top: 4px;")
        avatar_body.addWidget(focus_apps_lbl)
        self.focus_allowed_apps_input = QLineEdit()
        self.focus_allowed_apps_input.setPlaceholderText("code.exe, ruby.exe, notepad.exe, obsidian.exe")
        self.focus_allowed_apps_input.setToolTip(
            "Executáveis permitidos por padrão (separados por vírgula). Navegadores sempre passam pelo filtro de aba/título/visão."
        )
        _ensure_input_height(self.focus_allowed_apps_input)
        avatar_body.addWidget(self.focus_allowed_apps_input)
        avatar_body.addStretch(1)

        grid.addWidget(avatar_card, 1, 1)

        content_layout.addLayout(grid)

        # ── Seção 5: Música e Spotify ───────────────────────────────────────
        music_card, music_body = _make_section_card("Música e Spotify")

        self.music_service_combo = QComboBox()
        self.music_service_combo.setMinimumWidth(160)
        self.music_service_combo.addItems(["spotify", "local"])
        _ensure_input_height(self.music_service_combo)
        _add_kv_row(music_body, "Serviço de música", self.music_service_combo)

        spotify_creds = QHBoxLayout()
        spotify_creds.setSpacing(12)
        cid_col = QVBoxLayout()
        cid_col.setSpacing(4)
        cid_lbl = QLabel("Spotify Client ID")
        cid_lbl.setStyleSheet("color: #9aa8a3; font-size: 11px; background: transparent;")
        cid_col.addWidget(cid_lbl)
        self.spotify_client_id_input = QLineEdit()
        self.spotify_client_id_input.setPlaceholderText("Client ID do app no Spotify Developer")
        _ensure_input_height(self.spotify_client_id_input)
        cid_col.addWidget(self.spotify_client_id_input)
        spotify_creds.addLayout(cid_col, 1)

        uri_col = QVBoxLayout()
        uri_col.setSpacing(4)
        uri_lbl = QLabel("Spotify Redirect URI")
        uri_lbl.setStyleSheet("color: #9aa8a3; font-size: 11px; background: transparent;")
        uri_col.addWidget(uri_lbl)
        self.spotify_redirect_uri_input = QLineEdit()
        self.spotify_redirect_uri_input.setPlaceholderText("http://127.0.0.1:8888/callback")
        _ensure_input_height(self.spotify_redirect_uri_input)
        uri_col.addWidget(self.spotify_redirect_uri_input)
        spotify_creds.addLayout(uri_col, 1)
        music_body.addLayout(spotify_creds)

        spotify_row = QHBoxLayout()
        spotify_row.setSpacing(10)
        self.spotify_connect_button = QPushButton("Conectar Spotify")
        _ensure_input_height(self.spotify_connect_button, 32)
        self.spotify_connect_button.clicked.connect(self._connect_spotify)
        spotify_row.addWidget(self.spotify_connect_button)
        self.spotify_status_label = QLabel("Não conectado")
        self.spotify_status_label.setObjectName("MutedLabel")
        self.spotify_status_label.setWordWrap(True)
        spotify_row.addWidget(self.spotify_status_label, 1)
        music_body.addLayout(spotify_row)

        dirs_caption = QLabel("Pastas de Música Local")
        dirs_caption.setStyleSheet("color: #c7d4d0; font-weight: 600; background: transparent; margin-top: 4px;")
        music_body.addWidget(dirs_caption)

        self.music_dirs_list = QListWidget()
        self.music_dirs_list.setMinimumHeight(96)
        self.music_dirs_list.setMaximumHeight(160)
        self.music_dirs_list.setStyleSheet(
            "QListWidget { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.10); "
            "border-radius: 10px; padding: 4px; }"
            "QListWidget::item { padding: 6px 9px; border-radius: 6px; }"
            "QListWidget::item:selected { background-color: rgba(112, 244, 177, 0.16); color: #f3f6f5; }"
        )
        dirs_empty_layout = QVBoxLayout(self.music_dirs_list)
        dirs_empty_layout.setContentsMargins(0, 0, 0, 0)
        self.music_dirs_empty_label = QLabel("Nenhuma pasta adicionada")
        self.music_dirs_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.music_dirs_empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.music_dirs_empty_label.setStyleSheet("color: #687671; font-size: 12px; background: transparent;")
        dirs_empty_layout.addWidget(self.music_dirs_empty_label)
        music_body.addWidget(self.music_dirs_list)

        dir_add_row = QHBoxLayout()
        dir_add_row.setSpacing(8)
        self.dir_input = QLineEdit()
        self.dir_input.setPlaceholderText(r"Ex.: C:\Users\Usuario\Music")
        _ensure_input_height(self.dir_input)
        self.dir_input.returnPressed.connect(self._add_dir_from_input)
        dir_add_row.addWidget(self.dir_input, 1)

        self.add_dir_button = QPushButton()
        self.add_dir_button.setIcon(create_lucide_icon("plus", "#70f4b1", 15))
        self.add_dir_button.setToolTip("Adicionar caminho")
        self.add_dir_button.setFixedSize(34, 32)
        self.add_dir_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_dir_button.clicked.connect(self._add_dir_from_input)
        dir_add_row.addWidget(self.add_dir_button)

        self.browse_dir_button = QPushButton()
        self.browse_dir_button.setIcon(create_lucide_icon("folder", "#cbd5d2", 15))
        self.browse_dir_button.setToolTip("Selecionar pasta...")
        self.browse_dir_button.setFixedSize(34, 32)
        self.browse_dir_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_dir_button.clicked.connect(self._browse_music_dir)
        dir_add_row.addWidget(self.browse_dir_button)

        self.remove_dir_button = QPushButton("Remover")
        _ensure_input_height(self.remove_dir_button, 32)
        self.remove_dir_button.clicked.connect(self._remove_selected_dir)
        dir_add_row.addWidget(self.remove_dir_button)
        music_body.addLayout(dir_add_row)

        content_layout.addWidget(music_card)
        content_layout.addStretch(1)

        self.scroll_area.setWidget(content)
        root.addWidget(self.scroll_area, 1)

        # Barra inferior compacta e discreta (feedback + ações agrupadas à direita)
        sticky_bar = QFrame()
        sticky_bar.setObjectName("StickyBar")
        sticky_layout = QVBoxLayout(sticky_bar)
        sticky_layout.setContentsMargins(22, 10, 22, 12)
        sticky_layout.setSpacing(8)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.hide()
        sticky_layout.addWidget(self.feedback_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.dirty_badge = QLabel("Alterações não salvas")
        self.dirty_badge.setObjectName("DirtyBadge")
        self.dirty_badge.hide()
        btn_row.addWidget(self.dirty_badge)

        btn_row.addStretch(1)
        hint = QLabel("Ctrl+S")
        hint.setObjectName("ShortcutHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setFixedHeight(20)
        hint.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        btn_row.addWidget(hint, 0, Qt.AlignmentFlag.AlignVCenter)

        self.reload_button = QPushButton("Recarregar")
        _ensure_input_height(self.reload_button, 32)
        self.reload_button.clicked.connect(self.load_preferences)
        btn_row.addWidget(self.reload_button)

        self.save_button = QPushButton("Salvar Preferências")
        self.save_button.setObjectName("PrimaryButton")
        _ensure_input_height(self.save_button, 32)
        self.save_button.clicked.connect(self.save_preferences)
        btn_row.addWidget(self.save_button)
        sticky_layout.addLayout(btn_row)

        root.addWidget(sticky_bar)

    def _wire_dirty_tracking(self) -> None:
        line_edits = (
            self.searxng_url,
            self.emergency_hotkey_input,
            self.spotify_client_id_input,
            self.spotify_redirect_uri_input,
        )
        for le in line_edits:
            le.textChanged.connect(self._mark_dirty)

        combos = (
            self.browser_combo,
            self.search_engine_combo,
            self.music_service_combo,
            self.proactivity_combo,
            self.autonomy_level_combo,
        )
        for cb in combos:
            cb.currentIndexChanged.connect(self._mark_dirty)
            if cb.isEditable():
                cb.currentTextChanged.connect(self._mark_dirty)

        checkboxes = (
            self.confirm_close_app_checkbox,
            self.followup_enabled_checkbox,
            self.focus_visual_check_checkbox,
            self.focus_auto_close_checkbox,
            self.avatar_floating_checkbox,
            self.avatar_contextual_checkbox,
            self.listen_chime_checkbox,
            self.farewell_ends_session_checkbox,
            self.followup_countdown_ring_checkbox,
            self.interrupt_by_hotkey_checkbox,
            self.interrupt_by_avatar_checkbox,
        )
        for chk in checkboxes:
            chk.toggled.connect(self._mark_dirty)

        self.followup_timeout_spin.valueChanged.connect(self._mark_dirty)
        self.followup_question_timeout_spin.valueChanged.connect(self._mark_dirty)

    def _mark_dirty(self, *_args: object) -> None:
        if self._loading:
            return
        self._dirty = True
        self.dirty_badge.show()

    def _clear_dirty(self) -> None:
        self._dirty = False
        self.dirty_badge.hide()

    def _toggle_advanced_continuity(self, checked: bool) -> None:
        self.advanced_continuity_panel.setVisible(bool(checked))
        arrow = "▾" if checked else "▸"
        self.advanced_toggle_button.setText(f"Opções avançadas {arrow}")

    def _set_feedback(self, text: str, kind: str = "success") -> None:
        obj_name = {
            "success": "FeedbackSuccess",
            "error": "FeedbackError",
            "warning": "FeedbackWarning",
        }.get(kind, "FeedbackSuccess")
        self.feedback_label.setObjectName(obj_name)
        self.feedback_label.style().unpolish(self.feedback_label)
        self.feedback_label.style().polish(self.feedback_label)
        self.feedback_label.setText(text)
        self.feedback_label.show()
        if kind == "success":
            self._feedback_timer.start()
        else:
            self._feedback_timer.stop()

    def _update_dirs_empty_state(self) -> None:
        if hasattr(self, "music_dirs_empty_label"):
            self.music_dirs_empty_label.setVisible(self.music_dirs_list.count() == 0)

    def _add_dir_item(self, path_str: str) -> None:
        cleaned = path_str.strip()
        if not cleaned:
            return
        for idx in range(self.music_dirs_list.count()):
            if self.music_dirs_list.item(idx).text().casefold() == cleaned.casefold():
                return
        self.music_dirs_list.addItem(cleaned)
        self._update_dirs_empty_state()
        self._mark_dirty()

    def _add_dir_from_input(self) -> None:
        text = self.dir_input.text().strip()
        if not text:
            return
        self._add_dir_item(text)
        self.dir_input.clear()

    def _browse_music_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Selecionar Pasta de Músicas Locais",
            str(Path.home()),
        )
        if chosen:
            self._add_dir_item(chosen)

    def _remove_selected_dir(self) -> None:
        row = self.music_dirs_list.currentRow()
        if row >= 0:
            self.music_dirs_list.takeItem(row)
            self._update_dirs_empty_state()
            self._mark_dirty()

    def load_preferences(self) -> None:
        self._loading = True
        try:
            self.searxng_url.setText(self._settings_repo.get("searxng_url", DEFAULT_URL))
            prefs = self._settings_repo.get_preferences()
            self.browser_combo.setCurrentText(str(prefs.get("default_browser", "system")))

            engine_idx = self.search_engine_combo.findText(
                str(prefs.get("default_search_engine", "google"))
            )
            if engine_idx >= 0:
                self.search_engine_combo.setCurrentIndex(engine_idx)

            music_idx = self.music_service_combo.findText(
                str(prefs.get("default_music_service", "spotify"))
            )
            if music_idx >= 0:
                self.music_service_combo.setCurrentIndex(music_idx)

            self.music_dirs_list.clear()
            for directory in prefs.get("local_music_dirs", []):
                self._add_dir_item(str(directory))
            self._update_dirs_empty_state()

            cfg = self._orchestrator.config
            self.confirm_close_app_checkbox.setChecked(bool(cfg.confirm_close_app))
            self.followup_enabled_checkbox.setChecked(bool(cfg.followup_enabled))
            self.followup_timeout_spin.setValue(float(cfg.followup_timeout_s))
            proact_idx = self.proactivity_combo.findText(str(cfg.proactivity_level))
            if proact_idx >= 0:
                self.proactivity_combo.setCurrentIndex(proact_idx)
            auto_idx = self.autonomy_level_combo.findData(int(getattr(cfg, "autonomy_level", 2)))
            if auto_idx >= 0:
                self.autonomy_level_combo.setCurrentIndex(auto_idx)
            self.emergency_hotkey_input.setText(
                str(getattr(cfg, "emergency_stop_hotkey", "Ctrl+Alt+Escape"))
            )
            self.focus_visual_check_checkbox.setChecked(
                bool(getattr(cfg, "focus_visual_check_enabled", True))
            )
            self.focus_auto_close_checkbox.setChecked(
                bool(getattr(cfg, "focus_auto_close_enabled", False))
            )
            allowed_apps = list(
                getattr(
                    cfg,
                    "focus_allowed_apps",
                    ["code.exe", "ruby.exe", "notepad.exe", "obsidian.exe"],
                )
            )
            self.focus_allowed_apps_input.setText(", ".join(str(a) for a in allowed_apps if str(a).strip()))
            self.avatar_floating_checkbox.setChecked(
                bool(getattr(cfg, "avatar_floating_enabled", True))
            )
            self.avatar_contextual_checkbox.setChecked(
                bool(getattr(cfg, "avatar_contextual_animations", True))
            )
            self.listen_chime_checkbox.setChecked(
                bool(getattr(cfg, "listen_chime_enabled", True))
            )
            self.followup_question_timeout_spin.setValue(float(cfg.followup_question_timeout_s))
            self.farewell_ends_session_checkbox.setChecked(bool(cfg.farewell_ends_session))
            self.followup_countdown_ring_checkbox.setChecked(bool(cfg.followup_countdown_ring))
            self.interrupt_by_hotkey_checkbox.setChecked(bool(cfg.interrupt_by_hotkey))
            self.interrupt_by_avatar_checkbox.setChecked(bool(cfg.interrupt_by_avatar))
            self.spotify_client_id_input.setText(cfg.spotify_client_id)
            self.spotify_redirect_uri_input.setText(cfg.spotify_redirect_uri)
            self._refresh_spotify_status()
        finally:
            self._loading = False
        self._clear_dirty()

    def _get_spotify_oauth_client(self) -> SpotifyOAuthClient:
        deps = getattr(self._orchestrator, "action_deps", None)
        svc = getattr(deps, "spotify_service", None) if deps is not None else None
        oauth = getattr(svc, "_oauth_client", None) if svc is not None else None
        if isinstance(oauth, SpotifyOAuthClient):
            return oauth
        return SpotifyOAuthClient(
            self._orchestrator.config.data_dir,
            client_id=self._orchestrator.config.spotify_client_id,
            redirect_uri=self._orchestrator.config.spotify_redirect_uri,
        )

    def _refresh_spotify_status(self) -> None:
        client = self._get_spotify_oauth_client()
        if client.is_connected() and not client.has_playlist_access():
            self.spotify_status_label.setText("Reconecte o Spotify para permitir acesso às playlists.")
        elif client.is_connected():
            self.spotify_status_label.setText("Autorização salva. Reprodução exige Premium.")
        else:
            self.spotify_status_label.setText("Não conectado (usa busca por URI)")

    def _connect_spotify(self) -> None:
        client_id = self.spotify_client_id_input.text().strip()
        redirect_uri = (
            self.spotify_redirect_uri_input.text().strip() or "http://127.0.0.1:8888/callback"
        )
        if not client_id:
            self._set_feedback("Informe o Spotify Client ID antes de conectar.", "error")
            return

        self.save_preferences()
        client = self._get_spotify_oauth_client()
        client.update_credentials(client_id, redirect_uri)

        self.spotify_connect_button.setEnabled(False)
        self._set_feedback("Abrindo navegador para autorizar o Spotify...", "warning")
        self._spotify_thread = _SpotifyAuthThread(client, self)
        self._spotify_thread.succeeded.connect(self._on_spotify_auth_ok)
        self._spotify_thread.failed.connect(self._on_spotify_auth_failed)
        self._spotify_thread.start()

    def _on_spotify_auth_ok(self) -> None:
        self.spotify_connect_button.setEnabled(True)
        self._refresh_spotify_status()
        self._set_feedback(
            "Spotify autorizado. A reprodução requer Premium e um dispositivo disponível.",
            "success",
        )

    def _on_spotify_auth_failed(self, err: str) -> None:
        self.spotify_connect_button.setEnabled(True)
        self._refresh_spotify_status()
        self._set_feedback(f"Falha ao conectar Spotify: {err}", "error")

    def save_preferences(self) -> bool:
        try:
            endpoint = validate_endpoint(self.searxng_url.text().strip() or DEFAULT_URL)
        except ValueError as exc:
            self._set_feedback(str(exc), "error")
            return False
        browser = self.browser_combo.currentText().strip() or "system"
        search_engine = self.search_engine_combo.currentText().strip() or "google"
        music_service = self.music_service_combo.currentText().strip() or "spotify"
        music_dirs = [
            self.music_dirs_list.item(i).text().strip()
            for i in range(self.music_dirs_list.count())
            if self.music_dirs_list.item(i).text().strip()
        ]

        spotify_client_id = self.spotify_client_id_input.text().strip()
        spotify_redirect_uri = (
            self.spotify_redirect_uri_input.text().strip()
            or "http://127.0.0.1:8888/callback"
        )

        self._settings_repo.set_many(
            {
                "default_browser": browser,
                "searxng_url": endpoint,
                "default_search_engine": search_engine,
                "default_music_service": music_service,
                "local_music_dirs": music_dirs,
                "confirm_close_app": self.confirm_close_app_checkbox.isChecked(),
                "followup_enabled": self.followup_enabled_checkbox.isChecked(),
                "followup_timeout_s": float(self.followup_timeout_spin.value()),
                "followup_question_timeout_s": float(self.followup_question_timeout_spin.value()),
                "proactivity_level": self.proactivity_combo.currentText() or "equilibrada",
                "autonomy_level": int(
                    self.autonomy_level_combo.currentData()
                    if self.autonomy_level_combo.currentData() is not None
                    else 2
                ),
                "emergency_stop_hotkey": self.emergency_hotkey_input.text().strip()
                or "Ctrl+Alt+Escape",
                "focus_visual_check_enabled": self.focus_visual_check_checkbox.isChecked(),
                "focus_auto_close_enabled": self.focus_auto_close_checkbox.isChecked(),
                "focus_allowed_apps": [
                    item.strip()
                    for item in self.focus_allowed_apps_input.text().split(",")
                    if item.strip()
                ],
                "avatar_floating_enabled": self.avatar_floating_checkbox.isChecked(),
                "avatar_contextual_animations": self.avatar_contextual_checkbox.isChecked(),
                "listen_chime_enabled": self.listen_chime_checkbox.isChecked(),
                "farewell_ends_session": self.farewell_ends_session_checkbox.isChecked(),
                "followup_countdown_ring": self.followup_countdown_ring_checkbox.isChecked(),
                "interrupt_by_hotkey": self.interrupt_by_hotkey_checkbox.isChecked(),
                "interrupt_by_avatar": self.interrupt_by_avatar_checkbox.isChecked(),
                "spotify_client_id": spotify_client_id,
                "spotify_redirect_uri": spotify_redirect_uri,
            }
        )
        self._orchestrator.reload_settings()
        self.emergency_changed.emit(self._orchestrator.config.emergency_stop_hotkey)
        deps = getattr(self._orchestrator, "action_deps", None)
        svc = getattr(deps, "spotify_service", None) if deps is not None else None
        oauth = getattr(svc, "_oauth_client", None) if svc is not None else None
        if isinstance(oauth, SpotifyOAuthClient):
            oauth.update_credentials(spotify_client_id, spotify_redirect_uri)
        self._refresh_spotify_status()
        self._clear_dirty()
        self._set_feedback("Preferências salvas e recarregadas com sucesso.", "success")
        return True


__all__ = ["PreferencesView"]
