# Panda — Assistente de Voz Desktop para Windows (pt-BR)

O **Panda** é um assistente de voz desktop em português brasileiro para **Windows 10/11**, projetado com foco em privacidade, execução local, baixa latência e confiabilidade.

A arquitetura separa estritamente:
- **Interpretação por IA local (Ollama)** — identifica intenções, preenche argumentos, usa preferências e contexto recente, e solicita esclarecimentos quando há ambiguidade.
- **Execução determinística em Python** — valida todos os parâmetros via Pydantic e executa funções explícitas usando APIs nativas do Windows, sem acesso irrestrito da IA ao shell e sem automação visual frágil quando existe API nativa.

## Principais Recursos

- **Pipeline ponta a ponta modular**: captura de áudio → transcrição local (Faster-Whisper) → interpretação local (Ollama com tool calling e fallback JSON) → validação e confirmação de segurança → execução determinística → persistência em SQLite → resposta falada (Piper / SAPI / modo silencioso).
- **Ações nativas no Windows**: aplicativos (com descoberta no Registro/Menu Iniciar e apelidos), sites e buscas na web, volume geral e por aplicativo (Core Audio COM), mídia e música (arquivos locais via `mutagen` + `pygame`, além de integração com Spotify Desktop), gerenciamento de janelas e múltiplos monitores, ações de sistema e rotinas multi-ação.
- **Interface gráfica moderna em PySide6**: 7 telas integradas, execução em segundo plano pela bandeja do sistema (`QSystemTrayIcon`) e ativação por atalho global Win32 (`RegisterHotKey`).
- **Extensível por design**: novas funções podem ser registradas via `@panda_action` / `FunctionRegistry` sem alterar `core/` ou `ai/`.

## Requisitos

- Windows 10 ou Windows 11 (64-bit)
- Python **3.11+**
- Dependências base: `pydantic`, `httpx`, `psutil`, `pywin32`, `PySide6`, `mutagen`, `pygame`
- Opcionais recomendados para voz e áudio completo:
  - **Ollama** instalado e em execução local (ex.: `http://127.0.0.1:11434`, modelo como `qwen2.5:7b`)
  - Extra `voice`: `faster-whisper`, `sounddevice`, `numpy`, `piper-tts`
  - Extra `audio`: `pycaw`, `comtypes` (o Panda também conta com fallback nativo em `ctypes` Core Audio COM)

## Instalação

```powershell
# Instalação padrão (base)
python -m pip install -e .

# Instalação completa com voz, áudio e ferramentas de desenvolvimento
python -m pip install -e ".[all]"

# Instalação editável offline (quando as dependências já estão no ambiente)
python -m pip install --no-build-isolation --no-deps -e .
```

## Execução

```powershell
# Comando único em modo texto
python -m panda --text "Que horas são?"

# Sessão por voz (microfone -> STT -> IA -> execução -> TTS)
python -m panda --voice

# Interface gráfica com bandeja do sistema e atalho global
python -m panda --gui
```

### Tempo de resposta por voz

Em **Voz e IA**, ajuste **Silêncio para encerrar a fala**. O padrão passou de 1,5 s para 1 s. Aumente para 1,5 s se o Panda cortar comandos com pausas. Valores já salvos têm prioridade sobre o padrão.

Ao iniciar uma captura, o Panda tenta carregar o modelo Whisper local em paralelo. Se o modelo estiver ausente, a transcrição segue o fluxo normal de carregamento. O aquecimento não inicia downloads.

### Pasta privada

Na primeira abertura com `python -m panda --gui`, escolha uma pasta exclusiva fora do projeto e de repositórios Git. Cancelar encerra a abertura. O Panda lembra o caminho no Registro do Windows. Para trocar, use `python -m panda --choose-data-dir` ou `Panda.exe --choose-data-dir`. A troca não move nem apaga dados antigos.

Na linha de comando, `--data-dir` tem precedência sobre `PANDA_DATA_DIR` e a pasta lembrada. Sem escolha anterior, informe a pasta ao executar comandos de texto ou voz. Exemplo em PowerShell, `$env:PANDA_DATA_DIR = "$env:LOCALAPPDATA\PandaPrivado"`.

A pasta contém o banco com histórico e preferências, logs, tokens do Spotify em JSON sem criptografia e arquivos WAV temporários do Piper e Kokoro. Restrinja o acesso à sua conta e evite pastas compartilhadas. Dados antigos em `%LOCALAPPDATA%\Panda` permanecem lá. Ollama e Spotify administram seus próprios dados.

## Testes Automatizados

```powershell
python -m pytest -q
```

Os testes unitários e integrados E2E utilizam mocks/fixtures determinísticos para hardware de áudio, STT, Ollama e TTS quando esses serviços não estão disponíveis no ambiente.

## Documentação

- [Arquitetura do Sistema](docs/ARCHITECTURE.md)
- [Roadmap e Limitações Técnicas](docs/ROADMAP.md)
- [Decisões Técnicas](docs/TECHNICAL_DECISIONS.md)
- [Guia de Extensão de Funções](docs/EXTENDING_FUNCTIONS.md)
