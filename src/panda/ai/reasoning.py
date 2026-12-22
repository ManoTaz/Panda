"""Decide localmente o esforço de um pedido, sem consultar modelos ou histórico."""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ReasoningDecision:
    think: bool
    score: int
    reason: str
    manual: bool = False


# Só instruções no início do pedido. Evita interpretar o conteúdo ditado como opção.
_PREFIX = r"^(?:panda[ ,]+)?(?:por favor[ ,]+)?(?:me )?"
_FAST = re.compile(
    _PREFIX + r"(?:(?:respond[ae]|diga|diz|explique|fala|fale) )?"
    r"(?:rapidinho|rapido|rapidamente|sem pensar(?: muito)?|sem raciocinio estendido|modo rapido)\b"
)
_DEEP = re.compile(
    _PREFIX + r"(?:(?:pens[ae]|raciocin[ae]|reflita|analise|responda) "
    r"(?:com calma|com cuidado|melhor|bem|mais|profundamente|com atencao)|"
    r"(?:(?:us[ae]|ativ[ae]) (?:o )?)?raciocinio estendido|"
    r"(?:pens[ae]|explique|resolva) passo a passo)\b"
)
_CHAIN = re.compile(
    r"\b(?:depois|em seguida|entao|e)\s+(?:me )?"
    r"(?:abr\w+|fech\w+|toc\w+|toque|paus\w+|salv\w+|guard\w+|envi\w+|"
    r"copi\w+|col\w+|mov\w+|remov\w+|apag\w+|cri\w+|pesquis\w+|escrev\w+|"
    r"resum\w+|compar\w+|dig\w+|organiz\w+|leia|busque|analise|mostr\w+)\b"
)
_CONDITION = re.compile(r"\b(?:se|caso|exceto|a menos que|desde que|apos minha confirmacao)\b")
_COMPARE = re.compile(
    r"\b(?:compar(?:a|e|ar|acao|ativo|ando)|diferencas? entre|qual (?:deles |delas )?"
    r"(?:e (?:o |a )?melhor|compensa|vale mais)|custo.beneficio|pros e contras|versus|vs)\b"
)
_PLAN = re.compile(
    r"\b(?:planej\w*|plano de|estrategia|cronograma|roteiro de|automatiz\w*|"
    r"organiz\w+ (?:esses |estes |meus |os )?(?:documentos|arquivos) por)\b"
)
_DIAGNOSIS = re.compile(
    r"\b(?:diagnostic\w*|depur\w+|debug\w*|investig\w+|por ?que .{0,90}"
    r"(?:lent[oa]|trav\w*|nao funciona|erro|falh\w+)|"
    r"(?:corrij\w+|resolv\w+|encontr\w+|ache|expli\w+|analis\w+|identifi\w+|descubr\w+)"
    r" .{0,90}(?:erro[s]?|bug[s]?|falha[s]?|problema[s]?|causa|codigo))\b"
)
_FAILURE = re.compile(r"\b(?:nao funcionou|falhou|deu errado|tente de novo|tenta novamente)\b")
_RULES = (
    (_CHAIN, 2, "ações encadeadas"),
    (_CONDITION, 2, "condição"),
    (_COMPARE, 3, "comparação"),
    (_PLAN, 3, "planejamento"),
    (_DIAGNOSIS, 3, "diagnóstico"),
    (_FAILURE, 2, "falha anterior"),
)


def _normalize(text: str) -> str:
    # Limita o custo mesmo quando o usuário cola documentos grandes.
    normalized = unicodedata.normalize("NFKD", text[:4096].casefold())
    return " ".join("".join(c for c in normalized if not unicodedata.combining(c)).split())


def strip_override(text: str) -> str:
    """Remova o prefixo de controle mantendo as palavras originais do pedido."""
    request = _normalize(text)
    match = _FAST.match(request) or _DEEP.match(request)
    if not match or re.search(r"\b(?:explique|resolva|analise)\b", match.group()):
        return text
    # Mapeie a posição normalizada ao original sem tocar na caixa ou nos acentos.
    remaining = len(match.group().replace(" ", ""))
    for index, char in enumerate(text[:4096]):
        remaining -= len(_normalize(char))
        if remaining == 0:
            tail = text[index + 1:].lstrip(" \t\r\n,;:.-!?")
            return re.sub(r"^e\s+", "", tail, flags=re.I) or text
    return text


def decide(text: str, task: str, mode: str) -> ReasoningDecision:
    """Avalie apenas a instrução original, sem documentos, OCR ou resultados externos."""
    request = _normalize(text)
    if _FAST.match(request):
        return ReasoningDecision(False, 0, "pedido explícito de rapidez", True)
    if _DEEP.match(request):
        return ReasoningDecision(True, 5, "pedido explícito de reflexão", True)
    if mode in ("always", "never"):
        return ReasoningDecision(mode == "always", 0, "preferência da categoria")

    score = 0
    reasons = []
    for pattern, points, reason in _RULES:
        if (task == "plan" and pattern is _PLAN) or pattern.search(request):
            score += points
            reasons.append(reason)
    return ReasoningDecision(score >= 3, score, ", ".join(reasons) or "pedido simples")
