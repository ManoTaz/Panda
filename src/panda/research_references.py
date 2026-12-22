"""Resolve short Portuguese follow-ups locally, using only the user's queries."""

from dataclasses import dataclass
import re
from typing import Literal
import unicodedata


@dataclass(frozen=True)
class Reference:
    kind: Literal["search", "answer", "clarify"]
    query: str
    indices: tuple[int, ...]


_PREFIX = re.compile(r"^(?:(?:ei |ok )?panda[ ,]+)?(?:por favor[ ,]+)?", re.I)
_EXPLICIT = re.compile(
    r"^(?:pode |poderia )?(?:pesquis[ae]r?|bus(?:ca|que) na internet|procure na internet)"
    r"\s+(?:(?:pra|para) mim )?(?:sobre )?", re.I,
)
_OTHER = re.compile(
    r"\b(?:navegador|browser|youtube|spotify|volume|microfone|tela|imagem|janela|print|"
    r"arquivos?|documentos?|pastas?|meu pc|meu computador|meus?|minhas?|senha|cpf|"
    r"salv[ae]r?|guard[ae]r?|anot[ae]r?|abr\w*|fech\w*|toc[ae]|toque|paus\w*|"
    r"execut\w*|cliq\w*|clic\w*|digit\w*|escrev\w*|apag\w*|envi\w*|pression\w*|"
    r"copi\w*|col[ae]r?|reinici\w*|deslig\w*|lig[au]\w*|selecion\w*|aument\w*|diminu\w*)\b"
)
_ORDINAL = re.compile(r"\b(primeir|segund|terceir|quart|quint|ultim|penultim)[oa]\b")
_POSITIONS = {"primeir": 0, "segund": 1, "terceir": 2, "quart": 3, "quint": 4}
_PRONOUN = re.compile(r"\b(?:del[ae]|disso|isso|sobre el[ae]|esse produto|essa opcao)\b")
_PAIR = re.compile(
    r"(?:(?:qual|quais) (?:dos dois|das duas|deles|delas|entre eles|entre elas)|"
    r"qual (?:compensa|vale mais|e (?:o |a )?(?:melhor|mais barat[oa]|mais car[oa]))|"
    r"(?:compar[ae]|comparar|faca uma comparacao)(?: (?:entre )?(?:os dois|as duas|"
    r"eles|elas|ambos|ambas|as duas pesquisas|os resultados|as pesquisas))?|"
    r"(?:qual (?:e )?a |quais (?:sao )?as )?diferencas?(?: entre (?:eles|elas|os dois|as duas))?)"
    r"(?: (?:e|sao|tem|vale|compensa|se sai|em|para|pra|mais|menos|melhor|"
    r"considerando|levando|custa|fica|voce|recomenda|ganha|devo)\b.*)?"
)
_GROUP = re.compile(
    r"(?:(?:compar[ae]|comparar|resum[ae]) (?:os |as )?|(?:qual|quais) (?:dos|das) )"
    r"(tres|quatro|cinco|todos|todas)(?: os resultados| as pesquisas| pesquisas| resultados)?"
    r"(?: (?:vale|compensa|tem|custa|e|sao)\b.*)?"
)
_DETAILS = re.compile(
    r"(?:me )?(?:(?:da|de|mostra|mostre|fale|fala|quero) (?:mais )?detalhes|"
    r"mais detalhes|fale mais|fala mais|explique melhor|explica melhor|"
    r"resum[ae](?: isso| a pesquisa| os resultados| a ultima pesquisa)?|"
    r"quais (?:sao |foram )?as fontes|(?:mostre|mostra) as fontes|"
    r"quanto (?:custa|custava|custou)|qual (?:e |era )?o (?:preco|valor))"
)
_PRICE = re.compile(
    r"^(?:(?:qual (?:e )?)?(?:o )?(?:pre[çc]o|valor)(?: m[eé]dio)? (?:do |da |de )?|"
    r"quanto custa(?: um| uma| o| a)? )(.+)$", re.I,
)
_LOCATION = re.compile(r" (?:no|na|em|nos|nas) [\wÀ-ÿ-]+(?: [\wÀ-ÿ-]+){0,3}$", re.I)


def _topic(query: str) -> str:
    price = _PRICE.match(query)
    return price[1] if price else query


