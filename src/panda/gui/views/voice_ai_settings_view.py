"""Tela 6: Configurações de Voz, STT, TTS, Ollama e Atalho Global."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from panda.audio.base import AudioDeviceInfo
from panda.audio.capture import create_audio_capture
from panda.core.orchestrator import PandaOrchestrator
from panda.gui.hotkey import parse_hotkey
from panda.gui.theme import (
    ToggleSwitch,
    add_noir_kv_row,
    configure_transparent_scroll_area,
    create_lucide_icon,
    make_icon_button,
    make_noir_card,
    make_shortcut_chip,
)
from panda.storage.repositories import SettingsRepo
from panda.tts.kokoro_tts import (
    KOKORO_PTBR_VOICES,
    default_kokoro_models_dir,
    download_kokoro_models,
)

logger = logging.getLogger("panda.gui.views.voice_ai")


class _KokoroDownloadThread(QThread):
    """Thread em segundo plano para baixar modelo Kokoro INT8 e vozes."""

    succeeded = Signal(str, str)
    failed = Signal(str)

    def __init__(self, target_dir: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._target_dir = target_dir

    def run(self) -> None:
        try:
            model_path, voices_path = download_kokoro_models(self._target_dir, variant="int8")
            self.succeeded.emit(str(model_path), str(voices_path))
        except Exception as exc:
            self.failed.emit(str(exc))


class VoiceAISettingsView(QWidget):
    """Configurações de IA local (Ollama), Whisper STT, Kokoro/Piper/SAPI TTS, Microfone e Avatar."""

    hotkey_changed = Signal(str)
    mute_hotkey_changed = Signal(str)
    settings_saved = Signal()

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
        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self.save_settings)
        self.refresh_audio_devices()
        self.load_from_config()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        configure_transparent_scroll_area(scroll, container, "VoiceAI")

        layout = QVBoxLayout(container)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(14)

        def _make_form() -> QFormLayout:
            f = QFormLayout()
            f.setSpacing(9)
            f.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            return f

        # ── 1. IA Local (Ollama) ─────────────────────────────────────────────
        ollama_card, ollama_body = make_noir_card("IA Local (Ollama)")
        ollama_form = _make_form()

        self.ollama_url_input = QLineEdit()
        self.ollama_url_input.setMinimumHeight(32)
        self.ollama_url_input.setPlaceholderText("http://127.0.0.1:11434")
        ollama_form.addRow("URL do Ollama:", self.ollama_url_input)

        self.ollama_model_input = QLineEdit()
        self.ollama_model_input.setMinimumHeight(32)
        self.ollama_model_input.setPlaceholderText("gemma4:e4b")
        ollama_form.addRow("Modelo:", self.ollama_model_input)

        self.ollama_timeout_spin = QDoubleSpinBox()
        self.ollama_timeout_spin.setMinimumHeight(32)
        self.ollama_timeout_spin.setRange(1.0, 300.0)
        self.ollama_timeout_spin.setDecimals(1)
        self.ollama_timeout_spin.setSuffix(" s")
        ollama_form.addRow("Timeout (segundos):", self.ollama_timeout_spin)

        ollama_body.addLayout(ollama_form)
        self.ollama_auto_start_checkbox = ToggleSwitch("")
        add_noir_kv_row(ollama_body, "Iniciar Ollama automaticamente com a Panda", self.ollama_auto_start_checkbox)

        ollama_form2 = _make_form()
        self.vram_profile_combo = QComboBox()
        self.vram_profile_combo.setMinimumHeight(32)
        self.vram_profile_combo.addItem("Automático (Whisper na CPU)", "auto")
        self.vram_profile_combo.addItem("Equilibrado (GPU + RAM)", "balanced")
        self.vram_profile_combo.addItem("Máxima Velocidade (GPU)", "gpu_max")
        self.vram_profile_combo.addItem("Zero VRAM (CPU / RAM)", "cpu_only")
        self.vram_profile_combo.addItem("Personalizado", "custom")
        ollama_form2.addRow("Perfil de GPU / VRAM:", self.vram_profile_combo)
        self.context_size = QSpinBox()
        self.context_size.setMinimumHeight(32)
        self.context_size.setRange(2048, 65536)
        self.context_size.setSingleStep(2048)
        ollama_form2.addRow("Contexto (tokens):", self.context_size)
        self.gpu_layers = QSpinBox()
        self.gpu_layers.setMinimumHeight(32)
        self.gpu_layers.setRange(-1, 200)
        self.gpu_layers.setSpecialValueText("Automático")
        ollama_form2.addRow("Camadas na GPU (0 = CPU):", self.gpu_layers)
        self.gpu_layers.valueChanged.connect(lambda _: self.vram_profile_combo.setCurrentIndex(
            self.vram_profile_combo.findData("custom")))

        def apply_profile(index):
            from panda.config import resolve_vram_profile
            profile = self.vram_profile_combo.itemData(index)
            if profile != "custom":
                values = resolve_vram_profile(profile)
                self.gpu_layers.setValue(values["ollama_num_gpu"])
                self.vram_profile_combo.setCurrentIndex(index)
                self.whisper_device_combo.setCurrentText(values["whisper_device"])

        self.vram_profile_combo.activated.connect(apply_profile)
        ollama_body.addLayout(ollama_form2)

        quick_ai_row = QHBoxLayout()
        quick_ai_row.setSpacing(8)
        defaults = QPushButton("Aplicar Gemma 4 E4B (16k)")
        defaults.setMinimumHeight(30)

        def reset_model():
            self.ollama_model_input.setText("gemma4:e4b")
            self.context_size.setValue(16384)
            apply_profile(0)

        defaults.clicked.connect(reset_model)
        quick_ai_row.addWidget(defaults)

        self.auto_thinking_button = QPushButton("Raciocínio automático em todas as tarefas")
        self.auto_thinking_button.setMinimumHeight(30)
        self.auto_thinking_button.clicked.connect(self._use_auto_thinking)
        quick_ai_row.addWidget(self.auto_thinking_button)
        quick_ai_row.addStretch(1)
        ollama_body.addLayout(quick_ai_row)

        ollama_tasks = _make_form()
        self.task_fields = {}
        complex_model = self.task_fields["complex_chat"] = QLineEdit()
        complex_model.setMinimumHeight(32)
        complex_model.setPlaceholderText("Usar modelo principal")
        complex_model.setToolTip("Opcional. Usado com 5 pontos ou mais em comandos e conversa, "
                                 "inclusive ao pedir para pensar com calma. Exige um modelo local.")
        ollama_tasks.addRow("Comandos complexos (5+):", complex_model)
        self.thinking_fields = {}
        for key, label in [("chat", "Comandos e conversa"), ("plan", "Planejamento"),
                           ("writing", "Escrita"), ("vision", "Visão"), ("research", "Pesquisa")]:
            if key != "chat":
                field = self.task_fields[key] = QLineEdit()
                field.setMinimumHeight(32)
                field.setPlaceholderText("Usar modelo principal")
                ollama_tasks.addRow(label + ":", field)
            mode = self.thinking_fields[key] = QComboBox()
            mode.setMinimumHeight(32)
            mode.addItem("Automático", "auto")
            mode.addItem("Sempre rápido", "never")
            mode.addItem("Sempre raciocinar", "always")
            mode.setToolTip(
                "No automático, a Panda avalia o pedido localmente. "
                "Para um pedido específico, diga “pensa com calma” ou “responde rapidinho”."
            )
            ollama_tasks.addRow("Raciocínio · " + label + ":", mode)

        self.ollama_keep_alive_combo = QComboBox()
        self.ollama_keep_alive_combo.setMinimumHeight(32)
        self.ollama_keep_alive_combo.addItem("Imediato (0)", "0")
        self.ollama_keep_alive_combo.addItem("30 segundos", "30s")
        self.ollama_keep_alive_combo.addItem("1 minuto", "1m")
        self.ollama_keep_alive_combo.addItem("2 minutos", "2m")
        self.ollama_keep_alive_combo.addItem("5 minutos", "5m")
        ollama_tasks.addRow("Manter Ollama na VRAM por:", self.ollama_keep_alive_combo)
        ollama_body.addLayout(ollama_tasks)

        layout.addWidget(ollama_card)

        # ── 2. Reconhecimento de Fala (Whisper STT) ──────────────────────────
        whisper_card, whisper_body = make_noir_card("Reconhecimento de Fala (Whisper STT)")
        whisper_form = _make_form()

        self.whisper_model_combo = QComboBox()
        self.whisper_model_combo.setMinimumHeight(32)
        self.whisper_model_combo.setEditable(True)
        self.whisper_model_combo.addItems(["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"])
        whisper_form.addRow("Modelo Whisper:", self.whisper_model_combo)

        self.whisper_device_combo = QComboBox()
        self.whisper_device_combo.setMinimumHeight(32)
        self.whisper_device_combo.addItems(["auto", "cpu", "cuda"])
        self.whisper_device_combo.setToolTip(
            "Auto usa CUDA quando disponível e volta à CPU em caso de falha. "
            "CUDA exige GPU NVIDIA e bibliotecas compatíveis."
        )
        whisper_form.addRow("Dispositivo:", self.whisper_device_combo)

        self.whisper_compute_combo = QComboBox()
        self.whisper_compute_combo.setMinimumHeight(32)
        self.whisper_compute_combo.setEditable(True)
        self.whisper_compute_combo.addItems(["auto", "int8", "int8_float16", "int8_float32", "float16", "float32"])
        whisper_form.addRow("Precisão (compute_type):", self.whisper_compute_combo)

        self.whisper_language_input = QLineEdit()
        self.whisper_language_input.setMinimumHeight(32)
        self.whisper_language_input.setPlaceholderText("pt")
        whisper_form.addRow("Idioma:", self.whisper_language_input)
        whisper_body.addLayout(whisper_form)

        layout.addWidget(whisper_card)

        # ── 3. Síntese de Voz (TTS) ──────────────────────────────────────────
        tts_card, tts_body = make_noir_card("Síntese de Voz (TTS)")
        tts_form = _make_form()

        self.tts_backend_combo = QComboBox()
        self.tts_backend_combo.setMinimumHeight(32)
        self.tts_backend_combo.addItems(["auto", "qwen3", "kokoro", "piper", "sapi", "none"])
        tts_form.addRow("Backend TTS:", self.tts_backend_combo)

        self.qwen3_model_combo = QComboBox()
        self.qwen3_model_combo.setMinimumHeight(32)
        self.qwen3_model_combo.setEditable(True)
        self.qwen3_model_combo.addItem(
            "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
            "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        )
        self.qwen3_model_combo.addItem(
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        )
        self.qwen3_model_combo.setToolTip(
            "0.6B-Base: ~1,5 GB VRAM (Voice Clone). 1.7B-VoiceDesign: ~4 GB VRAM (descrição)."
        )
        tts_form.addRow("Modelo Qwen3-TTS:", self.qwen3_model_combo)

        qwen_py_row = QHBoxLayout()
        qwen_py_row.setSpacing(8)
        self.qwen3_python_input = QLineEdit()
        self.qwen3_python_input.setMinimumHeight(32)
        self.qwen3_python_input.setPlaceholderText("Auto (.venv-tts)")
        qwen_py_row.addWidget(self.qwen3_python_input, 1)
        self.browse_qwen3_python_button = make_icon_button("folder", "Selecionar python.exe (.venv-tts)")
        self.browse_qwen3_python_button.clicked.connect(self._browse_qwen3_python)
        qwen_py_row.addWidget(self.browse_qwen3_python_button)
        tts_form.addRow("Qwen3-TTS Python:", qwen_py_row)

        qwen_ref_row = QHBoxLayout()
        qwen_ref_row.setSpacing(8)
        self.qwen3_ref_audio_input = QLineEdit()
        self.qwen3_ref_audio_input.setMinimumHeight(32)
        self.qwen3_ref_audio_input.setPlaceholderText("Opcional: áudio .wav/.mp3 (5-10s) para clonar voz")
        qwen_ref_row.addWidget(self.qwen3_ref_audio_input, 1)
        self.browse_qwen3_ref_button = make_icon_button("folder", "Selecionar áudio de referência")
        self.browse_qwen3_ref_button.clicked.connect(self._browse_qwen3_ref_audio)
        qwen_ref_row.addWidget(self.browse_qwen3_ref_button)
        tts_form.addRow("Áudio de referência:", qwen_ref_row)

        self.qwen3_ref_text_input = QLineEdit()
        self.qwen3_ref_text_input.setMinimumHeight(32)
        self.qwen3_ref_text_input.setPlaceholderText("Transcrição exata do áudio de referência (opcional)")
        tts_form.addRow("Transcrição da referência:", self.qwen3_ref_text_input)

        qwen_inst_row = QHBoxLayout()
        qwen_inst_row.setSpacing(8)
        self.qwen3_instruct_input = QLineEdit()
        self.qwen3_instruct_input.setMinimumHeight(32)
        self.qwen3_instruct_input.setPlaceholderText("Descrição da voz / sotaque (VoiceDesign)")
        qwen_inst_row.addWidget(self.qwen3_instruct_input, 1)
        self.test_qwen3_voice_button = make_icon_button("volume", "Testar voz Qwen3-TTS", color="#70f4b1")
        self.test_qwen3_voice_button.clicked.connect(self._test_qwen3_voice)
        qwen_inst_row.addWidget(self.test_qwen3_voice_button)
        tts_form.addRow("Descrição / Sotaque:", qwen_inst_row)

        kokoro_model_row = QHBoxLayout()
        kokoro_model_row.setSpacing(8)
        self.kokoro_model_input = QLineEdit()
        self.kokoro_model_input.setMinimumHeight(32)
        self.kokoro_model_input.setPlaceholderText("Auto (<data_dir>/models/kokoro/kokoro-v1.0.int8.onnx)")
        kokoro_model_row.addWidget(self.kokoro_model_input, 1)
        self.browse_kokoro_model_button = make_icon_button("folder", "Selecionar modelo Kokoro (.onnx)")
        self.browse_kokoro_model_button.clicked.connect(self._browse_kokoro_model)
        kokoro_model_row.addWidget(self.browse_kokoro_model_button)
        tts_form.addRow("Modelo Kokoro (.onnx):", kokoro_model_row)

        kokoro_voices_row = QHBoxLayout()
        kokoro_voices_row.setSpacing(8)
        self.kokoro_voices_input = QLineEdit()
        self.kokoro_voices_input.setMinimumHeight(32)
        self.kokoro_voices_input.setPlaceholderText("Auto (<data_dir>/models/kokoro/voices-v1.0.bin)")
        kokoro_voices_row.addWidget(self.kokoro_voices_input, 1)
        self.browse_kokoro_voices_button = make_icon_button("folder", "Selecionar arquivo de vozes Kokoro (.bin)")
        self.browse_kokoro_voices_button.clicked.connect(self._browse_kokoro_voices)
        kokoro_voices_row.addWidget(self.browse_kokoro_voices_button)
        tts_form.addRow("Vozes Kokoro (.bin):", kokoro_voices_row)

        kokoro_voice_row = QHBoxLayout()
        kokoro_voice_row.setSpacing(8)
        self.kokoro_voice_combo = QComboBox()
        self.kokoro_voice_combo.setMinimumHeight(32)
        self.kokoro_voice_combo.setEditable(True)
        self.kokoro_voice_combo.addItems(list(KOKORO_PTBR_VOICES))
        kokoro_voice_row.addWidget(self.kokoro_voice_combo, 1)
        self.download_kokoro_button = QPushButton(" Baixar Kokoro INT8 (~142 MB)")
        self.download_kokoro_button.setIcon(create_lucide_icon("download", "#70f4b1", 15))
        self.download_kokoro_button.setMinimumHeight(32)
        self.download_kokoro_button.clicked.connect(self._start_kokoro_download)
        kokoro_voice_row.addWidget(self.download_kokoro_button)
        tts_form.addRow("Voz Kokoro (pt-BR):", kokoro_voice_row)

        self.kokoro_speed_spin = QDoubleSpinBox()
        self.kokoro_speed_spin.setMinimumHeight(32)
        self.kokoro_speed_spin.setRange(0.5, 2.0)
        self.kokoro_speed_spin.setSingleStep(0.05)
        self.kokoro_speed_spin.setDecimals(2)
        tts_form.addRow("Velocidade Kokoro:", self.kokoro_speed_spin)

        piper_exe_row = QHBoxLayout()
        piper_exe_row.setSpacing(8)
        self.piper_exe_input = QLineEdit()
        self.piper_exe_input.setMinimumHeight(32)
        self.piper_exe_input.setPlaceholderText("Caminho opcional para piper.exe")
        piper_exe_row.addWidget(self.piper_exe_input, 1)
        self.browse_piper_exe_button = make_icon_button("folder", "Selecionar piper.exe")
        self.browse_piper_exe_button.clicked.connect(self._browse_piper_exe)
        piper_exe_row.addWidget(self.browse_piper_exe_button)
        tts_form.addRow("Executável Piper:", piper_exe_row)

        piper_model_row = QHBoxLayout()
        piper_model_row.setSpacing(8)
        self.piper_model_input = QLineEdit()
        self.piper_model_input.setMinimumHeight(32)
        self.piper_model_input.setPlaceholderText("Caminho opcional para modelo .onnx do Piper")
        piper_model_row.addWidget(self.piper_model_input, 1)
        self.browse_piper_model_button = make_icon_button("folder", "Selecionar modelo .onnx do Piper")
        self.browse_piper_model_button.clicked.connect(self._browse_piper_model)
        piper_model_row.addWidget(self.browse_piper_model_button)
        tts_form.addRow("Modelo Piper (.onnx):", piper_model_row)
        tts_body.addLayout(tts_form)

        layout.addWidget(tts_card)

        # ── 4. Entrada de Áudio e Atalho Global ──────────────────────────────
        audio_card, audio_body = make_noir_card("Entrada de Áudio e Atalho Global")
        audio_form = _make_form()

        dev_row = QHBoxLayout()
        dev_row.setSpacing(8)
        self.audio_device_combo = QComboBox()
        self.audio_device_combo.setMinimumHeight(32)
        dev_row.addWidget(self.audio_device_combo, 1)
        self.refresh_devices_button = make_icon_button("refresh", "Atualizar dispositivos de áudio")
        self.refresh_devices_button.clicked.connect(self.refresh_audio_devices)
        dev_row.addWidget(self.refresh_devices_button)
        audio_form.addRow("Microfone:", dev_row)

        self.silence_spin = QDoubleSpinBox()
        self.silence_spin.setMinimumHeight(32)
        self.silence_spin.setRange(0.1, 12.0)
        self.silence_spin.setSingleStep(0.1)
        self.silence_spin.setSuffix(" s")
        self.silence_spin.setToolTip("Aumente se a Panda interromper suas pausas entre palavras.")
        audio_form.addRow("Silêncio para encerrar:", self.silence_spin)

        self.hotkey_input = QLineEdit()
        self.hotkey_input.setMinimumHeight(32)
        self.hotkey_input.setPlaceholderText("Ex.: Ctrl+Alt+Space")
        audio_form.addRow("Atalho Global:", self.hotkey_input)

        self.mute_hotkey_input = QLineEdit()
        self.mute_hotkey_input.setMinimumHeight(32)
        self.mute_hotkey_input.setPlaceholderText("Ex.: Ctrl+Alt+M")
        audio_form.addRow("Atalho Mutar Escuta:", self.mute_hotkey_input)

        self.wake_words_input = QLineEdit()
        self.wake_words_input.setMinimumHeight(32)
        self.wake_words_input.setPlaceholderText("panda, ei panda, ok panda")
        audio_form.addRow("Palavras de Ativação:", self.wake_words_input)

        self.wake_word_model_combo = QComboBox()
        self.wake_word_model_combo.setMinimumHeight(32)
        self.wake_word_model_combo.setEditable(True)
        self.wake_word_model_combo.addItems(["tiny", "base", "small", "medium", "large-v3-turbo"])
        self.wake_word_model_combo.setToolTip("Usado para ouvir Panda e o comando na mesma frase.")
        audio_form.addRow("Modelo Whisper (Ativação):", self.wake_word_model_combo)
        audio_body.addLayout(audio_form)

        self.wake_word_enabled_checkbox = ToggleSwitch("")
        add_noir_kv_row(audio_body, "Ativar escuta contínua ao iniciar", self.wake_word_enabled_checkbox)

        layout.addWidget(audio_card)

        # ── 5. Conversa contínua ─────────────────────────────────────────────
        conv_card, conv_body = make_noir_card("Conversa Contínua (Ctrl+Shift+C)")
        self.conversation_temporary = ToggleSwitch("")
        add_noir_kv_row(conv_body, "Não salvar a conversa no histórico local", self.conversation_temporary)
        self.followup_enabled = ToggleSwitch("")
        add_noir_kv_row(conv_body, "Ouvir após perguntas da Panda por voz", self.followup_enabled)
        self.followup_context = ToggleSwitch("")
        add_noir_kv_row(conv_body, "Usar contexto nas respostas complementares", self.followup_context)

        self.conversation_timeout = QSpinBox()
        self.conversation_timeout.setMinimumHeight(32)
        self.conversation_timeout.setFixedWidth(108)
        self.conversation_timeout.setRange(10, 600)
        self.conversation_timeout.setSuffix(" s")
        add_noir_kv_row(conv_body, "Encerrar após inatividade", self.conversation_timeout)

        self.followup_wait = QSpinBox()
        self.followup_wait.setMinimumHeight(32)
        self.followup_wait.setFixedWidth(108)
        self.followup_wait.setRange(2, 30)
        self.followup_wait.setSuffix(" s")
        add_noir_kv_row(conv_body, "Espera pelo início da fala", self.followup_wait)

        self.followup_limit = QSpinBox()
        self.followup_limit.setMinimumHeight(32)
        self.followup_limit.setFixedWidth(108)
        self.followup_limit.setRange(1, 10)
        add_noir_kv_row(conv_body, "Limite de perguntas consecutivas", self.followup_limit)

        roots_lbl = QLabel("Pastas permitidas (uma por linha)")
        roots_lbl.setStyleSheet("color: #9aa8a3; font-size: 11px; background: transparent; margin-top: 2px;")
        conv_body.addWidget(roots_lbl)
        self.conversation_roots = QPlainTextEdit()
        self.conversation_roots.setPlaceholderText("Uma pasta por linha. Apague a linha para retirar a permissão.")
        self.conversation_roots.setFixedHeight(86)
        conv_body.addWidget(self.conversation_roots)

        roots_btn_row = QHBoxLayout()
        browse = make_icon_button("folder", "Adicionar pasta permitida…", color="#70f4b1")
        browse.clicked.connect(self._add_conversation_root)
        roots_btn_row.addWidget(browse)
        roots_btn_row.addStretch(1)
        conv_body.addLayout(roots_btn_row)

        layout.addWidget(conv_card)

        # ── 6. Avatar Flutuante e Balões ─────────────────────────────────────
        avatar_card, avatar_body = make_noir_card("Avatar Flutuante e Balões de Diálogo")
        self.floating_avatar_checkbox = ToggleSwitch("")
        add_noir_kv_row(avatar_body, "Exibir avatar flutuante no canto da tela", self.floating_avatar_checkbox)
        self.speech_bubbles_checkbox = ToggleSwitch("")
        add_noir_kv_row(avatar_body, "Responder com balões de diálogo no avatar", self.speech_bubbles_checkbox)
        self.start_minimized_checkbox = ToggleSwitch("")
        add_noir_kv_row(avatar_body, "Iniciar apenas no avatar/bandeja", self.start_minimized_checkbox)

        layout.addWidget(avatar_card)
        layout.addStretch(1)

        scroll.setWidget(container)
        outer.addWidget(scroll, 1)

        # Barra inferior fixa translúcida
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
        btn_row.addStretch(1)
        btn_row.addWidget(make_shortcut_chip("Ctrl+S"), 0, Qt.AlignmentFlag.AlignVCenter)

        self.reload_button = QPushButton("Recarregar")
        self.reload_button.setMinimumHeight(32)
        self.reload_button.clicked.connect(self.load_from_config)
        btn_row.addWidget(self.reload_button)

        self.save_button = QPushButton("Salvar Configurações")
        self.save_button.setObjectName("PrimaryButton")
        self.save_button.setMinimumHeight(32)
        self.save_button.clicked.connect(self.save_settings)
        btn_row.addWidget(self.save_button)
        sticky_layout.addLayout(btn_row)

        outer.addWidget(sticky_bar)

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

    def _add_conversation_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Permitir acesso à pasta")
        if folder:
            self.conversation_roots.appendPlainText(str(Path(folder)))

    def _browse_piper_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Executável Piper",
            "",
            "Executáveis (*.exe);;Todos os Arquivos (*.*)",
        )
        if path:
            self.piper_exe_input.setText(path)

    def _browse_piper_model(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Modelo ONNX do Piper",
            "",
            "Modelos ONNX (*.onnx);;Todos os Arquivos (*.*)",
        )
        if path:
            self.piper_model_input.setText(path)

    def _browse_kokoro_model(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Modelo ONNX do Kokoro",
            "",
            "Modelos ONNX (*.onnx);;Todos os Arquivos (*.*)",
        )
        if path:
            self.kokoro_model_input.setText(path)

    def _browse_kokoro_voices(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Arquivo de Vozes Kokoro",
            "",
            "Binários (*.bin);;Todos os Arquivos (*.*)",
        )
        if path:
            self.kokoro_voices_input.setText(path)

    def _browse_qwen3_python(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Python do ambiente .venv-tts",
            "",
            "Executáveis (*.exe);;Todos os Arquivos (*.*)",
        )
        if path:
            self.qwen3_python_input.setText(path)

    def _browse_qwen3_ref_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Áudio de Referência (.wav / .mp3)",
            "",
            "Áudio (*.wav *.mp3);;Todos os Arquivos (*.*)",
        )
        if path:
            self.qwen3_ref_audio_input.setText(path)

    def _test_qwen3_voice(self) -> None:
        from panda.tts.qwen3_tts import Qwen3TTSEngine

        self.test_qwen3_voice_button.setEnabled(False)
        self._set_feedback("Gerando teste de voz com Qwen3-TTS...", "warning")
        py_path = self.qwen3_python_input.text().strip() or None
        model_id = self.qwen3_model_combo.currentText().strip() or "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
        instruct = self.qwen3_instruct_input.text().strip()
        ref_audio = self.qwen3_ref_audio_input.text().strip() or None
        ref_text = self.qwen3_ref_text_input.text().strip()
        cfg = self._orchestrator.config

        class _VoiceTestThread(QThread):
            done = Signal(bool, str)

            def run(self) -> None:
                eng = Qwen3TTSEngine(
                    python_path=py_path,
                    model_id=model_id,
                    voice_instruct=instruct,
                    ref_audio=ref_audio,
                    ref_text=ref_text,
                    device=getattr(cfg, "qwen3_device", "auto"),
                    data_dir=cfg.data_dir,
                    cache_enabled=False,
                )
                try:
                    res = eng.speak("Oi! Esta é a minha nova voz em português brasileiro. Gostou?")
                    self.done.emit(res.spoken, res.error or "")
                except Exception as exc:
                    self.done.emit(False, str(exc))
                finally:
                    eng.close()

        self._qwen_test_thread = _VoiceTestThread(self)

        def _on_done(ok: bool, err: str) -> None:
            self.test_qwen3_voice_button.setEnabled(True)
            if ok:
                self._set_feedback("Teste de voz Qwen3-TTS concluído!", "success")
            else:
                self._set_feedback(f"Falha no teste de voz Qwen3-TTS: {err}", "error")

        self._qwen_test_thread.done.connect(_on_done)
        self._qwen_test_thread.start()

    def _start_kokoro_download(self) -> None:
        self.download_kokoro_button.setEnabled(False)
        self._set_feedback("Baixando modelo Kokoro INT8 e vozes para a pasta de dados...", "warning")
        target_dir = default_kokoro_models_dir(self._orchestrator.config.data_dir)
        self._download_thread = _KokoroDownloadThread(target_dir, self)
        self._download_thread.succeeded.connect(self._on_kokoro_download_ok)
        self._download_thread.failed.connect(self._on_kokoro_download_failed)
        self._download_thread.start()

    def _on_kokoro_download_ok(self, model_path: str, voices_path: str) -> None:
        self.download_kokoro_button.setEnabled(True)
        self.kokoro_model_input.setText(model_path)
        self.kokoro_voices_input.setText(voices_path)
        idx = self.tts_backend_combo.findText("kokoro")
        if idx >= 0:
            self.tts_backend_combo.setCurrentIndex(idx)
        self._set_feedback(
            "Modelos do Kokoro baixados! Clique em 'Salvar Configurações' para ativar.",
            "success",
        )

    def _on_kokoro_download_failed(self, err: str) -> None:
        self.download_kokoro_button.setEnabled(True)
        self._set_feedback(f"Falha ao baixar Kokoro: {err}", "error")

    def _discover_input_devices(self) -> list[AudioDeviceInfo]:
        capture = self._orchestrator.audio_capture
        if capture is None:
            try:
                capture = create_audio_capture(self._orchestrator.config)
            except Exception:
                return []
        try:
            return list(capture.list_input_devices())
        except Exception as exc:
            logger.debug("Não foi possível listar dispositivos de entrada: %s", exc)
            return []

    def refresh_audio_devices(self) -> None:
        current_data = self.audio_device_combo.currentData()
        self.audio_device_combo.clear()
        self.audio_device_combo.addItem("Padrão do Sistema", None)

        devices = self._discover_input_devices()
        for dev in devices:
            suffix = " (Padrão)" if dev.is_default else ""
            label = f"[{dev.index}] {dev.name}{suffix}"
            self.audio_device_combo.addItem(label, dev.index)

        if current_data is not None:
            self._select_audio_device(current_data)

    def _select_audio_device(self, device_val: Any) -> None:
        if device_val is None or device_val == "":
            self.audio_device_combo.setCurrentIndex(0)
            return
        for idx in range(self.audio_device_combo.count()):
            if self.audio_device_combo.itemData(idx) == device_val:
                self.audio_device_combo.setCurrentIndex(idx)
                return
        # Caso o dispositivo configurado não esteja listado no momento, preserva-o
        self.audio_device_combo.addItem(f"Configurado ({device_val})", device_val)
        self.audio_device_combo.setCurrentIndex(self.audio_device_combo.count() - 1)

    def _use_auto_thinking(self) -> None:
        for combo in self.thinking_fields.values():
            combo.setCurrentIndex(combo.findData("auto"))

    def load_from_config(self) -> None:
        cfg = self._orchestrator.config
        self.ollama_url_input.setText(cfg.ollama_base_url)
        self.ollama_model_input.setText(cfg.ollama_model)
        self.ollama_timeout_spin.setValue(float(cfg.ollama_timeout_s))
        self.ollama_auto_start_checkbox.setChecked(bool(cfg.ollama_auto_start))
        self.context_size.setValue(cfg.ollama_num_ctx)
        self.gpu_layers.setValue(cfg.ollama_num_gpu)
        for key, field in self.task_fields.items():
            field.setText(cfg.ollama_task_models.get(key, ""))
        for key, combo in self.thinking_fields.items():
            combo.setCurrentIndex(combo.findData(cfg.ollama_thinking.get(key, "auto")))
        prof_idx = self.vram_profile_combo.findData(str(getattr(cfg, "vram_profile", "balanced")))
        if prof_idx >= 0:
            self.vram_profile_combo.setCurrentIndex(prof_idx)
        ka_idx = self.ollama_keep_alive_combo.findData(str(getattr(cfg, "ollama_keep_alive", "30s")))
        if ka_idx >= 0:
            self.ollama_keep_alive_combo.setCurrentIndex(ka_idx)

        self.whisper_model_combo.setCurrentText(cfg.whisper_model)
        dev_idx = self.whisper_device_combo.findText(cfg.whisper_device)
        if dev_idx >= 0:
            self.whisper_device_combo.setCurrentIndex(dev_idx)
        self.whisper_compute_combo.setCurrentText(cfg.whisper_compute_type)
        self.whisper_language_input.setText(cfg.whisper_language)

        tts_idx = self.tts_backend_combo.findText(cfg.tts_backend)
        if tts_idx >= 0:
            self.tts_backend_combo.setCurrentIndex(tts_idx)
        self.kokoro_model_input.setText(str(cfg.kokoro_model_path) if cfg.kokoro_model_path else "")
        self.kokoro_voices_input.setText(str(cfg.kokoro_voices_path) if cfg.kokoro_voices_path else "")
        self.qwen3_python_input.setText(
            str(cfg.qwen3_python_path) if getattr(cfg, "qwen3_python_path", None) else ""
        )
        self.qwen3_model_combo.setCurrentText(
            str(getattr(cfg, "qwen3_model_id", "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"))
        )
        self.qwen3_ref_audio_input.setText(
            str(cfg.qwen3_ref_audio) if getattr(cfg, "qwen3_ref_audio", None) else ""
        )
        self.qwen3_ref_text_input.setText(str(getattr(cfg, "qwen3_ref_text", "")))
        self.qwen3_instruct_input.setText(str(getattr(cfg, "qwen3_voice_instruct", "")))
        self.kokoro_voice_combo.setCurrentText(cfg.kokoro_voice)
        self.kokoro_speed_spin.setValue(float(cfg.kokoro_speed))
        self.piper_exe_input.setText(str(cfg.piper_executable) if cfg.piper_executable else "")
        self.piper_model_input.setText(str(cfg.piper_voice_model) if cfg.piper_voice_model else "")

        self._select_audio_device(cfg.audio_input_device)
        self.silence_spin.setValue(cfg.audio_silence_timeout_s)
        self.hotkey_input.setText(cfg.global_hotkey)
        self.mute_hotkey_input.setText(cfg.mute_hotkey)
        self.wake_words_input.setText(cfg.wake_words)
        self.wake_word_model_combo.setCurrentText(cfg.wake_word_whisper_model)
        self.wake_word_enabled_checkbox.setChecked(bool(cfg.wake_word_enabled))
        self.conversation_temporary.setChecked(cfg.conversation_temporary)
        self.followup_enabled.setChecked(cfg.followup_enabled)
        self.followup_context.setChecked(cfg.followup_context)
        self.followup_wait.setValue(cfg.followup_wait_s)
        self.followup_limit.setValue(cfg.followup_limit)
        self.conversation_timeout.setValue(cfg.conversation_timeout_s)
        self.conversation_roots.setPlainText("\n".join(map(str, cfg.conversation_roots)))

        self.floating_avatar_checkbox.setChecked(bool(cfg.floating_avatar_enabled))
        self.speech_bubbles_checkbox.setChecked(bool(cfg.speech_bubbles_enabled))
        self.start_minimized_checkbox.setChecked(bool(cfg.start_minimized_to_avatar))

    def save_settings(self) -> bool:
        if self._orchestrator.conversation_active:
            self._set_feedback("Encerre a conversa antes de salvar as configurações.", "error")
            return False
        roots = []
        for line in self.conversation_roots.toPlainText().splitlines():
            if not line.strip():
                continue
            path = Path(line.strip())
            if not path.is_absolute() or not path.is_dir():
                self._set_feedback(f"Informe uma pasta existente com caminho completo. Verifique {path}", "error")
                return False
            if str(path) not in roots:
                roots.append(str(path))
        if len(roots) > 16:
            self._set_feedback("Escolha até 16 pastas para as consultas.", "error")
            return False
        ollama_url = self.ollama_url_input.text().strip().rstrip("/")
        if not (ollama_url.startswith("http://") or ollama_url.startswith("https://")):
            self._set_feedback("URL do Ollama deve iniciar com http:// ou https://.", "error")
            return False

        ollama_model = self.ollama_model_input.text().strip()
        if not ollama_model:
            self._set_feedback("Informe o modelo do Ollama.", "error")
            return False

        whisper_model = self.whisper_model_combo.currentText().strip()
        whisper_device = self.whisper_device_combo.currentText().strip()
        whisper_compute = self.whisper_compute_combo.currentText().strip()
        whisper_lang = self.whisper_language_input.text().strip() or "pt"
        if not whisper_model:
            self._set_feedback("Informe o modelo Whisper.", "error")
            return False

        hotkey_str = self.hotkey_input.text().strip()
        try:
            parse_hotkey(hotkey_str)
        except ValueError as exc:
            self._set_feedback(f"Atalho global inválido: {exc}", "error")
            return False

        mute_hotkey_str = self.mute_hotkey_input.text().strip()
        try:
            parse_hotkey(mute_hotkey_str)
        except ValueError as exc:
            self._set_feedback(f"Atalho de mutar escuta inválido: {exc}", "error")
            return False

        wake_words_str = self.wake_words_input.text().strip() or "panda, ei panda, ok panda"
        wake_word_model = self.wake_word_model_combo.currentText().strip() or "small"

        piper_exe = self.piper_exe_input.text().strip() or None
        piper_model = self.piper_model_input.text().strip() or None
        kokoro_model = self.kokoro_model_input.text().strip() or None
        kokoro_voices = self.kokoro_voices_input.text().strip() or None
        qwen3_python = self.qwen3_python_input.text().strip() or None
        qwen3_model = self.qwen3_model_combo.currentText().strip() or "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
        qwen3_ref_audio = self.qwen3_ref_audio_input.text().strip() or None
        qwen3_ref_text = self.qwen3_ref_text_input.text().strip()
        qwen3_instruct = self.qwen3_instruct_input.text().strip()
        kokoro_voice = self.kokoro_voice_combo.currentText().strip() or KOKORO_PTBR_VOICES[0]
        tts_backend = self.tts_backend_combo.currentText().strip()
        audio_device = self.audio_device_combo.currentData()

        selected_profile = str(self.vram_profile_combo.currentData() or "balanced")
        selected_keep_alive = str(self.ollama_keep_alive_combo.currentData() or "30s")

        payload: dict[str, Any] = {
            "ollama_base_url": ollama_url,
            "ollama_model": ollama_model,
            "ollama_timeout_s": float(self.ollama_timeout_spin.value()),
            "ollama_auto_start": self.ollama_auto_start_checkbox.isChecked(),
            "ollama_keep_alive": selected_keep_alive,
            "whisper_model": whisper_model,
            "whisper_device": whisper_device,
            "whisper_compute_type": whisper_compute,
            "whisper_language": whisper_lang,
            "vram_profile": selected_profile,
            "ollama_num_ctx": self.context_size.value(),
            "ollama_num_gpu": self.gpu_layers.value(),
            "ollama_task_models": {k: f.text().strip() for k, f in self.task_fields.items() if f.text().strip()},
            "ollama_thinking": {k: f.currentData() for k, f in self.thinking_fields.items()},
            "tts_backend": tts_backend,
            "kokoro_model_path": kokoro_model,
            "kokoro_voices_path": kokoro_voices,
            "kokoro_voice": kokoro_voice,
            "kokoro_speed": float(self.kokoro_speed_spin.value()),
            "qwen3_python_path": qwen3_python,
            "qwen3_model_id": qwen3_model,
            "qwen3_ref_audio": qwen3_ref_audio,
            "qwen3_ref_text": qwen3_ref_text,
            "qwen3_voice_instruct": qwen3_instruct,
            "piper_executable": piper_exe,
            "piper_voice_model": piper_model,
            "audio_input_device": audio_device,
            "audio_silence_timeout_s": self.silence_spin.value(),
            "global_hotkey": hotkey_str,
            "mute_hotkey": mute_hotkey_str,
            "wake_words": wake_words_str,
            "wake_word_whisper_model": wake_word_model,
            "wake_word_enabled": self.wake_word_enabled_checkbox.isChecked(),
            "conversation_temporary": self.conversation_temporary.isChecked(),
            "followup_enabled": self.followup_enabled.isChecked(),
            "followup_context": self.followup_context.isChecked(),
            "followup_wait_s": self.followup_wait.value(),
            "followup_limit": self.followup_limit.value(),
            "conversation_timeout_s": self.conversation_timeout.value(),
            "conversation_roots": roots,
            "floating_avatar_enabled": self.floating_avatar_checkbox.isChecked(),
            "speech_bubbles_enabled": self.speech_bubbles_checkbox.isChecked(),
            "start_minimized_to_avatar": self.start_minimized_checkbox.isChecked(),
        }

        self._settings_repo.set_many(payload)
        self.whisper_device_combo.setCurrentText(str(payload["whisper_device"]))
        self.whisper_compute_combo.setCurrentText(str(payload["whisper_compute_type"]))
        self._orchestrator.reload_settings()
        self.hotkey_changed.emit(hotkey_str)
        self.mute_hotkey_changed.emit(mute_hotkey_str)
        self.settings_saved.emit()
        self._set_feedback("Configurações de Voz e IA salvas e recarregadas.", "success")
        return True


__all__ = ["VoiceAISettingsView"]
