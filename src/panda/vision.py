"""On-demand vision. Only a user's request can start the local capture UI."""

from __future__ import annotations

import json
import re
import time
from panda.ai.conversation import spoken
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from panda.ai.ollama_client import OllamaInterpreter
from panda.vision_model import analyze
from panda.vision_ocr import extract_text

if TYPE_CHECKING:
    from PIL.Image import Image

Capture = Callable[[str, str], list["Image"]]


@dataclass(frozen=True)
class Request:
    mode: str
    ocr: bool = False
    verbatim: bool = False
    copy: bool = False
    focused: bool = False
    spatial: bool = False
    monitor_hint: str = "primary"


def detect_monitor_hint(text: str) -> str:
    """Detecta qual monitor o usuário pediu: 'primary' (padrão), 'secondary' ou 'all'."""
    t = (text or "").casefold()
    if re.search(r"\b(?:todos os monitores|dois monitores|ambos os monitores)\b", t):
        return "all"
    if re.search(r"\b(?:monitor\s*2|segundo monitor|monitor secund[aá]rio|outro monitor)\b", t):
        return "secondary"
    return "primary"


_WINDOWS_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+(?:\\[^\s\"']+)*", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"/(?:Users|home)/[^\s\"']+")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_PRIVATE_IP_RE = re.compile(
    r"\b(?:127\.0\.0\.1|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_-]{10,})\b"
    r"|Bearer\s+[A-Za-z0-9._-]{8,}",
    re.IGNORECASE,
)
_CPF_RE = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
_PHONE_RE = re.compile(r"(?:\+?55\s?)?\(?\d{2}\)?\s?\d{4,5}-\d{4}\b")


def sanitize_screen_query(text: str, *, max_chars: int = 200) -> str:
    """Remove dados pessoais (caminhos de usuário, e-mails, IPs privados, tokens, CPF/telefone)."""
    cleaned = str(text or "")
    cleaned = _WINDOWS_USER_PATH_RE.sub("<path>", cleaned)
    cleaned = _POSIX_USER_PATH_RE.sub("<path>", cleaned)
    cleaned = _SECRET_TOKEN_RE.sub("", cleaned)
    cleaned = _EMAIL_RE.sub("", cleaned)
    cleaned = _PRIVATE_IP_RE.sub("", cleaned)
    cleaned = _CPF_RE.sub("", cleaned)
    cleaned = _PHONE_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" .,-:;\"'")
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0].strip()
    return cleaned


_VISION_RESEARCH_RE = re.compile(
    r"(?:pesquis\w*|busqu\w*|procur\w*).*(?:erro|tela|monitor|m[uú]sica)"
    r"|(?:olha|olhe|leia|l[eê]|veja|v[eê]|analis\w*).*(?:tela|monitor).*(?:pesquis\w*|busqu\w*|procur\w*)",
    re.IGNORECASE,
)


