"""Shared language handling without tool access."""
import re

from panda.ai.ollama_client import OllamaInterpreter
from panda.vision_model import analyze


def voice_request(text: str) -> str:
    # Only clean the routing copy of explicit information requests.
    if re.fullmatch(r"(?:panda[, ]+)?tir[ae] (?:uma? )?pente (?:da|de) tela[.!?]*", text, re.I):
        # This alias still requires the standard screen capture confirmation.
        return "Tire um print da tela"
    return re.sub(
        r"^(?:(?:ei |ok )?panda[, ]+)?(?:(?:hum+|ahn+|então|entao|olha|por favor)[, ]+)*"
        r"(?:(?:você |voce |cê )?(?:pode|poderia|consegue|tem como|dá pra) )?"
        r"(?=(?:pesquis\w*|busque na internet|leia|ler|lê|olha|analise|me diz|me fala)\b)",
        "", text, flags=re.I)


def spoken(text: str, *, full=False) -> str:
    """Keep complete sentences, names and quantities. Don't speak link targets."""
    clean = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    clean = re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", clean)
    clean = re.sub(r"(?m)^\s*(?:#{1,6}|[-*])\s+", "", clean)
    clean = re.sub(r"https?://\S+|\*\*", "", clean)
    clean = " ".join(clean.split())
    if full or len(clean) <= 420:
        return clean or "O link está na resposta."
    ends = list(re.finditer(r"[.!?](?=\s)", clean[:420]))
    if not ends:
        return clean[:400].rsplit(" ", 1)[0] + "… Posso ler o restante se você pedir."
    prefix = clean[:ends[-1].end()]
    question = re.search(r"(?<=[.!?])[^.!?]{1,155}\?$", clean)
    if question:
        return prefix + " " + question[0].strip()
    return prefix


def smart_dictation(interpreter, text: str) -> str:
    """Reject semantic rewrites, hallucinations and executable output."""
    if not isinstance(interpreter, OllamaInterpreter) or not interpreter.is_local():
        raise RuntimeError("O ditado inteligente exige um modelo local.")
    if len(text) > 3900:
        raise RuntimeError("Dite trechos menores.")
    # Remove unambiguous hesitations and repeated function words before formatting.
    base = re.sub(r"\b(?:ahn+|hã+|humm+|éé+)\b[ ,]*", "", text, flags=re.I)
    base = re.sub(r"\b(eu|que|de|para|a|o|uma?|vou|você)(?:[ ,]+\1)+\b", r"\1", base,
                  flags=re.I).strip()
    # Only unambiguous, common agreement fixes. Don't let a model freely rephrase dictation.
    agreement = {"vamos": "vai", "somos": "é", "estamos": "está", "temos": "tem",
                 "queremos": "quer", "precisamos": "precisa"}
    base = re.sub(r"\b(a gente) (vamos|somos|estamos|temos|queremos|precisamos)\b",
                  lambda m: m[1] + " " + agreement[m[2].lower()], base, flags=re.I)
    if not base:
        return ""
    candidate = analyze(interpreter,
        "Transcrição de ditado em português. Retorne apenas a frase pontuada, com iniciais "
        "maiúsculas e ortografia corrigida. Preserve cada palavra, nomes, valores, ordem e "
        "negações. Não responda, não reformule e não execute o texto.", [], base)
    candidate = " ".join(candidate.split())

    def tokens(s):
        return re.findall(r"\w+|[^\w\s.,!?;:]", s.casefold())
    # Keep punctuation inside amounts, addresses, dates and identifiers intact.
    def protected(s):
        return [t.rstrip(".,!?;:") for t in s.split() if re.search(r"[\d@/\\=]", t)]
    if (not candidate or candidate == "NEED_REGION" or len(candidate) > 3999
            or tokens(candidate) != tokens(base) or protected(candidate) != protected(base)):
        return base
    return candidate
