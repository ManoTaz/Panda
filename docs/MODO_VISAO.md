# Modo Visão do Panda

Na tela **Status do Assistente**, abra **Visão** ou faça um pedido por voz ou texto.
Para análise visual e tradução, configure um modelo local com visão, como
`gemma4:12b`, no Ollama. A extração direta usa o OCR do Windows quando disponível.

| Pedido | O que acontece |
| --- | --- |
| “Analise minha tela” | Escolha um monitor e confirme a captura. |
| “Me explica esse erro” | Confira a janela sugerida ou escolha outra. |
| “Me explica esse gráfico” | Escolha o monitor e arraste sobre a região desejada. |
| “Traduza a seleção” | O Panda usa o texto reconhecido ou envia o recorte ao modelo local. |
| “Copie o texto da seleção” | A transcrição vai para a área de transferência do Windows. |
| “Analise um arquivo de imagem” | Selecione um PNG, JPEG, BMP ou WebP de até 32 megapixels. |
| “Compare duas imagens” | Selecione dois arquivos, dois recortes ou um de cada. |

Quando o conteúdo da tela estiver denso ou ilegível, o Panda pode solicitar
um novo recorte uma vez. A pergunta original é mantida. Se uma janela protegida
ou acelerada falhar, escolha manualmente a área que deseja compartilhar.
Use **Esc** para sair da seleção. Durante a análise, com o Panda em foco,
**Esc** descarta a resposta. Uma solicitação já enviada ao Ollama pode terminar
em segundo plano antes de o assistente voltar a ficar disponível.

No **Modo Conversa**, experimente “Explique isso” ou “Como resolvo isso?” logo
depois da análise. O Panda usa até 5.000 caracteres da última resposta visual.
Para consultar novamente os pixels, peça uma nova análise.

## Privacidade e limites

- A seleção é iniciada por pedidos reconhecidos localmente. A imagem e o texto
  extraído ficam fora do interpretador de comandos e do histórico de ações.
- O Panda não salva as imagens do Modo Visão no cofre. O comando separado
  “Tire um print da tela” continua exigindo confirmação e salva em Capturas.
- A resposta aparece na interface e pode ser falada em voz alta. Para conteúdo
  sensível, ative o modo silencioso e selecione somente a área necessária.
  Ao pedir uma cópia, considere as configurações de histórico e sincronização
  da área de transferência do Windows.
- O OCR usa uma estimativa de legibilidade. Confira números e códigos antes
  de reutilizá-los. O modelo pode interpretar incorretamente detalhes pequenos.
- O comando `Panda.exe --vision-self-test` testa o menu e o OCR com uma imagem
  sintética sem acessar o cofre. O código de saída 0 indica sucesso, 2 indica
  um problema nas opções do menu e 3 indica falha na leitura do texto de teste.
