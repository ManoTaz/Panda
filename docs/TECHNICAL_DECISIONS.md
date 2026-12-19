# Decisões Técnicas e Justificativas — Panda

Este documento registra as principais escolhas arquiteturais e tecnológicas do projeto, incluindo alternativas avaliadas, substituições/fallbacks e trade-offs.

---

## 1. Linguagem e Runtime: Python 3.11+
- **Decisão**: Python 3.11+ como linguagem principal.
- **Justificativa**: ecossistema maduro para IA local (`faster-whisper`, `httpx` para Ollama), automação nativa Windows (`pywin32`, `ctypes`, `psutil`), áudio/mídia (`mutagen`, `pygame`, `pycaw`) e interface desktop (`PySide6`), além de validação declarativa com `pydantic>=2.10`. A versão 3.11 oferece ganhos relevantes de desempenho e tipagem moderna (`|`, `Literal`, `Self`).

## 2. Interface Gráfica: PySide6 (Qt 6)
- **Decisão**: `PySide6` em vez de Tkinter ou Electron/WebView.
- **Justificativa**: fornece visual moderno com QSS, suporte nativo a bandeja do sistema (`QSystemTrayIcon`), threads de trabalho (`QThread`/sinais) para não congelar a interface durante STT/LLM, captura de eventos nativos do Windows (`QAbstractNativeEventFilter` para `WM_HOTKEY`) e execução headless em testes (`QT_QPA_PLATFORM=offscreen`).

## 3. Reconhecimento de Voz (STT): Faster-Whisper com Importação Lazy
- **Decisão**: `FasterWhisperSTT` usando `faster-whisper` (`language="pt"`, `vad_filter=True`), com importação preguiçosa (*lazy import*).
- **Justificativa**: executa localmente via CTranslate2 com ótimo equilíbrio entre precisão em pt-BR e uso de memória (`int8` em CPU ou `cuda` opcional). O carregamento lazy permite que o restante do sistema (CLI texto, GUI, testes) inicialize rapidamente e sem exigir `faster-whisper` instalado.
- **Honestidade técnica**: caso `faster-whisper` não esteja instalado em runtime real de voz, o sistema **não simula transcrição** — lança `STTUnavailableError` com instruções claras de instalação. `MockSTTEngine` é restrito a testes automatizados.

## 4. Interpretação de Comandos: Ollama (`/api/chat` + Tool Calling + Fallback JSON)
- **Decisão**: cliente HTTP assíncrono/síncrono via `httpx` apontando para o servidor local do Ollama (`/api/chat`), enviando `tools` geradas dinamicamente pelo `FunctionRegistry` e suportando parsing JSON estruturado como fallback.
- **Justificativa**: modelos locais recentes (como `qwen2.5:7b`) suportam *tool calling* nativo; porém, alguns modelos menores retornam JSON estruturado no conteúdo da mensagem em vez do campo `tool_calls`. O fallback com extração de bloco JSON e validação Pydantic garante compatibilidade ampla mantendo validação estrita.
- **Alternativa descartada**: chamadas diretas sem validação ou geração de código Python/PowerShell pelo LLM — descartadas por risco de segurança (R2).

## 5. Síntese de Voz (TTS): Piper com Fallback para SAPI e NullTTSEngine
- **Decisão**: `PiperTTSEngine` como primário, `WindowsSapiTTSEngine` (`win32com.client` `SAPI.SpVoice`) como fallback nativo e `NullTTSEngine` para modo silencioso/indisponibilidade.
- **Justificativa**: Piper gera voz neural natural em pt-BR totalmente offline, mas requer binário/pacote e arquivo de voz `.onnx` configurados pelo usuário. Quando o Piper não está configurado, o SAPI nativo do Windows permite saída falada imediata sem downloads extras; caso COM/áudio não esteja disponível (ex.: ambiente headless/CI), `NullTTSEngine` evita falhas fatais.

