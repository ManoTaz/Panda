# Arquitetura do Sistema — Panda

## 1. Visão Geral e Princípios Arquiteturais

O **Panda** segue uma arquitetura **híbrida determinística e modular**:

1. **Separação estrita entre interpretação e execução**: o modelo de linguagem local (Ollama) atua apenas como interpretador semântico — identifica intenções em português brasileiro, preenche parâmetros, aproveita preferências e histórico recente e seleciona funções registradas. Toda ação no sistema operacional é executada por código Python determinístico e tipado.
2. **APIs nativas antes de automação frágil**: o sistema evita simular cliques de mouse, atalhos genéricos ou reconhecimento visual/OCR sempre que existem APIs nativas do Windows (Win32 `user32`, `powrprof`, Registro `winreg`, COM `WScript.Shell`, Core Audio COM, `psutil`, `os.startfile`, `subprocess` com `shell=False`).
3. **Baixo acoplamento e extensibilidade**: novas ações são adicionadas por meio de modelos Pydantic + `@panda_action` / `FunctionRegistry` sem modificações no núcleo (`core/`) ou na camada de IA (`ai/`).
4. **Privacidade e operação local**: captura de voz, STT (Faster-Whisper), LLM (Ollama), TTS (Piper/SAPI) e persistência (SQLite) executam localmente no dispositivo do usuário.

---

## 2. Estrutura de Pacotes e Responsabilidades

```text
src/panda/
├── __init__.py
├── __main__.py              # Ponto de entrada CLI (--text, --voice, --gui)
├── config.py                # PandaConfig e recarga dinâmica load_effective_config()
├── logging_setup.py         # Logging estruturado em console + RotatingFileHandler
├── app.py                   # Bootstrap da aplicação GUI + Tray + Hotkey (Etapa 3)
├── storage/                 # Persistência SQLite com WAL e migrações
│   ├── database.py          # DatabaseManager (RLock, WAL, busy_timeout, migrações)
│   ├── models.py            # Modelos Pydantic (App, Site, Routine, History)
│   └── repositories.py      # SettingsRepo, AppsRepo, SitesRepo, RoutinesRepo, HistoryRepo
├── registry/                # Registro extensível de funções, validação e segurança
│   ├── schema.py            # SafetyLevel, ToolCall, ActionResult, ActionSpec, ActionDependencies
│   ├── registry.py          # FunctionRegistry, export_ollama_tools, @panda_action
│   └── security.py          # ConfirmationGate, PendingConfirmation, validadores de URL/path/processo
├── audio/                   # Captura de áudio desacoplada
│   ├── base.py              # ABC AudioCaptureBackend, AudioDeviceInfo, AudioResult
│   └── capture.py           # SoundDeviceCapture, QtAudioCapture, WavBufferCapture
├── stt/                     # Reconhecimento de fala local (Speech-to-Text)
│   ├── base.py              # ABC SpeechToTextEngine, TranscriptionResult, STTUnavailableError
│   └── faster_whisper_stt.py# FasterWhisperSTT (lazy import) e MockSTTEngine
├── ai/                      # Interpretação de linguagem natural local
│   ├── base.py              # ABC CommandInterpreter, tipos de AIInterpretation, ContextTurn
│   ├── prompts.py           # Construtor de system prompt pt-BR + contexto + preferências
│   └── ollama_client.py     # OllamaInterpreter (httpx, /api/chat tools + fallback JSON)
├── tts/                     # Síntese de voz (Text-to-Speech)
│   ├── base.py              # ABC TextToSpeechEngine e NullTTSEngine
│   ├── piper_tts.py         # PiperTTSEngine (CLI/pacote + reprodução WAV)
│   └── sapi_tts.py          # WindowsSapiTTSEngine (fallback COM SAPI.SpVoice)
├── core/                    # Orquestração do pipeline e memória contextual
│   ├── context.py           # ContextWindow (turnos recentes e entidades ativas)
│   └── orchestrator.py      # PandaOrchestrator (máquina de estados E2E)
├── services/                # Serviços determinísticos do sistema (Etapa 2)
│   ├── app_discovery.py     # Descoberta de apps (Registro + Menu Iniciar)
│   ├── audio_backend.py     # Pycaw + ctypes Core Audio COM + teclas de mídia
│   ├── music_service.py     # LocalMusicService (mutagen + pygame) + SpotifyDesktopService
│   └── window_manager.py    # Gerenciamento de janelas e múltiplos monitores (Win32)
├── actions/                 # Funções registradas expostas à IA
│   ├── core_actions.py      # Ações básicas de núcleo (data/hora, info do assistente)
│   ├── registration.py      # Wiring entre core_actions e domain_registry (M2)
│   └── ...                  # Ações de domínio (apps, internet, audio_media, windows, system, routines)
└── gui/                     # Interface gráfica PySide6 (Etapa 3)
    ├── theme.py             # Tema escuro em QSS
    ├── hotkey.py            # Atalho global Win32 RegisterHotKey + filtro nativo
    ├── tray.py              # Ícone e menu na bandeja do sistema
    ├── worker.py            # PipelineWorker em QThread dedicado
    ├── main_window.py       # Janela principal com navegação lateral
    └── views/               # 7 telas (Status, Apps, Sites, Rotinas, Histórico, Voz/IA, Preferências)
```

---

## 3. Fluxo do Pipeline Ponta a Ponta

