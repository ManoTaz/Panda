# Panda — diagnóstico inicial

## Ambiente e testes

Python 3.11.0 da .venv. O pip check não detectou conflitos. Com QT_QPA_PLATFORM=offscreen e PANDA_DATA_DIR temporário, a execução de python -m pytest -q --durations=5 passou em 157 testes em 2,58 s.

A primeira execução instrumentada parou de avançar após 43 testes. Outra tentativa encontrou erro de permissão ao salvar dados de cobertura. Com coverage em memória e exclusão de cli_gui_bootstrap, 156 testes passaram. Cobertura de instruções de 73% no pacote, 71% no orquestrador, 77% no cliente Ollama e 88% em registry/security.py. O teste de inicialização passou na suíte normal.

## Prioridade 1 — confirmações e rotinas

Riscos identificados por leitura do código. Reproduzir em testes com ações simuladas antes de alterar o fluxo.

1. Enviar token antigo durante uma nova confirmação. Em core/orchestrator.py:738 e registry/security.py:211, a resposta pode indicar estado ocioso enquanto a confirmação continua válida para um “sim”. Exigir coerência entre estado apresentado e ação pendente.
2. Cancelar após expiração. Em core/orchestrator.py:851 e registry/security.py:194, verificar se o histórico é encerrado e os metadados liberados.
3. Usar chaves de contexto diferentes antes e depois de uma pausa. Em core/orchestrator.py:922 e 974, a retomada recria o acumulador. Verificar se ambas as chaves chegam ao contexto final.

## Prioridade 2 — desempenho e experiência de voz

Após aquecimento, 100 consultas internas com SQLite temporário e Ollama simulado tiveram mediana de 4,20 ms, p95 de 4,79 ms e CPU média de 4,02 ms por comando. Memória residente de 47,61 a 48,72 MiB. A amostra não permite concluir se há vazamento.

Gerar esquemas de 30 ações levou 3,24 ms por chamada. Reutilizá-los experimentalmente reduziu a mediana do comando para 0,80 ms. Avaliar cache invalidado por mudanças no registro (registry/registry.py:109). Construir e fechar o cliente HTTP sem requisição levou 72 ms na primeira vez e cerca de 4,3 ms nas seguintes (ai/ollama_client.py:107).

O Ollama local com qwen2.5:7b distinguiu hora com e sem segundos e respondeu à pergunta de identidade, com apenas ações básicas disponíveis e sem execução. A amostra não determina a precisão com o catálogo completo. get_datetime inclui data mesmo em pedidos só de hora (actions/core_actions.py). Faster-Whisper e Piper instalados, Kokoro ausente na .venv.

Medir separadamente captura, transcrição, inferência e tempo até o primeiro áudio, a frio e após aquecimento. Avaliar pronúncia de horários e naturalidade por escuta. Incluir comandos ambíguos e rotinas no teste com as 30 ações.

## Entrega e rastreabilidade

Git não reconheceu a pasta como repositório. Confirmar a origem do histórico antes de iniciar um repositório. Há um executável intermediário em build/Panda, mas falta Panda.exe em dist/Panda. Validar o empacotamento antes de distribuir. Atualizar README.md e docs/ARCHITECTURE.md para incluir Kokoro, ativação por voz e avatar.
