# Roadmap de Implementação, Dependências e Limitações Técnicas

## 1. Estratégia de Entrega em Etapas

O desenvolvimento do Panda é dividido em três etapas incrementais, priorizando um fluxo ponta a ponta funcional antes da expansão de recursos e da interface gráfica completa:

### Etapa 1 — Planejamento, Núcleo Modular e Pipeline Ponta a Ponta
- **Documentação**: arquitetura, roadmap, decisões técnicas e guia de extensão de funções.
- **Infraestrutura e persistência**: configuração (`PandaConfig` + recarga dinâmica), logging rotativo e banco SQLite com migrações idempotentes (`settings`, `registered_apps`, `favorite_sites`, `routines`, `command_history`).
- **Registro e segurança**: `FunctionRegistry`, decorador `@panda_action`, `ConfirmationGate` com TTL e guards de URL/caminhos/interpretadores/processos.
- **Adaptadores de voz e IA**:
  - Captura de áudio (`SoundDeviceCapture`, `QtAudioCapture`, `WavBufferCapture`).
  - STT (`FasterWhisperSTT` com carregamento lazy + `MockSTTEngine`).
  - IA local (`OllamaInterpreter` via `/api/chat` com tool calling e fallback JSON estruturado).
  - TTS (`PiperTTSEngine` com fallback para `WindowsSapiTTSEngine` e `NullTTSEngine`).
- **Orquestrador e CLI**: `PandaOrchestrator`, `ContextWindow`, `core_actions` (`get_datetime`, `get_assistant_info`) e CLI (`--text`, `--voice`, `--gui`).
- **Critério de conclusão**: fluxo completo `captura -> STT -> Ollama -> validação/confirmação -> execução -> histórico -> TTS` testado em `pytest`.

### Etapa 2 — Ações Determinísticas Windows e Rotinas
- **Aplicativos (`apps.py` + `app_discovery.py`)**: descoberta automática via Registro (`Uninstall` / `App Paths`) e atalhos `.lnk` do Menu Iniciar, cadastro manual, múltiplos apelidos, abertura (`shell=False`) e fechamento seguro (`WM_CLOSE` por padrão, `force=True` apenas com confirmação e bloqueio de processos protegidos).
- **Internet (`internet.py`)**: favoritos no SQLite, busca na web parametrizada (`google`, `duckduckgo`, `bing`, `youtube`) e uso do navegador padrão.
- **Áudio e mídia (`audio_media.py` + `audio_backend.py` + `music_service.py`)**: controle de volume master e por aplicativo (Core Audio COM via `pycaw` ou fallback `ctypes`), teclas de mídia (`VK_MEDIA_*`), reprodução local (`mutagen` + `pygame.mixer`) e integração com Spotify Desktop (`Spotify.exe` / URIs `spotify:`), respeitando `default_music_service`.
- **Janelas e múltiplos monitores (`windows.py` + `window_manager.py`)**: minimizar, maximizar, restaurar, alternar foco e mover janelas entre monitores preservando estado maximizado, excluindo a própria janela/PID do Panda quando `app_name=None`.
- **Sistema (`system.py`)**: bloqueio de sessão, suspensão (`SetSuspendState`), desligamento/reinício com confirmação obrigatória, abertura segura de arquivos/pastas e diagnóstico via `psutil`.
- **Rotinas (`routines.py`)**: cadastro, correspondência por frases-gatilho naturais e execução sequencial via `follow_up_calls` sob o `ConfirmationGate`.

### Etapa 3 — Interface Gráfica PySide6, Bandeja e Atalho Global
- **7 telas obrigatórias**: Status do Assistente, Aplicativos Cadastrados, Sites e Atalhos, Editor de Rotinas, Histórico de Comandos, Configurações de Voz e IA, e Preferências Padrão.
- **Segundo plano**: `QSystemTrayIcon` com menu de contexto (`Abrir Panda`, `Ouvir Comando`, `Alternar Silencioso`, `Sair`) e `quitOnLastWindowClosed=False`.
- **Atalho global**: `RegisterHotKey` + `UnregisterHotKey` com filtro nativo `WM_HOTKEY`, tratamento gracioso de conflitos e re-registro dinâmico ao salvar configurações.
- **Execução assíncrona**: `PipelineWorker` em `QThread` dedicada e testes headless (`QT_QPA_PLATFORM=offscreen`).

