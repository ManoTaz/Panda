"""Layer 2 semantic contextual resolver backed by the local Ollama model.

Strictly tool-free: receives only compact user-derived WorkingMemory metadata
and stored research query labels (never untrusted web/OCR answer prose).
Every returned evidence_id is validated against active ResearchMemory IDs.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.reasoning_runtime import measure
from panda.research_memory import ResearchItem
from panda.working_memory import WorkingMemory

SemanticIntent = Literal[
    "search",
    "compare",
    "answer",
    "clarify",
    "resume_topic",
    "independent",
    "none",
]

_SYSTEM_PROMPT = (
    "Classifique a intenção e resolva referências contextuais do pedido do usuário em pt-BR "
    "usando apenas a memória fornecida. Retorne APENAS JSON seguindo o schema.\n"
    "- intent='search': quando o usuário pede dados novos (ex.: 'E as do Nintendo Switch?' após pesquisar "
    "especificações de PS5 -> resolved_request='especificações técnicas do Nintendo Switch', requires_new_research=true).\n"
    "- intent='compare': quando o usuário compara duas ou mais pesquisas em stored_researches "
    "(inclua todos os evidence_ids relevantes, mesmo após outros assuntos).\n"
    "- intent='answer': quando a pergunta é respondida por uma pesquisa já armazenada (inclua evidence_ids).\n"
    "- intent='resume_topic': quando o usuário volta a uma entidade ou pesquisa anterior (inclua evidence_ids).\n"
    "- intent='clarify': apenas se for realmente impossível saber a que o usuário se refere.\n"
    "- intent='independent': comando independente de PC (volume, app, hora, etc.).\n"
    "- intent='none': quando não houver dependência contextual.\n"
    "Quando houver pending_clarification, interprete pedido_atual como a resposta do usuário a essa pergunta "
    "e combine objective + resposta em resolved_request com intent='search' (ou o intent pendente) e "
    "requires_clarification=false."
)

_OLLAMA_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": ["search", "compare", "answer", "resume_topic", "clarify", "independent", "none"],
        },
        "resolved_request": {"type": "string"},
        "entities": {"type": "array", "items": {"type": "string"}},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "requires_new_research": {"type": "boolean"},
        "requires_clarification": {"type": "boolean"},
        "clarification_question": {"type": "string"},
        "clarification_options": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "intent",
        "resolved_request",
        "entities",
        "evidence_ids",
        "requires_new_research",
        "requires_clarification",
    ],
}

_PREFIX_RE = re.compile(r"^(?:(?:ei|ok) )?panda[ ,]+", re.I)

_INDEPENDENT_CMD_RE = re.compile(
    r"^(?:(?:pode |poderia )?(?:abr\w+|fech\w+|aument\w+|diminu\w+|mut\w+|desmut\w+|"
    r"paus\w+|toc[ae]|toque|par[ae]|reinici\w+|deslig\w+|bloquei\w+|tir[ae]r? (?:um )?print|"
    r"salv[ae]r?|guard[ae]r?|anot[ae]r?|digit\w+|escrev\w+|cliq\w+|clic\w+|apag\w+|"
    r"envi\w+|execut\w+|copi\w+|col[ae]r?|pression\w+|apert\w+|cri[ae]r? (?:um )?(?:lembrete|timer|alarme)|"
    r"coloc[ae] (?:um )?(?:timer|alarme)|defin[ae] (?:um )?(?:timer|alarme)|"
    r"que horas? s[aã]o|qual (?:e )?a hora|qual (?:e )?o dia|previs[aã]o do tempo|clima (?:em|de|hoje)))\b",
    re.I,
)

_SENSITIVE_RE = re.compile(
    r"(?:\b[a-z]:[\\/]|\\\\|[\w.+-]+@[\w.-]+|https?://\S+\?|"
    r"\b(?:senha|password|api[_ -]?key|token|cpf|bearer|chave privada)\b|"
    r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b)",
    re.I,
)

_CONTEXT_CUE_RE = re.compile(
    r"(?:^e\s+(?:o|a|os|as|do|da|dos|das|no|na|quanto|sobre|ele|ela|esse|essa|isso|mesmo|tambem)\b|"
    r"\b(?:outr[oa]s?|aquel[ea]s?|dess[ea]s?|ness[ea]s?|est[ea]s?|ess[ea]s?|del[ea]s?|"
    r"amb[oa]s|dois|duas|primeir[oa]|segund[oa]|terceir[oa]|ultim[oa]|penultim[oa]|"
    r"anterior(?:es|mente)?|antes d[eo]|voltando|retomando|falando|mencion\w+|pesquisamos|"
    r"compar\w*|diferenc\w*|mais potent\w*|melhor|pior|barat\w*|car[oa]s?|mais em conta|"
    r"custo[- ]?beneficio|compensa|vale(?: mais)?(?: a pena)?|opiniao|recomenda|prefere|"
    r"voce acha|escolh\w*|indica|sugere|mesma pesquisa|tambem|igualmente|"
    r"o que (?:ele|ela|eles|elas)|qual deles|qual delas|quais deles|quais delas|"
    r"entre (?:ess[ea]s|el[ea]s|os dois|as duas)|para mim|de cima|de baixo|"
    r"especificacoes|ficha tecnica|preco|valor|custo|detalhes|resumo|fontes)\b)",
    re.I,
)


def _fold(text: str) -> str:
    lowered = unicodedata.normalize("NFD", " ".join(text.split()).casefold())
    return "".join(ch for ch in lowered if not unicodedata.combining(ch))


class SemanticResolution(BaseModel):
    intent: SemanticIntent
    resolved_request: str = Field(default="", max_length=350)
    entities: list[str] = Field(default_factory=list, max_length=6)
    evidence_ids: list[str] = Field(default_factory=list, max_length=5)
    requires_new_research: bool = False
    requires_clarification: bool = False
    clarification_question: str = Field(default="", max_length=240)
    clarification_options: list[str] = Field(default_factory=list, max_length=4)
    topic: str = Field(default="", max_length=120)
    objective: str = Field(default="", max_length=160)
    attributes: list[str] = Field(default_factory=list, max_length=8)
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


def needs_semantic_resolution(text: str, memory: WorkingMemory) -> bool:
    """Fast local gate to avoid invoking Ollama on independent commands."""
    if not memory.has_context():
        return False
    cleaned = _PREFIX_RE.sub("", " ".join(text.split())).strip(" ?!.,;")
    if not cleaned or len(cleaned) > 350 or _SENSITIVE_RE.search(cleaned):
        return False
    folded = _fold(cleaned)
    if memory.peek_clarification() is not None:
        return True
    if _INDEPENDENT_CMD_RE.match(folded):
        return False
    if _CONTEXT_CUE_RE.search(folded):
        return True
    # Check if the user mentions any known entity or alias.
    if memory.entities:
        for rec in memory.entities:
            candidates = (rec.name, *rec.aliases)
            if any(_fold(c) and _fold(c) in folded for c in candidates):
                return True
    # Very short elliptical fragments while context is active (e.g. "As especificações", "E o Xbox?").
    if len(folded.split()) <= 4 and not re.match(r"^(?:oi|ola|tudo bem|obrigad\w+|valeu|tchau|ate mais)\b", folded):
        return True
    return False


def validate_resolution(
    raw: SemanticResolution,
    valid_ids: set[str],
    memory: WorkingMemory,
) -> SemanticResolution:
    """Validate all evidence IDs against ResearchMemory and guard against empty answers."""
    filtered_ids: list[str] = []
    for eid in raw.evidence_ids:
        if isinstance(eid, str) and eid in valid_ids and eid not in filtered_ids:
            filtered_ids.append(eid)

    # Backfill valid evidence IDs from mentioned entities if the model omitted them.
    if not filtered_ids and raw.entities and raw.intent in {"compare", "answer", "resume_topic"}:
        filtered_ids = memory.research_ids_for_entities(raw.entities, valid_ids)

    # If comparing two or more known entities, ensure every matched entity's evidence is included.
    if raw.intent == "compare" and raw.entities:
        extra_ids = memory.research_ids_for_entities(raw.entities, valid_ids)
        for eid in extra_ids:
            if eid not in filtered_ids:
                filtered_ids.append(eid)

    intent = raw.intent
    requires_new = raw.requires_new_research
    requires_clarify = raw.requires_clarification
    question = raw.clarification_question.strip()
    options = [opt.strip() for opt in raw.clarification_options if opt.strip()][:4]

    if intent in {"compare", "answer", "resume_topic"} and not requires_new and not filtered_ids:
        intent = "clarify"
        requires_clarify = True
        if not question:
            known = [rec.name for rec in memory.entities if any(rid in valid_ids for rid in rec.research_ids)][:4]
            if known:
                question = f"Sobre qual destas pesquisas você está perguntando: {', '.join(known)}?"
                options = known
            else:
                question = "A qual pesquisa anterior você se refere?"

    if intent == "clarify":
        requires_clarify = True
        if not question:
            question = "Pode esclarecer a qual item ou pesquisa você se refere?"

    if intent == "search":
        requires_new = True
        if not raw.resolved_request.strip():
            intent = "clarify"
            requires_clarify = True
            question = question or "O que exatamente você quer que eu pesquise?"

    return raw.model_copy(
        update={
            "intent": intent,
            "evidence_ids": filtered_ids[:5],
            "requires_new_research": requires_new,
            "requires_clarification": requires_clarify,
            "clarification_question": question[:240],
            "clarification_options": options,
        }
    )


def _post_json(client: httpx.Client, url: str, payload: dict) -> dict:
    response = client.post(url, json=payload)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError("Resposta inválida do Ollama local.")
    return data


def resolve_semantic(
    interpreter: OllamaInterpreter,
    text: str,
    memory: WorkingMemory,
    research_items: tuple[ResearchItem, ...],
    *,
    cancelled: Callable[[], bool] | None = None,
    max_attempts: int = 1,
) -> SemanticResolution | None:
    """Resolve a context-dependent request with the configured local Ollama model."""
    if cancelled and cancelled():
        return None
    if not isinstance(interpreter, OllamaInterpreter) or not interpreter.is_local():
        return None
    cleaned_text = " ".join(text.split())[:350]
    if not cleaned_text or _SENSITIVE_RE.search(cleaned_text):
        return None

    valid_ids = {item.id for item in research_items if item.id}
    if len(research_items) > 10:
        from panda.research_retrieval import select_relevant
        shortlist = select_relevant(
            cleaned_text,
            research_items,
            working_memory=memory,
            max_items=8,
            mode="compare",
        )
        # Always include the latest item as anchor if room permits.
        shortlist_ids = {it.id for it in shortlist}
        for anchor in (research_items[-1], research_items[0]):
            if anchor.id and anchor.id not in shortlist_ids and len(shortlist) < 10:
                shortlist.append(anchor)
                shortlist_ids.add(anchor.id)
        shortlist.sort(key=lambda it: (it.order, it.id))
        research_queries = {item.id: item.query for item in shortlist if item.id}
    else:
        research_queries = {item.id: item.query for item in research_items if item.id}
    context_snapshot = memory.compact_context(
        valid_research_ids=valid_ids,
        research_queries=research_queries,
    )

    try:
        url = httpx.URL(interpreter.base_url)
        model = interpreter.model_for("command").strip()
        if (
            url.scheme not in ("http", "https")
            or url.userinfo
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or url.raw_path != b"/"
            or url.fragment
            or not model
            or "cloud" in model.casefold()
        ):
            return None
        if url.host == "localhost":
            url = url.copy_with(host="127.0.0.1")

        decision = interpreter.decision("command", cleaned_text)
        attempts = max(1, min(int(max_attempts), 2))
        transport = getattr(interpreter, "_transport", None)
        client_kwargs = {
            "timeout": min(interpreter.timeout_s, 20.0),
            "trust_env": False,
            "follow_redirects": False,
        }
        if transport is not None:
            client_kwargs["transport"] = transport

        with httpx.Client(**client_kwargs) as client:
            if cancelled and cancelled():
                return None
            info = _post_json(client, str(url.join("/api/show")), {"model": model})
            caps = info.get("capabilities")
            if (
                info.get("remote_model")
                or info.get("remote_host")
                or not isinstance(caps, list)
                or "completion" not in caps
            ):
                return None

            think = decision.think and "thinking" in caps
            reason = decision.reason if think == decision.think else "modelo sem suporte a raciocínio"
            user_payload: dict[str, object] = {
                "pedido_atual": cleaned_text,
                "memoria_de_trabalho": context_snapshot,
            }
            if "pending_clarification" in context_snapshot:
                user_payload["instrucao_esclarecimento"] = (
                    "O campo `pedido_atual` é a RESPOSTA do usuário à pergunta em `pending_clarification`. "
                    "Resolva a intenção pendente combinando `objective` com a escolha feita pelo usuário "
                    "e defina `requires_clarification=false`."
                )
            user_content = json.dumps(user_payload, ensure_ascii=False)
            payload = {
                "model": model,
                "stream": False,
                "think": think,
                "keep_alive": interpreter._serialized_keep_alive(),
                "format": _OLLAMA_SCHEMA,
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                "options": {
                    **interpreter._build_options(),
                    "temperature": 0,
                    "num_predict": 512 + (1024 if think else 0),
                },
            }

            for _ in range(attempts):
                if cancelled and cancelled():
                    return None
                with measure("semantic_resolve", payload, reason) as counts:
                    result = _post_json(client, str(url.join("/api/chat")), payload)
                    counts.update(result)
                if cancelled and cancelled():
                    return None
                message = result.get("message")
                if (
                    not isinstance(message, dict)
                    or message.get("tool_calls")
                    or result.get("done_reason") == "length"
                    or not isinstance(message.get("content"), str)
                ):
                    continue
                content = message["content"].strip()
                if not content:
                    continue
                try:
                    parsed = SemanticResolution.model_validate_json(content)
                except ValidationError:
                    continue
                return validate_resolution(parsed, valid_ids, memory)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError, TypeError, RuntimeError):
        return None
    return None
