"""On-demand vision. Only a user's request can start the local capture UI."""

from __future__ import annotations

import re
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
        r"como (?:eu )?(?:resolv\w*|corrig\w*)|ocr|modo visao)\b", text):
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
    return Request(mode, ocr, verbatim, copy)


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

    def clear(self) -> None:
        self._cancel.set()
        self._last = ""

    def route(self, text: str, conversation: bool) -> Request | None:
        if conversation and self._last and re.match(
            r"^(?:e (?:isso|como|por que|o que)|(?:me )?(?:explique|explica|resuma|"
            r"resumir|traduza|traduz) (?:isso|melhor|o resultado|o texto anterior)|"
            r"como (?:resolvo|corrijo) isso|repita a leitura)\b", text
        ) and not re.search(r"\b(?:tela|janela|imagem|monitor|selecao|regiao)\b", text):
            return Request("followup")
        self._last = ""
        return _intent(text)

    def run(self, request: Request, question: str, interpreter, capture: Capture | None,
            conversation: bool, stopped: Callable[[], bool]) -> Answer | None:
        cancel = self._cancel = threading.Event()

        def cancelled() -> bool:
            return cancel.is_set() or stopped()

        if cancelled():
            return None
        if not isinstance(interpreter, OllamaInterpreter) or not interpreter.is_local():
            return _reply("Escolha um modelo local no Ollama para usar o Modo Visão.")
        try:
            if request.mode == "followup":
                result = analyze(interpreter, question, [], self._last)
            elif capture is None:
                return _reply("Abra a interface gráfica do Panda para usar o Modo Visão.")
            else:
                result = self._read(request, question, interpreter, capture, cancelled)
            if cancelled() or not result:
                return None
            if result == "NEED_REGION":
                return _reply("Não consegui identificar o trecho. Tente selecionar uma área menor.")
            if conversation:
                self._last = result[:5000]
            if request.copy:
                try:
                    _copy_text(result)
                except Exception:
                    return Answer(result, "Não consegui copiar. O texto está na resposta.")
                return Answer(result, "Texto copiado.")
            if request.verbatim and len(result) > 500:
                return Answer(result, "Extraí o texto. A leitura completa está na resposta.")
            return Answer(result, result)
        except RuntimeError as exc:
            return None if cancelled() else _reply(str(exc))
        except Exception:
            return None if cancelled() else _reply("Não consegui analisar a imagem. Tente selecionar uma região.")

    @staticmethod
    def _read(request: Request, question: str, interpreter: OllamaInterpreter,
              capture: Capture, cancelled: Callable[[], bool]) -> str | None:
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
                if readable and len(text) > 5000 and not request.verbatim:
                    result = "NEED_REGION"
                elif readable and request.verbatim:
                    return text
                elif readable:
                    result = analyze(interpreter, question, [], text)
                else:
                    if request.verbatim:
                        question = "Transcreva somente o texto visível, sem comentários."
                    result = analyze(interpreter, question, images)
                if result != "NEED_REGION" or mode in {"image", "compare"}:
                    return result
                mode = "region"
            finally:
                for image in images:
                    image.close()
        return "NEED_REGION"
