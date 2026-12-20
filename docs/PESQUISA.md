# Pesquisa com SearXNG

Use “Panda, pesquise sobre o telescópio James Webb” ou “Panda, pesquise notícias
sobre ciência”. A Panda consulta o SearXNG em português e usa a categoria de
notícias quando o pedido contém “notícia” ou “notícias”. A resposta usa títulos,
datas e trechos de até cinco resultados. Os links estão na tela Status.
Confira a publicação original para verificar datas e detalhes.

Para abrir a busca diretamente, diga “Pesquise astronomia no meu navegador”.
Também funciona “Pesquise no navegador sobre astronomia”. Sem essa indicação,
a busca fica na Panda, mesmo se você disser “no Google”. Se disser apenas
“Pesquisa pra mim”, a Panda pergunta qual é o assunto antes de consultar a web.

## Pesquisa aprofundada

Selecione um modelo **local do Ollama**. Para comparar artigos, diga ou digite
“Panda, pesquise a fundo sobre energia solar residencial”. Também funcionam
“Faça uma pesquisa profunda sobre energia solar”, “Pesquise profundamente
sobre energia solar” e “Compare as fontes sobre energia solar”. Omita
“no navegador” para que a Panda faça a análise.

Se já escolheu as fontes, cole **até três links públicos** no comando de texto.
Por exemplo, substitua os endereços em
`Compare https://exemplo.org/artigo e https://exemplo.net/estudo quanto aos custos`.
Para uma página, use `Resuma https://exemplo.org/artigo`. Esses comandos acessam
os sites diretamente, sem enviar o assunto ao SearXNG. Use URLs completas HTTP
ou HTTPS, sem parâmetros, credenciais ou dados privados. O pedido pode ter até
350 caracteres, descontados os links.

Na busca por assunto, a Panda procura até três páginas distintas entre os cinco
primeiros resultados úteis, dando preferência a sites diferentes. A análise pode demorar mais em
artigos longos. Confira os links em **Status** para verificar os dados citados.

- A leitura direta aceita HTML e texto simples de até 3 MB por página. PDFs e
  páginas que dependem de scripts ou login podem exigir a seleção manual da tela.
- A Panda analisa até 60 mil caracteres de texto por página e avisa quando
  trunca o texto. Ela descarta conteúdo duplicado. Se só conseguir ler uma
  fonte, faz um resumo individual.
- Se a leitura direta falhar na busca por assunto, a Panda pode usar apenas
  os trechos do buscador e avisar na resposta. Para links enviados diretamente,
  se não aparecer uma oferta de abertura, abra a página e use o **Modo Visão**
  para selecionar o trecho.

### Como incluir uma página bloqueada

Quando a Panda detectar um bloqueio, ela pode mostrar um resumo parcial e
oferecer a abertura da primeira página bloqueada. Confirme a abertura e, quando
o texto estiver visível, siga os passos 3 e 4 abaixo. Se já houver um resumo,
a Panda compara o trecho selecionado com ele. Selecione apenas a área relevante,
sem informações pessoais. A leitura por OCR cobre somente o recorte visível.

## Quando a busca falha

1. Em caso de bloqueio, indisponibilidade ou ausência de resultados úteis, a
   Panda pergunta se pode refazer a consulta pelo navegador padrão do Windows.
   Ela mostra o termo e o buscador antes de abrir. Usa Google, Bing ou DuckDuckGo
   conforme as preferências. Se a preferência for YouTube, usa Google.
2. Confirme ou recuse. Se confirmar, resolva a verificação no navegador.
   A Panda não controla o navegador nem tenta resolver o CAPTCHA.
3. Em até cinco minutos, diga “Panda, pode ler” ou clique em **Ler resultados**.
   Se a escuta contínua estiver desligada, use o botão ou o atalho de voz.
4. Selecione o monitor e arraste sobre os resultados. O OCR local tenta ler
   a seleção. Se a leitura for insuficiente, o modelo local recebe o recorte.
   Use Esc para cancelar.

Essa leitura vale apenas para o conteúdo selecionado. Desbloquear a pesquisa
no navegador não transfere cookies nem libera futuras buscas no servidor.

## Instalação opcional do serviço local

A instalação de desenvolvimento para Windows usa Python 3.11, Git e PowerShell 7.
Execute uma vez em um computador sem a instância local instalada.

~~~powershell
.\packaging\install_searxng.ps1
~~~

O instalador baixa uma revisão fixa do [SearXNG](https://github.com/searxng/searxng)
e prepara um ambiente separado em %LOCALAPPDATA%\Panda\SearXNG. Há uma adaptação
para Windows no diagnóstico de conexão do Valkey. A Panda inicia o Waitress sob
demanda em http://127.0.0.1:18081 e o serviço permanece ativo na sessão.
O executável também aceita --searxng-self-test para testar uma consulta pública
sobre a documentação do Python sem acessar o cofre.

Em **Preferências**, é possível informar outra instância do SearXNG com
[JSON habilitado](https://docs.searxng.org/dev/search_api.html).
Mesmo com o servidor local, as consultas são encaminhadas a buscadores externos.
Não inclua credenciais ou informações privadas. O filtro de dados sensíveis
é heurístico e não substitui a revisão do termo.