O `PandaOrchestrator` coordena o ciclo completo por meio da máquina de estados `AssistantState`:

```text
IDLE
  ├─(voz)─▶ LISTENING (AudioCaptureBackend)
  │            └─▶ TRANSCRIBING (SpeechToTextEngine)
  │                   └─▶ INTERPRETING (CommandInterpreter / Ollama)
  └─(texto)──────────────▶ INTERPRETING
                              ├─▶ DirectReply ──────────────────────▶ RESPONDING ─▶ IDLE
                              ├─▶ ClarificationRequired ────────────▶ AWAITING_CLARIFICATION
                              ├─▶ InterpretationError ──────────────▶ RESPONDING ─▶ IDLE
                              └─▶ ExecuteActions
                                     ├─(validação Pydantic falha)───▶ RESPONDING ─▶ IDLE
                                     ├─(needs_confirmation=True)────▶ AWAITING_CONFIRMATION
                                     │                                  ├─("sim")─▶ EXECUTING
                                     │                                  └─("não")─▶ CANCELLED ─▶ IDLE
                                     └─(seguro/aprovado)────────────▶ EXECUTING
                                                                        └─▶ RESPONDING (TTS + History) ─▶ IDLE
```

### Destaques do Fluxo
- **Pré-validação de chamadas múltiplas**: antes de executar qualquer passo de `ExecuteActions` ou `ActionResult.follow_up_calls` (como rotinas), todas as chamadas são validadas pelo `FunctionRegistry`. Se qualquer passo requerer confirmação, a execução pausa exatamente antes dele com `PendingConfirmation` preservando `remaining_calls`.
- **Contexto e preferências**: antes da interpretação, o orquestrador monta `InterpretationContext` com preferências do usuário (`default_music_service`, `default_browser`, `default_search_engine`), listas resumidas de aplicativos, sites e rotinas cadastrados e os últimos turnos do `ContextWindow`.
- **Atualizações declarativas de contexto**: ações bem-sucedidas retornam `ActionResult.context_updates` (por exemplo, `{"last_app": "spotify", "last_music_query": "Everlong"}`), mantendo o `core/` agnóstico aos nomes de funções de domínio.
- **Isolamento de falhas de TTS**: se a síntese de voz falhar após uma ação bem-sucedida, o erro de áudio é registrado como aviso sem mascarar o sucesso da ação nem travar o histórico.

---

## 4. Modelo de Segurança

O sistema aplica defesa em profundidade para impedir execução arbitrária via linguagem natural:

1. **Whitelist fechada de funções**: a IA só pode invocar ações explicitamente registradas no `FunctionRegistry`.
2. **Validação estrita com Pydantic**: todo `args_model` opera com `extra="forbid"`, bloqueando argumentos desconhecidos ou mal tipados com `ActionValidationError`.
3. **Proibição de shell e código arbitrário**: não há uso de `eval`, `exec` ou `subprocess(..., shell=True)`. Interpretadores de shell/script (`cmd.exe`, `powershell.exe`, `pwsh.exe`, `wscript.exe`, `cscript.exe`, `mshta.exe`, `rundll32.exe`, `regsvr32.exe`, `bash.exe`, `wsl.exe`) são bloqueados pelo guard `is_blocked_shell_interpreter`.
4. **Guards de URL, caminhos e processos**:
   - `validate_http_url`: aceita apenas `http` e `https`, rejeitando esquemas como `javascript:`, `data:`, `vbscript:` e `file:`.
   - `validate_safe_open_path`: bloqueia caminhos UNC (`\\servidor\compartilhamento`) e extensões executáveis/script (`.exe`, `.bat`, `.cmd`, `.ps1`, `.vbs`, `.js`, `.msi`, `.lnk`, etc.).
   - `is_protected_system_process`: impede encerramento de processos críticos do Windows (`System`, `Idle`, `csrss.exe`, `wininit.exe`, `lsass.exe`, `smss.exe`, `services.exe`, `winlogon.exe`) mesmo com `force=True`.
5. **Confirmação explícita (`ConfirmationGate`)**: ações com `SafetyLevel.DESTRUCTIVE` ou `requires_confirmation=True` (como desligar, reiniciar, suspender e `close_app`, tanto com `force=False` via `WM_CLOSE` quanto `force=True`) exigem confirmação com token e TTL configurável.
6. **Sem privilégios elevados desnecessários**: nenhuma rotina solicita elevação UAC (`runas`).
7. **Auditoria em SQLite**: toda interação, decisão de confirmação, erro e duração é registrada na tabela `command_history` usando queries estritamente parametrizadas.

---

## 5. Concorrência, Banco de Dados e GUI

- **SQLite WAL**: `DatabaseManager` utiliza `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `check_same_thread=False` e `threading.RLock()` em transações de escrita, permitindo acesso seguro entre a thread da interface gráfica e a thread do pipeline.
- **GUI responsiva**: na interface PySide6, o `PipelineWorker` executa captura, STT, LLM, execução de ações e TTS em uma `QThread` dedicada, comunicando mudanças de estado à `MainWindow` e à bandeja do sistema por sinais Qt.
- **Atalho global sem keylogger**: o registro de atalho global usa `RegisterHotKey` + `QAbstractNativeEventFilter` (`WM_HOTKEY`), sem ganchos globais de teclado (`SetWindowsHookEx`).
