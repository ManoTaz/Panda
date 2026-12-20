"""Opt-in OCR checks. Never execute content or retain the screenshot or draft."""
import hashlib
import re
import time

from panda.vision_ocr import extract_text


def parse(command: str) -> str | None:
    if re.fullmatch(r"(?:confira|confere|verifique|verifica)(?: na tela)? se o texto foi inserido[.?!]*",
                    command, re.I):
        return ""
    match = re.fullmatch(
        r"(?:confira|confere|verifique|verifica) na tela se (?:aparece|está escrito|esta escrito) (.+)",
        command, re.I)
    if not match:
        return None
    return match[1].strip(' .?!"“”') or None


def _normalize(text):
    return " ".join(text.casefold().split())


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).digest()


def receipt(text):
    # Retain only a fingerprint, never the original editor content.
    return time.monotonic() + 120, _digest(_normalize(text))


def check_region(phrase, last, capture, cancelled):
    if not phrase and (not last or time.monotonic() >= last[0]):
        return "Não há inserção recente para conferir.", "inconclusive"
    if not capture:
        return "Abra a interface da Panda para selecionar uma região.", "inconclusive"
    images = []
    try:
        images = capture("region", "Selecione somente o texto que deseja conferir.")
        if not images or cancelled():
            return "Conferência cancelada.", ""
        text, readable = extract_text(images[0])
        if cancelled():
            return "Conferência cancelada.", ""
        if readable:
            actual = _normalize(text)
            if phrase:
                if re.search(r"(?<!\w)" + re.escape(_normalize(phrase)) + r"(?!\w)", actual):
                    return "Encontrei a expressão na área selecionada.", "verified"
            elif _digest(actual) == last[1]:
                return "O texto visível corresponde ao que enviei.", "verified"
    except (OSError, ValueError, RuntimeError):
        pass
    finally:
        for image in images:
            image.close()
    return "Não consegui confirmar o texto nessa área. Confira o trecho selecionado.", "inconclusive"