### Evoluções Futuras (Pós-Etapa 3)
- **Palavra de ativação por voz (Wake-Word)**: detecção local contínua de baixo consumo (ex.: `"Ei Panda"`) antes de acionar a captura completa para o Whisper, com modo opt-in para controle de microfone.
- **Integração Spotify Web API (OAuth2 PKCE)**: para seleção direta de faixa específica, controle de fila e reprodução sem depender de heurísticas do cliente desktop.
- **Empacotamento distribuível**: instalador Windows (PyInstaller/Inno Setup) com download assistido de modelo Piper pt-BR.

---

## 2. Dependências Técnicas e Estratégia de Degradação Graciosa

| Componente | Dependência Primária | Fallback / Degradação | Comportamento quando Ausente |
|---|---|---|---|
| **Núcleo & GUI** | `pydantic`, `httpx`, `psutil`, `pywin32`, `PySide6`, `mutagen`, `pygame` | — | Obrigatórias para execução padrão. |
| **Captura de Áudio** | `sounddevice` + `numpy` (`[voice]`) | `QtAudioCapture` (`PySide6.QtMultimedia`) | Se nenhum dispositivo de entrada estiver disponível, retorna erro claro na camada de áudio. |
| **STT** | `faster-whisper` (`[voice]`) | `MockSTTEngine` apenas em testes | Em produção, lança `STTUnavailableError` explícito orientando a instalação; nunca simula transcrição. |
| **IA Local** | Servidor **Ollama** (`127.0.0.1:11434`) | Fallback de parsing JSON no próprio cliente | Se o serviço estiver inacessível, retorna `InterpretationError(code="ollama_unavailable")` sem travar a UI. |
| **TTS** | `piper` CLI / `piper-tts` + modelo `.onnx` | `WindowsSapiTTSEngine` (`SAPI.SpVoice`) -> `NullTTSEngine` | Degrada para voz nativa do Windows ou modo texto silencioso sem impedir a execução de comandos. |
| **Áudio Windows** | `pycaw` + `comtypes` (`[audio]`) | `CtypesCoreAudioBackend` nativo | Funciona mesmo sem `pycaw` instalado usando interfaces COM via `ctypes`. |

---

## 3. Limitações Técnicas Reais Documentadas

1. **Spotify Desktop sem OAuth Web API**: a abertura de músicas via cliente desktop utiliza o executável `Spotify.exe` e o protocolo URI (`spotify:search:<consulta>` / `spotify:track:<id>`), somado ao envio de comandos de mídia quando apropriado. Sem autenticação OAuth na Spotify Web API, não é garantida a reprodução automática imediata da primeira faixa da busca em todas as versões do cliente Spotify Desktop; essa limitação é declarada abertamente, enquanto a biblioteca local (`LocalMusicService`) oferece busca por metadados (`mutagen`) e reprodução imediata garantida.
2. **Ciclo de vida da reprodução local em CLI one-shot**: quando acionado por `python -m panda --text "..."`, o processo Python encerra após responder o comando, interrompendo o mixer `pygame` em memória; a reprodução contínua em segundo plano é mantida nas sessões GUI/bandeja ou interativas.
3. **SAPI em ambientes restritos/sandbox**: em sessões sem áudio ou com políticas restritas de COM, `SAPI.SpVoice` pode falhar ao enumerar vozes (`com_error`); o adaptador captura o erro e degrada com segurança para `NullTTSEngine`.
4. **Disponibilidade de modelos locais**: Ollama e Faster-Whisper exigem o download prévio dos respectivos pesos de modelo em disco (ou cache local) para inferência offline real.
5. **Conflito de atalho global**: se outro aplicativo no Windows já tiver registrado a mesma combinação (ex.: `Ctrl+Alt+Space`), `RegisterHotKey` falhará para aquela combinação; o Panda preserva a inicialização e exibe aviso na interface para o usuário escolher outro atalho.
