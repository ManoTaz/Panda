# Guia de Extensão — Como Adicionar Novas Funções ao Panda

A arquitetura do Panda foi projetada para permitir a inclusão de novas ações **sem alterar o núcleo (`src/panda/core/`) nem a camada de IA (`src/panda/ai/`)**. Toda função registrada passa automaticamente a:

- ser exportada como ferramenta (*tool*) para o Ollama;
- ter seus argumentos validados pelo Pydantic (com rejeição automática de campos extras);
- respeitar o nível de segurança e o fluxo de confirmação (`ConfirmationGate`);
- registrar histórico de execução no SQLite;
- poder ser usada dentro de rotinas multi-ação.

---

## Passo a Passo

### 1. Defina o modelo de argumentos em Pydantic

Sempre configure `model_config = ConfigDict(extra="forbid")` para impedir que o LLM envie parâmetros inesperados, e adicione `Field(..., description=...)` em português claro para orientar o *tool calling*:

```python
from pydantic import BaseModel, ConfigDict, Field


class CreateNoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, description="Título curto da anotação.")
    content: str = Field(..., min_length=1, description="Texto completo da anotação.")
```

### 2. Implemente o handler determinístico retornando `ActionResult`

O handler recebe a instância já validada do seu `args_model` e retorna `ActionResult`:

```python
from panda.registry import ActionDependencies, ActionResult, SafetyLevel, panda_action


def register_notes_actions(registry, deps: ActionDependencies) -> None:
    @panda_action(
        registry=registry,
        name="create_note",
        description="Cria uma anotação em texto na pasta de dados do Panda.",
        args_model=CreateNoteArgs,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="system",
    )
    def handle_create_note(args: CreateNoteArgs) -> ActionResult:
        notes_dir = deps.config.data_dir / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        safe_title = "".join(c for c in args.title if c.isalnum() or c in ("-", "_", " ")).strip() or "nota"
        target = notes_dir / f"{safe_title}.txt"
        target.write_text(args.content, encoding="utf-8")

        return ActionResult(
            success=True,
            message=f"Anotação '{safe_title}' salva com sucesso.",
            data={"path": str(target)},
            context_updates={"last_note_title": safe_title},
        )
```

Você também pode registrar diretamente sem decorador usando `registry.register(...)`:

```python
registry.register(
    name="create_note",
    description="Cria uma anotação em texto na pasta de dados do Panda.",
    args_model=CreateNoteArgs,
    handler=handle_create_note,
    safety_level=SafetyLevel.SAFE,
    requires_confirmation=False,
    category="system",
)
```

### 3. Conecte o registro na inicialização das ações

Em `src/panda/actions/domain_registry.py` (ou no módulo de registro correspondente), chame sua função de registro dentro de `register_domain_actions(registry, deps)`:

```python
from panda.actions.notes import register_notes_actions

def register_domain_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    ...
    register_notes_actions(registry, deps)
```

O módulo `src/panda/actions/registration.py` descobre `domain_registry` automaticamente na inicialização do assistente — **nenhuma edição em `core/` ou `ai/` é necessária**.

---

## Regras de Segurança Obrigatórias para Novas Funções

1. **Nomenclatura**: o nome da ação deve seguir `^[a-z][a-z0-9_]*$` (ex.: `create_note`, `set_volume`).
2. **Validação estrita**: utilize `ConfigDict(extra="forbid")` e validadores de `panda.registry.security` sempre que lidar com URLs (`validate_http_url`), caminhos (`validate_safe_open_path`), executáveis (`validate_executable_path`) ou processos (`is_protected_system_process`).
3. **Sem shell livre**: nunca use `shell=True`, `eval`, `exec` ou strings de comando montadas dinamicamente.
4. **Classificação de risco (`SafetyLevel`)**:
   - `SafetyLevel.SAFE`: leitura ou consultas sem efeito colateral destrutivo.
   - `SafetyLevel.MODERATE`: alteração de estado reversível (ex.: controle de mídia, fechar app gentilmente com `requires_confirmation=True`).
   - `SafetyLevel.DESTRUCTIVE`: ações irreversíveis ou de alto impacto (desligar, reiniciar, suspender, encerramento forçado) — disparam confirmação automática no `ConfirmationGate`.
5. **Confirmação condicional**: se a confirmação depender de um parâmetro específico, passe `confirmation_predicate=lambda args: ...` ao registrar a ação.
6. **Contexto e ações encadeadas**:
   - Use `ActionResult.context_updates` para atualizar entidades recentes (ex.: `last_app`, `last_site`).
   - Use `ActionResult.follow_up_calls` (lista de `ToolCall`) se sua ação precisar enfileirar outras ações já registradas sob o controle do orquestrador e do `ConfirmationGate`.

---

## Catálogo dinâmico

O orquestrador aplica primeiro as restrições do modelo e do modo de conversa.
Em seguida, `src/panda/ai/tool_catalog.py` seleciona os domínios por expressões
em português e combina as funções para pedidos compostos. Se alguma parte
não for reconhecida ou houver esclarecimento pendente, o modelo recebe o
catálogo permitido completo. Saudações simples dispensam ferramentas, exceto
quando podem acionar rotinas cadastradas.

Adicione o nome da nova função ao domínio correspondente em `_DOMAINS` e
inclua frases de teste em `tests/test_tool_catalog.py`. Funções sem domínio
continuam disponíveis nos pedidos de ação. Quando necessário, ajuste também
as instruções do prompt reduzido em `src/panda/ai/prompts.py`.

Quando o modelo pede `FULL_CATALOG` ou sugere uma função fora da seleção
reduzida, o Panda pode repetir a interpretação uma vez com todas as funções
permitidas. A primeira resposta é descartada antes de executar qualquer ação.
Validação e confirmação continuam a cargo do orquestrador.

### Comparar os catálogos

Com o ambiente do projeto ativo, rode o primeiro comando para medir a cobertura
e o tamanho dos esquemas. O segundo também consulta um modelo local instalado
no Ollama, com pedidos fictícios e sem executar ações.

```powershell
python packaging/benchmark_catalog.py
python packaging/benchmark_catalog.py --model gemma4:12b --rounds 2
```

O teste alterna a ordem das variantes e mede o tempo de interpretação após
aquecer o modelo. Confere a ordem das funções, os esquemas e argumentos
selecionados. Não mede captura de áudio, transcrição, execução ou síntese de voz.

## Checklist de Testes para uma Nova Função

Antes de considerar a nova ação concluída:
- Verifique se `registry.export_ollama_tools()` gera o JSON Schema esperado.
- Teste `registry.validate_call(...)` com argumentos válidos, tipos inválidos e campos extras (deve falhar com `ActionValidationError`).
- Teste o handler isoladamente com mocks para APIs do Windows, verificando `ActionResult.success`, `message` em pt-BR e `error_code` em falhas.
- Se for `DESTRUCTIVE` ou `requires_confirmation=True`, teste o fluxo de aprovação e cancelamento via `PandaOrchestrator`.
