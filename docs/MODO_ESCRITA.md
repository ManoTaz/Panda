# Modo Escrita

## Conferir o resultado

Selecione o trecho no editor e diga “Panda, deixa isso mais profissional” ou “Panda, deixe isso mais profissional”. Para ajustar a prévia, diga “Mais curto” ou “Pode deixar mais formal?”. A Panda só substitui a seleção depois da confirmação.

O painel distingue uma solicitação em espera, uma execução sem verificação independente, um resultado verificado e uma falha. Em campos EDIT nativos compatíveis do Windows, a Panda compara o conteúdo anterior e posterior à escrita em memória. No Ruby, o envio de Ctrl+V pode ficar sem verificação independente.

Até dois minutos após o envio, diga “Panda, confira se o texto foi inserido” e recorte apenas o texto enviado, por inteiro. A Panda compara o OCR local da região com uma impressão digital do texto, ignorando maiúsculas e diferenças de espaçamento. Erros de leitura ou palavras extras podem tornar a comparação inconclusiva.

Para procurar um indicador de sucesso, diga “Panda, confere na tela se aparece arquivo salvo” e selecione a área do aviso. Essa conferência confirma apenas a presença da expressão. Nenhum dos dois pedidos repete a ação anterior.

Abra um editor, posicione o cursor e faça o pedido por voz. Mantenha o editor em foco enquanto a Panda prepara a prévia no avatar. A prévia também aparece no painel de status. Não é preciso iniciar uma conversa.

## Criar, ajustar e inserir

1. Diga “Panda, digite um texto sobre amor”.
2. Para mudar a prévia, diga “Deixe ele mais poético” ou “Encurte o texto”.
3. Diga “Sim” para inserir a versão mais recente ou “Descartar” para cancelar. Se o microfone já fechou, chame a Panda de novo antes de a confirmação expirar.

Use **Interromper escrita** durante a geração. Se o destino mudar, a Panda pode cancelar a operação. Mudar a posição do cursor dentro do mesmo campo nem sempre é detectável. Se houver texto selecionado, inserir um novo rascunho pode substituí-lo.

Para digitar literalmente, use “Digite: Eu te amo”. Para uma composição, especifique o formato, como “Redija um e-mail agradecendo pela entrevista” ou “Escreva uma função em Python que calcule a média”.

## Trabalhar com uma seleção

Selecione um trecho no editor e diga “Corrija esse texto”, “Traduza a seleção para inglês”, “Resuma o trecho selecionado” ou “Continue escrevendo”. A Panda lê a seleção com Ctrl+C e confere se ela continua igual antes de substituir. O limite da geração e do texto de entrada é de 16 mil caracteres cada.

Inclua o idioma de destino ao traduzir um trecho do editor. A frase “Traduza a seleção” continua reservada ao recorte de tela do Modo Visão.

## Escrever com pesquisa

Experimente “Pesquise sobre a história da inteligência artificial e escreva uma introdução de cinco parágrafos nesse documento”. O tema vai ao SearXNG. A Panda usa a síntese das fontes como referência e mostra os links no painel. Confira dados e referências antes de aprovar.

## Privacidade e compatibilidade

A composição usa o Ollama local, sem ferramentas de execução no gerador. Os rascunhos e seleções ficam fora do histórico de comandos da Panda. A criação tem limite de 180 segundos e a edição, de 120 segundos. A pesquisa pode levar tempo adicional.

Para textos curtos de uma linha, a Panda simula digitação. Para os demais e para campos Flutter identificados, como o do Ruby, usa Ctrl+V com os códigos físicos das teclas e tenta restaurar a área de transferência. A mensagem “Enviei o texto ao editor” indica que o Windows aceitou a entrada. Confira se o editor aplicou a alteração. Formatos incompatíveis podem impedir a colagem. O aplicativo de destino e gerenciadores da área de transferência podem reter conteúdo. A Panda não pressiona Enter para enviar mensagens.

Use um editor comum. A Panda recusa terminais e campos de senha identificados, mas componentes embutidos e páginas web nem sempre expõem o tipo do campo. Evite dados confidenciais e confira o destino indicado na confirmação.