def resolve(text: str, queries: list[str]) -> Reference | None:
    """Return zero-based references in chronological order, never model text."""
    if not queries or len(text) > 350:
        return None
    raw = _PREFIX.sub("", " ".join(text.split())).strip(" ,!?.")
    if not raw or re.search(r"[:;/\\@]", raw):
        return None
    raw = re.sub(r",? por favor$", "", raw, flags=re.I)
    explicit = _EXPLICIT.match(raw)
    body = unicodedata.normalize("NFC", raw[explicit.end():] if explicit else raw)
    folded = "".join(c for c in unicodedata.normalize("NFD", body.casefold())
                     if not unicodedata.combining(c))
    if _OTHER.search(folded):
        return None
    last = len(queries) - 1
    recent = (last,)
    unclear = Reference("clarify", "A qual pesquisa ou produto você se refere?", ())
    question = re.sub(r"^(?:e )?(?:agora )?(?:pode |poderia )?", "", folded)
    group = _GROUP.fullmatch(question)
    if not explicit and group:
        n = {"tres": 3, "quatro": 4, "cinco": 5}.get(group[1], len(queries))
        if n > len(queries) and last:
            return unclear
        return Reference("answer", raw, tuple(range(max(0, len(queries) - n), len(queries))))
    if not explicit and _PAIR.fullmatch(question):
        return Reference("answer", raw, tuple(range(max(0, last - 1), last + 1)))
    if not explicit and re.fullmatch(
        r"(?:quais (?:sao )?(?:as )?(?:vantagens|desvantagens|especificacoes|caracteristicas|beneficios|riscos|novidades)|"
        r"qual (?:e )?(?:a data de lancamento|o fabricante|a origem|a garantia)|"
        r"quando (?:foi lancad[oa]|saiu|aconteceu|ocorreu)|onde (?:ocorreu|aconteceu)|"
        r"como (?:ele |ela )?funciona|(?:quanto|quando|onde|como|por que|quem|qual|quais) (?:ele|ela) .{1,80})"
        r"(?: (?:dele|dela|disso))?", question
    ):
        return Reference("answer", raw, recent)
    if not explicit and _DETAILS.fullmatch(question):
        return Reference("answer", raw, recent)

    # Only treat an ordinal as a reference when it stands for a prior item.
    # “Pesquise a Segunda Guerra Mundial” is a new, independent topic.
    ordinals = list(_ORDINAL.finditer(folded))
    if ordinals and re.fullmatch(
        r"(?: (?:pesquisa|resultado|produto|opcao|modelo|item|console|da lista|que voce citou))?",
        folded[ordinals[-1].end():],
    ):
        if not re.match(r"^(?:e |qual |quais |quanto |o |a |sobre |compar|me |preco |valor |"
                        r"mostr|detalh|resum|expl|fale |fala )", folded):
            return None
        positions = []
        for ordinal in ordinals:
            pos = _POSITIONS.get(ordinal[1], last if ordinal[1] == "ultim" else last - 1)
            if pos < 0 or pos > last:
                # A single answer can list several products. Only the local
                # summarizer can check that, never pass that answer to search.
                if last == 0 and not explicit:
                    return Reference("answer", raw, recent)
                return unclear
            positions.append(pos)
        if not explicit:
            return Reference("answer", raw, tuple(sorted(set(positions))))
        if len(positions) != 1:
            return unclear
        pos = positions[0]
        topic = _topic(queries[pos])
        new = body[:ordinals[0].start()] + topic
        return Reference("search", new, (pos,))

    pronoun = _PRONOUN.search(folded)
    if pronoun and re.fullmatch(r"(?: hoje| agora| no brasil)?", folded[pronoun.end():]):
        if explicit:
            prefix = body[:pronoun.start()].strip()
            suffix = body[pronoun.end():]
            topic = _topic(queries[last])
            if _LOCATION.search(suffix):
                topic = _LOCATION.sub("", topic)
            query = (prefix + " " + topic + suffix).strip()
            return Reference("search", query, recent)
        if re.match(r"^(?:e |qual |quais |quanto |como |o que |fale |fala |me |expl|detalh|resum)", folded):
            return Reference("answer", raw, recent)
    if explicit:
        return None

    # Elliptical questions inherit the price or news intent, not arbitrary
    # surrounding prose. Keep product spelling and geographic filters intact.
    if re.match(r"e (?:o que |a que |a previsao |a hora |o horario |o tempo |o clima )", folded):
        return None
    followup = re.fullmatch(r"e (?:o |a |os |as |do |da |sobre (?:o |a )?)([\w .+#-]{1,90})", body, re.I)
    if followup:
        subject = followup[1].strip()
        if question in {"o preco", "o valor", "o custo"}:
            return Reference("answer", raw, recent)
        prior = queries[last]
        price = _PRICE.match(prior)
        if price:
            location = _LOCATION.search(price[1])
            suffix = location[0] if location and not _LOCATION.search(subject) else ""
            return Reference("search", f"preço {subject}{suffix}", recent)
        news = re.match(r"^((?:as )?(?:[uú]ltimas )?not[ií]cias (?:sobre|de) )", prior, re.I)
        if news:
            return Reference("search", news[1] + subject, recent)
        return unclear
    return None