def parse_vision_research_request(text: str) -> dict[str, str] | None:
    """Reconhece pedidos combinados de Visão + Pesquisa (ex.: erro ou música na tela)."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    if re.search(r"\b(?:n[ãa]o|nunca|sem capturar|sem olhar)\b", cleaned, re.IGNORECASE):
        return None
    if not re.search(r"\b(?:tela|monitor)\b", cleaned, re.IGNORECASE):
        return None
    if not _VISION_RESEARCH_RE.search(cleaned):
        return None
    low = cleaned.casefold()
    if re.search(r"\b(?:erro|falha|exce[çc][ãa]o|bug|c[oó]digo)\b", low):
        kind = "error"
    elif re.search(r"\b(?:m[uú]sica|letra|artista|can[çc][ãa]o)\b", low):
        kind = "music"
    else:
        kind = "general"
    return {
        "goal": cleaned,
        "monitor_hint": detect_monitor_hint(cleaned),
        "kind": kind,
    }


def extract_screen_query(
    interpreter,
    image: "Image",
    *,
    kind: str = "general",
    user_text: str = "",
) -> str:
    """Extrai localmente apenas uma consulta curta e sanitizada (nunca envia a tela inteira)."""
    if kind == "error":
        prompt = (
            "Extraia apenas a mensagem ou código de erro principal visível na imagem "
            "para uma busca curta na web. Não inclua nomes de usuários, caminhos pessoais, "
            "e-mails, tokens nem contexto extra. Máximo 160 caracteres."
        )
    elif kind == "music":
        prompt = (
            "Extraia apenas o nome da música e o artista visíveis na imagem para busca curta. "
            "Máximo 120 caracteres."
        )
    else:
        prompt = (
            f"Com base na imagem e no pedido ({user_text[:120]}), escreva apenas uma consulta "
            "curta e objetiva de busca na web, sem dados pessoais. Máximo 160 caracteres."
        )
    raw = analyze(interpreter, prompt, [image])
    return sanitize_screen_query(raw)


@dataclass(frozen=True)
class Answer:
    message: str
    speech: str
    content: bool = True


def _reply(message: str) -> Answer:
    return Answer(message, message, content=False)


def _intent(text: str) -> Request | None:
    """Match normalized pt-BR. Ordinary screenshots retain their confirmation gate."""
    if re.search(r"\b(nao|nunca|sem capturar|sem olhar)\b", text):
        return None
    if re.fullmatch(r"(?:por favor )?(?:ativ\w* (?:o )?)?modo visao", text):
        return Request("region")
    if re.search(r"\bonde (?:fica|esta) o botao\b", text):
        return Request("window")
    target = re.search(
        r"\b(telas?|monitores?|monitor|janela ativa|janela atual|imagens|imagem|foto|"
        r"grafico|selecao|recortes?|regiao|area selecionada|na tela|nesse print|esse print|"
        r"esse erro|este erro|essa mensagem de erro|esse texto|este texto|esse codigo|"
        r"o que esta escrito aqui|ocr)\b", text)
    if not target:
        return None
    if not re.search(
        r"\b(analis\w*|descrev\w*|explic\w*|interpret\w*|traduz\w*|traduza|leia|le|ler|"
        r"extra\w*|transcrev\w*|copi\w*|olh\w*|vej\w*|vendo|aparec\w*|compar\w*|"
        r"diferenca|significa|onde (?:fica|esta|clico)|o que (?:tem|ha|esta|diz|e)|"
        r"quem|me (?:diga|diz|fala|fale|mostra) (?:quem|os nomes|o nome)|como (?:eu )?(?:resolv\w*|corrig\w*)|ocr|modo visao)\b", text):
        return None
    if re.search(r"\b(?:compar\w*|diferenca)\b", text):
        return Request("compare")
    if re.search(r"\b(?:regiao|recorte|selecao|area selecionada|trecho)\b", text):
        mode = "region"
    elif re.search(r"\b(?:monitor|monitores|tela inteira|minha tela|na tela|da tela|a tela)\b", text):
        mode = "screen"
    elif re.search(r"\b(?:janela ativa|janela atual|erro)\b", text):
        mode = "window"
    elif re.search(r"\b(?:imagem|foto|print)\b", text):
        mode = "image"
    else:
        mode = "region"
    copy = bool(re.search(r"\bcopi\w*\b", text))
    verbatim = copy or bool(re.search(r"\b(?:ocr|extra\w*|transcrev\w*|leia|le|ler)\b", text))
    ocr = verbatim or bool(re.search(r"\b(?:traduz\w*|traduza|texto|erro|codigo|escrito)\b", text))
    if re.search(r"\b(?:traduz\w*|traduza|explic\w*|resum\w*)\b", text):
        verbatim = False
    focused = not copy and bool(re.search(
        r"\b(?:quem|quais|qual|quantos?|quantas?|onde|quando|por que|como resolver|o que significa|o que devo|me (?:diz|diga|fala|fale|mostra)|"
        r"identifi\w*|somente|apenas|so (?:os|as|o|a)|o nome|os nomes)\b", text))
    spatial = focused and bool(re.search(
        r"\b(?:discord|sala|lobby|canal|participantes|reuniao|tabela|coluna|linha|lista|ao lado|acima|abaixo|onde)\b",
        text))
    return Request(mode, ocr or focused, verbatim and not focused, copy, focused, spatial,
                   monitor_hint=detect_monitor_hint(text))


_FORMAT = {"type": "object", "properties": {
    "display": {"type": "string"}, "speech": {"type": "string"}, "need_region": {"type": "boolean"}},
    "required": ["display", "speech", "need_region"]}


def _focused_answer(interpreter, question, images, text, profile):
    task = (
        "Responda ao objetivo sem transcrever o restante da tela. Use a hierarquia visual. "
        "Não atribua gênero ou títulos a apelidos. Numa sala inclua só os participantes abaixo dela até o próximo canal. Ignore menus, "
        "status, rodapé e duplicatas. Não invente nomes. display contém a resposta útil e "
        "speech uma frase natural com os mesmos nomes e números, sem links ou Markdown. "
        "Se incerto use need_region=true e textos vazios. Pergunta original: " + question)
    raw = analyze(interpreter, task, images, text, schema=_FORMAT, profile=profile)
    try:
        data = json.loads(raw)
    except ValueError:
        return "NEED_REGION"
    if (not isinstance(data, dict) or data.get("need_region") is not False
            or not isinstance(data.get("display"), str) or not data["display"].strip()):
        return "NEED_REGION"
    display = data["display"].strip()
    speech = data.get("speech")
    return Answer(display, spoken(speech if isinstance(speech, str) and speech.strip() else display))


def _copy_text(text: str) -> None:
    import win32clipboard

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


class VisionSession:
    """Keep only the previous visual answer for a conversational follow-up."""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._last = ""
        self._expires = 0.0

    def clear(self) -> None:
        self._cancel.set()
        self._last = ""

    def route(self, text: str, conversation: bool) -> Request | None:
        if self._last and time.monotonic() >= self._expires:
            self._last = ""
        if self._last:
            if text in {"leia tudo", "le tudo", "leia a resposta toda", "leia a resposta completa"}:
                return Request("repeat")
            if text in {"so me fala os nomes", "so os nomes", "resume isso", "resuma isso", "me da mais detalhes",
                        "me explica de um jeito mais simples"}:
                return Request("followup")
        if conversation and self._last and re.match(
            r"^(?:e (?:isso|como|por que|o que)|(?:me )?(?:explique|explica|resuma|"
            r"resumir|traduza|traduz) (?:isso|melhor|o resultado|o texto anterior)|"
            r"como (?:resolvo|corrijo) isso|repita a leitura)\b", text
        ) and not re.search(r"\b(?:tela|janela|imagem|monitor|selecao|regiao)\b", text):
            return Request("followup")
        self._last = ""
        return _intent(text)

    def run(self, request: Request, question: str, interpreter, capture: Capture | None,
            conversation: bool, stopped: Callable[[], bool], *, profile: str = "") -> Answer | None:
        cancel = self._cancel = threading.Event()

        def cancelled() -> bool:
            return cancel.is_set() or stopped()

        if cancelled():
            return None
        if not isinstance(interpreter, OllamaInterpreter) or not interpreter.is_local():
            return _reply("Escolha um modelo local no Ollama para usar o Modo Visão.")
        try:
            if request.mode == "repeat":
                return Answer(self._last, self._last)
            if request.mode == "followup":
                result = analyze(interpreter, question, [], self._last, profile=profile)
            elif capture is None:
                return _reply("Abra a interface gráfica do Panda para usar o Modo Visão.")
            else:
                result = self._read(request, question, interpreter, capture, cancelled, profile)
            if cancelled() or not result:
                return None
            if result == "NEED_REGION":
                return _reply("Não consegui identificar o trecho. Tente selecionar uma área menor.")
            answer = result if isinstance(result, Answer) else Answer(result, spoken(result))
            result = answer.message
            if not request.copy:
                self._last = result[:18000]
                self._expires = time.monotonic() + 90
            if request.copy:
                try:
                    _copy_text(result)
                except Exception:
                    return Answer(result, "Não consegui copiar. O texto está na resposta.")
                return Answer(result, "Texto copiado.")
            if request.verbatim and len(result) > 500 and not re.search(r"\b(?:tudo|integralmente|em voz alta)\b", question, re.I):
                return Answer(result, "Extraí o texto. Diga leia tudo para ouvir a leitura completa.")
            return Answer(result, result) if request.verbatim else answer
        except RuntimeError as exc:
            return None if cancelled() else _reply(str(exc))
        except Exception:
            return None if cancelled() else _reply("Não consegui analisar a imagem. Tente selecionar uma região.")

    @staticmethod
    def _read(request: Request, question: str, interpreter: OllamaInterpreter,
              capture: Capture, cancelled: Callable[[], bool], profile: str = "") -> str | Answer | None:
        mode = request.mode
        for attempt in range(2):
            if cancelled():
                return None
            prompt = ("Selecione o trecho relevante para continuar." if attempt
                      else "Selecione a área ou imagem para análise local.")
            try:
                images = capture(mode, prompt)
            except ValueError:
                if mode == "window":
                    mode = "region"
                    continue
                raise RuntimeError("Não consegui abrir essa imagem ou fonte. Tente outra seleção.") from None
            try:
                if cancelled() or len(images) != (2 if mode == "compare" else 1):
                    return None
                text, readable = extract_text(images[0]) if request.ocr else ("", False)
                if cancelled():
                    return None
                if request.focused:
                    visual = request.spatial or not readable or len(text) > 5000
                    result = _focused_answer(interpreter, question, images if visual else [],
                                             text if readable and len(text) <= 5000 else "", profile)
                elif readable and len(text) > 5000 and not request.verbatim:
                    result = "NEED_REGION"
                elif readable and request.verbatim:
                    return text
                elif readable:
                    result = analyze(interpreter, question, [], text, profile=profile)
                else:
                    if request.verbatim:
                        question = "Transcreva somente o texto visível, sem comentários."
                    result = analyze(interpreter, question, images, profile="" if request.verbatim else profile)
                if result != "NEED_REGION" or mode in {"image", "compare", "region"}:
                    return result
                mode = "region"
            finally:
                for image in images:
                    image.close()
        return "NEED_REGION"