## 6. Controle de Áudio Windows: Pycaw + Fallback Nativo `ctypes` Core Audio COM
- **Decisão**: abstração `AudioBackend` com implementação `PycawAudioBackend` e fallback automático para `CtypesCoreAudioBackend` (`IMMDeviceEnumerator`, `IAudioEndpointVolume`, `IAudioSessionManager2`, `ISimpleAudioVolume`) + `SendInput` (`VK_MEDIA_*`).
- **Justificativa**: `pycaw` e `comtypes` são dependências opcionais do extra `[audio]`. Implementar bindings diretos via `ctypes` garante que o controle determinístico de volume master, volume por aplicativo e teclas de mídia funcione em qualquer instalação Windows base sem exigir pacotes extras nem automação visual.

## 7. Persistência: SQLite em Modo WAL com Repositórios Tipados
- **Decisão**: `sqlite3` da biblioteca padrão com `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `check_same_thread=False`, `threading.RLock()` e migrações versionadas em `schema_migrations`.
- **Justificativa**: dispensa servidor externo, é transacional, suporta leituras concorrentes da GUI enquanto o worker grava histórico/estado e elimina risco de SQL injection ao exigir parâmetros vinculados (`?`) em todas as consultas.

## 8. Atalho Global: Win32 `RegisterHotKey` em vez de Hooks Globais
- **Decisão**: `user32.RegisterHotKey` + `UnregisterHotKey` via `ctypes`, capturando `WM_HOTKEY` no `QAbstractNativeEventFilter`.
- **Justificativa**: `SetWindowsHookEx` (hook global de teclado) intercepta todas as teclas digitadas pelo usuário (comportamento semelhante a *keylogger*) e sofre restrições de segurança/UAC. `RegisterHotKey` é a API oficial do Windows para atalhos globais, exige zero privilégios administrativos e não monitora digitação comum.

## 9. Encerramento Seguro de Aplicativos: `WM_CLOSE` por Padrão
- **Decisão**: `close_app(app_name, force=False)` envia `WM_CLOSE` às janelas do processo via `PostMessageW`; `force=True` (`TerminateProcess`/`psutil.Process.kill`) só ocorre quando solicitado explicitamente, exige confirmação (`SafetyLevel.DESTRUCTIVE`) e bloqueia processos críticos do sistema (`is_protected_system_process`).
- **Justificativa**: `WM_CLOSE` permite que aplicativos salvem documentos e encerrem graciosamente, evitando perda de dados. Mesmo com `force=False`, `close_app` requer confirmação para evitar fechamentos acidentais por ambiguidade de voz.

## 10. Modelo de Segurança: Zero Shell Livre e Guards Explícitos
- **Decisão**: nenhuma ação registrada aceita comandos arbitrários de shell ou expressões Python; `subprocess` usa lista de argumentos com `shell=False`; todos os modelos de argumentos definem `extra="forbid"`; validadores dedicados bloqueiam esquemas de URL perigosos (`javascript:`, `file:`, `data:`), caminhos UNC (`\\...`), extensões executáveis em `open_path` e interpretadores (`cmd.exe`, `powershell.exe`, etc.) em `register_app`/`open_app`.
- **Justificativa**: comandos de voz e saídas de LLM são entradas não confiáveis; validação determinística no `FunctionRegistry` e em `security.py` garante que erros de interpretação nunca se convertam em execução insegura.

## 11. Música Local vs. Spotify Desktop
- **Decisão**: suportar dois backends sob um contrato comum: `LocalMusicService` (indexação por tags `mutagen` + reprodução via `pygame.mixer`) e `SpotifyDesktopService` (execução de `Spotify.exe` + protocolo `spotify:search:`/`spotify:track:`).
- **Justificativa**: o cliente desktop do Spotify não expõe uma API local oficial para iniciar reprodução exata de qualquer faixa sem autenticação OAuth na Web API. Documentar essa limitação e oferecer `LocalMusicService` completo assegura comportamento previsível e testável sem depender de credenciais externas na nuvem.
