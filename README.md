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
  - **Ollama** instalado e em execução local (ex.: `http://127.0.0.1:11434`, modelo padrão `gemma4:12b`)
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

### Avatar flutuante

Arraste o Panda para reposicioná-lo. Um clique inicia a escuta, dois cliques abrem o painel e o botão direito mostra o menu. O rosto e o símbolo indicam se ele está pronto, ouvindo, transcrevendo, pensando, aguardando confirmação ou esclarecimento, executando uma ação ou falando.

Os balões acompanham o avatar e respeitam a área útil do monitor. Passe o mouse sobre a resposta para pausar o fechamento automático. Role para ler mensagens longas, selecione trechos ou use o ícone de copiar para obter o texto completo. As confirmações mantêm os botões fora da área de rolagem.

### Modo Conversa

Na janela do Panda, use **Iniciar conversa** ou **Ctrl+Shift+C**. O menu do avatar também oferece essa opção. Com a escuta contínua habilitada, diga “Panda, ativa o modo conversa”. Pelo botão de voz, basta dizer “Ativar modo conversa”.

O Panda ouve o próximo turno depois de responder. Você pode digitar enquanto ele escuta, usar **Interromper fala** durante a resposta e dizer “Pode descansar”, “Obrigado, Panda” ou “Encerrar conversa” para sair. A ativação por palavra volta ao estado anterior. O atalho de conversa funciona com a janela ativa.

Em **Voz e IA**, escolha um modelo local do Ollama e ajuste as opções de **Conversa contínua**.

- A conversa termina após 60 segundos de inatividade por padrão. O intervalo configurável vai de 10 a 600 segundos.
- A opção **Não salvar a conversa no histórico local** vem ativada. O contexto da sessão fica em memória e é descartado ao sair. Essa opção não apaga capturas solicitadas, alterações feitas por ações, registros técnicos ou registros de outros aplicativos.
- Autorize até 16 pastas locais para listar e localizar arquivos por nome e data. Sem pastas autorizadas essas consultas ficam indisponíveis. A busca percorre até quatro níveis de subpastas, com limites de tempo e quantidade. O Panda consulta metadados, sem abrir o conteúdo dos arquivos. O cofre, links e nomes que indicam credenciais são filtrados. Evite autorizar pastas que contenham informações confidenciais.
- O Panda também localiza executáveis pelo cadastro de aplicativos e processos em execução. Perguntar a localização não inicia o programa.

Experimente “Quanto de RAM está livre?”, “E a memória da placa de vídeo?”, “O que tem na pasta Downloads?” e “Qual arquivo foi modificado por último nessa pasta?”. As respostas podem usar um resumo do modelo local baseado no resultado das consultas.

### Capturas de tela

Diga “Tire um print da tela” e confirme. O Panda salva todos os monitores em uma imagem PNG na subpasta **Capturas** do cofre escolhido na primeira abertura. A imagem permanece no computador, inclusive em conversa temporária. Verifique se há informações sensíveis visíveis antes de confirmar.

### Playlists pessoais do Spotify

Em **Preferências**, use **Conectar Spotify** e autorize a leitura das playlists privadas e colaborativas. Se conectou antes da atualização, repita a autorização. A reprodução pela API requer Premium e um dispositivo disponível.

Diga “Panda, toque minha playlist Rock Nacional no Spotify”. A busca percorre as listas da sua biblioteca e compara o nome sem diferenciar maiúsculas, acentos e pontuação. Para nomes repetidos, cole o link da playlist em um comando de texto. A lista de nomes é consultada no momento do pedido e não é enviada ao modelo.

### Aceleração do Whisper

No Windows com GPU NVIDIA compatível, instale os extras com `python -m pip install -e ".[voice,cuda]"`. O extra `cuda` é separado de `all` para evitar o download das bibliotecas NVIDIA em máquinas que só usam CPU.

Em **Voz e IA**, selecione `auto` em **Dispositivo** e **Precisão** e salve. Esse é o padrão de instalações novas. Escolhas anteriores persistem. No modo automático, o Panda tenta CUDA com float16 e usa CPU int8 se não houver GPU disponível ou se detectar falha de CUDA. A escolha explícita de `cuda` mostra o erro sem trocar de dispositivo. A palavra de ativação segue as mesmas opções, com seu próprio modelo.

Para comparar transcrições, execute `python packaging/benchmark_whisper.py` no ambiente do Panda com o modelo small já armazenado localmente e uma voz SAPI pt-BR instalada. O teste usa seis comandos sintéticos em duas rodadas, ignora caixa, pontuação e acentos e mede a transcrição após aquecimento. Não acessa o microfone nem executa os comandos.

### Tempo de resposta por voz

O **Modelo Whisper (Ativação)** ouve “Panda” e o comando dito na mesma frase. O padrão é `small`. Se já configurou `tiny`, altere esse campo em **Voz e IA**. O modelo principal controla a captura por atalho ou pelo botão de voz.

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
