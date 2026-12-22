"""Tela 7: Preferências Padrão (navegador, busca, serviço de música e pastas locais)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from panda.core.orchestrator import PandaOrchestrator
from panda.services.spotify_oauth import SpotifyOAuthClient
from panda.storage.repositories import SettingsRepo
from panda.research import DEFAULT_URL, validate_endpoint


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
        self._build_ui()
        self.load_preferences()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Preferências Padrão")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        header.addStretch(1)
        root.addLayout(header)

        card = QFrame()
        card.setObjectName("CardFrame")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        self.browser_combo = QComboBox()
        self.browser_combo.setEditable(True)
        self.browser_combo.addItems(["system", "chrome", "msedge", "firefox"])
        form.addRow("Navegador Padrão:", self.browser_combo)

        self.search_engine_combo = QComboBox()
        self.search_engine_combo.addItems(["google", "duckduckgo", "bing", "youtube"])
        form.addRow("Mecanismo de Busca:", self.search_engine_combo)
        self.searxng_url = QLineEdit()
        self.searxng_url.setPlaceholderText(DEFAULT_URL)
        self.searxng_url.setToolTip("Para pesquisar e responder sem abrir o navegador. Requer a API JSON.")
        form.addRow("Pesquisa com SearXNG:", self.searxng_url)

        self.music_service_combo = QComboBox()
        self.music_service_combo.addItems(["spotify", "local"])
        form.addRow("Serviço de Música Padrão:", self.music_service_combo)

        self.confirm_close_app_checkbox = QCheckBox(
            "Pedir confirmação antes de fechar aplicativos"
        )
        form.addRow("Segurança:", self.confirm_close_app_checkbox)

        # Fase 1.75: controles principais de continuidade
        self.followup_enabled_checkbox = QCheckBox(
            "Manter escuta aberta após responder (um chamado, várias instruções)"
        )
        form.addRow("Escuta complementar automática:", self.followup_enabled_checkbox)

        self.followup_timeout_spin = QDoubleSpinBox()
        self.followup_timeout_spin.setRange(1.0, 30.0)
        self.followup_timeout_spin.setSingleStep(0.5)
        self.followup_timeout_spin.setSuffix(" s")
        form.addRow("Tempo de espera (s):", self.followup_timeout_spin)

        self.proactivity_combo = QComboBox()
        self.proactivity_combo.addItems(["discreta", "equilibrada", "proativa"])
        form.addRow("Nível de proatividade:", self.proactivity_combo)

        # Etapa 2.9: Supervisão, níveis de autonomia e atalho de emergência
        self.autonomy_level_combo = QComboBox()
        self.autonomy_level_combo.addItem("0 — Observadora (só leitura)", 0)
        self.autonomy_level_combo.addItem("1 — Assistida (confirma cada alteração)", 1)
        self.autonomy_level_combo.addItem("2 — Supervisionada (padrão)", 2)
        self.autonomy_level_combo.addItem("3 — Autônoma (escopo pré-autorizado)", 3)
        form.addRow("Nível de autonomia:", self.autonomy_level_combo)

        self.emergency_hotkey_input = QLineEdit()
        self.emergency_hotkey_input.setPlaceholderText("Ctrl+Alt+Escape")
        form.addRow("Atalho de emergência:", self.emergency_hotkey_input)

        # Fase 4.1: Modo Foco
        self.focus_visual_check_checkbox = QCheckBox(
            "Verificação visual local em abas ambíguas do navegador"
        )
        form.addRow("Modo Foco (visão):", self.focus_visual_check_checkbox)

        self.focus_auto_close_checkbox = QCheckBox(
            "Encerramento automático gentil após avisar (avançado, WM_CLOSE)"
        )
        form.addRow("Modo Foco (fechar distração):", self.focus_auto_close_checkbox)

        # Fase 5.1: Avatar vivo
        self.avatar_floating_checkbox = QCheckBox("Flutuação suave do avatar")
        form.addRow("Avatar (floating):", self.avatar_floating_checkbox)

        self.avatar_contextual_checkbox = QCheckBox("Animações contextuais do avatar (ex.: varredura na Visão)")
        form.addRow("Avatar (animações):", self.avatar_contextual_checkbox)

        self.listen_chime_checkbox = QCheckBox("Tocar um som curto quando o microfone abrir")
        from panda.audio.chime import play_listen_chime
        sound_row = QHBoxLayout()
        sound_row.addWidget(self.listen_chime_checkbox)
        self.preview_chime = QPushButton("Testar som")
        self.preview_chime.clicked.connect(lambda: play_listen_chime())
        sound_row.addWidget(self.preview_chime)
        form.addRow("Som ao abrir o microfone:", sound_row)

        self.advanced_toggle_button = QPushButton("Opções avançadas de continuidade ▸")
        self.advanced_toggle_button.setCheckable(True)
        self.advanced_toggle_button.toggled.connect(self._toggle_advanced_continuity)
        form.addRow("", self.advanced_toggle_button)

        self.advanced_continuity_panel = QWidget()
        adv_form = QFormLayout(self.advanced_continuity_panel)
        adv_form.setContentsMargins(0, 4, 0, 4)
        adv_form.setSpacing(8)

        self.followup_question_timeout_spin = QDoubleSpinBox()
        self.followup_question_timeout_spin.setRange(2.0, 60.0)
        self.followup_question_timeout_spin.setSingleStep(1.0)
        self.followup_question_timeout_spin.setSuffix(" s")
        adv_form.addRow("Tempo de espera para perguntas:", self.followup_question_timeout_spin)

        self.farewell_ends_session_checkbox = QCheckBox("Despedidas curtas encerram o chamado imediatamente")
        adv_form.addRow("Despedidas:", self.farewell_ends_session_checkbox)

        self.followup_countdown_ring_checkbox = QCheckBox("Exibir anel de contagem regressiva no avatar")
        adv_form.addRow("Avatar:", self.followup_countdown_ring_checkbox)

        self.interrupt_by_hotkey_checkbox = QCheckBox("Atalho global interrompe fala/espera e inicia escuta")
        adv_form.addRow("Interrupção (atalho):", self.interrupt_by_hotkey_checkbox)

        self.interrupt_by_avatar_checkbox = QCheckBox("Clique no avatar interrompe fala ou encerra espera")
        adv_form.addRow("Interrupção (avatar):", self.interrupt_by_avatar_checkbox)

        self.advanced_continuity_panel.hide()
        form.addRow("", self.advanced_continuity_panel)

        self.spotify_client_id_input = QLineEdit()
        self.spotify_client_id_input.setPlaceholderText("Client ID do app no Spotify Developer")
        form.addRow("Spotify Client ID:", self.spotify_client_id_input)

        self.spotify_redirect_uri_input = QLineEdit()
        self.spotify_redirect_uri_input.setPlaceholderText("http://127.0.0.1:8888/callback")
        form.addRow("Spotify Redirect URI:", self.spotify_redirect_uri_input)

        spotify_row = QHBoxLayout()
        self.spotify_connect_button = QPushButton("Conectar Spotify")
        self.spotify_connect_button.clicked.connect(self._connect_spotify)
        spotify_row.addWidget(self.spotify_connect_button)
        self.spotify_status_label = QLabel("Não conectado")
        self.spotify_status_label.setObjectName("MutedLabel")
        spotify_row.addWidget(self.spotify_status_label, 1)
        form.addRow("Conta Spotify (Play Automático):", spotify_row)

        card_layout.addLayout(form)

        dirs_caption = QLabel("Pastas de Música Local:")
        dirs_caption.setStyleSheet("font-weight: 600; background: transparent;")
        card_layout.addWidget(dirs_caption)

        self.music_dirs_list = QListWidget()
        card_layout.addWidget(self.music_dirs_list, 1)

        dir_add_row = QHBoxLayout()
        self.dir_input = QLineEdit()
        self.dir_input.setPlaceholderText(r"Ex.: C:\Users\Usuario\Music")
        dir_add_row.addWidget(self.dir_input, 1)

        self.add_dir_button = QPushButton("Adicionar Caminho")
        self.add_dir_button.clicked.connect(self._add_dir_from_input)
        dir_add_row.addWidget(self.add_dir_button)

        self.browse_dir_button = QPushButton("Selecionar Pasta...")
        self.browse_dir_button.clicked.connect(self._browse_music_dir)
        dir_add_row.addWidget(self.browse_dir_button)

        self.remove_dir_button = QPushButton("Remover Selecionada")
        self.remove_dir_button.clicked.connect(self._remove_selected_dir)
        dir_add_row.addWidget(self.remove_dir_button)
        card_layout.addLayout(dir_add_row)

        root.addWidget(card, 1)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.hide()
        root.addWidget(self.feedback_label)

        btn_row = QHBoxLayout()
        self.reload_button = QPushButton("Recarregar")
        self.reload_button.clicked.connect(self.load_preferences)
        btn_row.addWidget(self.reload_button)
        btn_row.addStretch(1)

        self.save_button = QPushButton("Salvar Preferências")
        self.save_button.setObjectName("PrimaryButton")
        self.save_button.clicked.connect(self.save_preferences)
        btn_row.addWidget(self.save_button)
        root.addLayout(btn_row)

    def _toggle_advanced_continuity(self, checked: bool) -> None:
        self.advanced_continuity_panel.setVisible(bool(checked))
        arrow = "▾" if checked else "▸"
        self.advanced_toggle_button.setText(f"Opções avançadas de continuidade {arrow}")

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

    def _add_dir_item(self, path_str: str) -> None:
        cleaned = path_str.strip()
        if not cleaned:
            return
        for idx in range(self.music_dirs_list.count()):
            if self.music_dirs_list.item(idx).text().casefold() == cleaned.casefold():
                return
        self.music_dirs_list.addItem(cleaned)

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

    def load_preferences(self) -> None:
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
        self.emergency_hotkey_input.setText(str(getattr(cfg, "emergency_stop_hotkey", "Ctrl+Alt+Escape")))
        self.focus_visual_check_checkbox.setChecked(bool(getattr(cfg, "focus_visual_check_enabled", True)))
        self.focus_auto_close_checkbox.setChecked(bool(getattr(cfg, "focus_auto_close_enabled", False)))
        self.avatar_floating_checkbox.setChecked(bool(getattr(cfg, "avatar_floating_enabled", True)))
        self.avatar_contextual_checkbox.setChecked(bool(getattr(cfg, "avatar_contextual_animations", True)))
        self.listen_chime_checkbox.setChecked(bool(getattr(cfg, "listen_chime_enabled", True)))
        self.followup_question_timeout_spin.setValue(float(cfg.followup_question_timeout_s))
        self.farewell_ends_session_checkbox.setChecked(bool(cfg.farewell_ends_session))
        self.followup_countdown_ring_checkbox.setChecked(bool(cfg.followup_countdown_ring))
        self.interrupt_by_hotkey_checkbox.setChecked(bool(cfg.interrupt_by_hotkey))
        self.interrupt_by_avatar_checkbox.setChecked(bool(cfg.interrupt_by_avatar))
        self.spotify_client_id_input.setText(cfg.spotify_client_id)
        self.spotify_redirect_uri_input.setText(cfg.spotify_redirect_uri)
        self._refresh_spotify_status()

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
        redirect_uri = self.spotify_redirect_uri_input.text().strip() or "http://127.0.0.1:8888/callback"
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
        self._set_feedback("Spotify autorizado. A reprodução requer Premium e um dispositivo disponível.", "success")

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
                "autonomy_level": int(self.autonomy_level_combo.currentData() if self.autonomy_level_combo.currentData() is not None else 2),
                "emergency_stop_hotkey": self.emergency_hotkey_input.text().strip() or "Ctrl+Alt+Escape",
                "focus_visual_check_enabled": self.focus_visual_check_checkbox.isChecked(),
                "focus_auto_close_enabled": self.focus_auto_close_checkbox.isChecked(),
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
        self._set_feedback("Preferências salvas e recarregadas com sucesso.", "success")
        return True


__all__ = ["PreferencesView"]
