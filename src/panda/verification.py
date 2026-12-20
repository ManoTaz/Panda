"""Opt-in OCR checks, standardized verification states, and UIA post-action checks.

Never execute content or retain the screenshot or draft.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Literal

from panda.services.ui_automation import UIWindowSnapshot
from panda.vision_ocr import extract_text

VerificationMethod = Literal["uia", "ocr", "win32", "none"]

NON_IDEMPOTENT_ACTIONS: frozenset[str] = frozenset({
    "insert",
    "paste",
    "replace",
    "type",
    "send",
    "delete",
    "close_force",
})


class VerificationStatus(str, Enum):
    """Estados padronizados de verificação pós-ação."""

    WAITING = "waiting"
    SENT = "sent"
    VERIFIED = "verified"
    INCONCLUSIVE = "inconclusive"
    FAILED = "failed"


@dataclass(frozen=True)
class VerificationOutcome:
    """Resultado imutável de uma verificação pós-ação."""

    status: VerificationStatus
    message: str
    method: VerificationMethod = "none"
    can_retry: bool = False
    suggest_ocr: bool = False


def should_auto_retry(action_kind: str, outcome: VerificationOutcome) -> bool:
    """Política anti-duplicação: nunca repete automaticamente ações não-idempotentes incertas."""
    kind = (action_kind or "").strip().casefold()
    if kind in NON_IDEMPOTENT_ACTIONS and outcome.status in {
        VerificationStatus.SENT,
        VerificationStatus.INCONCLUSIVE,
    }:
        return False
    if outcome.status in {VerificationStatus.VERIFIED, VerificationStatus.WAITING}:
        return False
    return bool(outcome.can_retry)


def can_escalate_close_force(
    outcome: VerificationOutcome,
    *,
    user_confirmed: bool = False,
) -> bool:
    """Nunca escala `close_app(force=False)` para `force=True` sem nova confirmação explícita."""
    del outcome
    return bool(user_confirmed)


def verify_text_insertion(
    expected_text: str,
    uia_observer: Callable[[], UIWindowSnapshot],
    *,
    expected_hwnd: int | None = None,
    max_observations: int = 2,
    delay_s: float = 0.15,
) -> VerificationOutcome:
    """Confirma inserção de texto repetindo observação UIA, nunca a ação de escrita."""
    expected_norm = _normalize(expected_text)
    if not expected_norm:
        return VerificationOutcome(
            status=VerificationStatus.INCONCLUSIVE,
            message="Não há texto esperado para conferir.",
            method="uia",
            can_retry=False,
            suggest_ocr=False,
        )

    attempts = max(1, int(max_observations))
    last_snapshot: UIWindowSnapshot | None = None

    for attempt in range(attempts):
        try:
            snapshot = uia_observer()
        except Exception as exc:
            if attempt + 1 >= attempts:
                return VerificationOutcome(
                    status=VerificationStatus.INCONCLUSIVE,
                    message=f"Texto enviado, mas não foi possível observar o editor: {exc}",
                    method="uia",
                    can_retry=False,
                    suggest_ocr=True,
                )
            if delay_s > 0:
                time.sleep(delay_s)
            continue

        last_snapshot = snapshot

        if expected_hwnd is not None and snapshot.hwnd != expected_hwnd:
            return VerificationOutcome(
                status=VerificationStatus.INCONCLUSIVE,
                message="O foco da janela mudou após o envio; não foi possível confirmar com segurança.",
                method="uia",
                can_retry=False,
                suggest_ocr=False,
            )

        focused = snapshot.focused_element
        if focused is not None and focused.is_password:
            return VerificationOutcome(
                status=VerificationStatus.INCONCLUSIVE,
                message="Campo de senha detectado: conteúdo não lido por segurança.",
                method="uia",
                can_retry=False,
                suggest_ocr=False,
            )

        if (
            snapshot.coverage == "full"
            and focused is not None
            and focused.value_preview is not None
            and expected_norm in _normalize(focused.value_preview)
        ):
            return VerificationOutcome(
                status=VerificationStatus.VERIFIED,
                message="Conferi o texto no editor via UI Automation.",
                method="uia",
                can_retry=False,
                suggest_ocr=False,
            )

        if attempt + 1 < attempts and delay_s > 0:
            time.sleep(delay_s)

    if last_snapshot is not None and last_snapshot.coverage in {"partial", "limited", "none"}:
        return VerificationOutcome(
            status=VerificationStatus.INCONCLUSIVE,
            message="Texto enviado, mas o aplicativo não expõe o conteúdo para confirmação automática.",
            method="uia",
            can_retry=False,
            suggest_ocr=True,
        )

    return VerificationOutcome(
        status=VerificationStatus.INCONCLUSIVE,
        message="Texto enviado, mas não consegui confirmar a presença no editor.",
        method="uia",
        can_retry=False,
        suggest_ocr=True,
    )


def _process_matches(actual: str, expected: str) -> bool:
    act = (actual or "").strip().casefold()
    exp = (expected or "").strip().casefold()
    if not act or not exp:
        return False
    return act == exp or act.removesuffix(".exe") == exp.removesuffix(".exe")


def verify_window_ready(
    uia_observer: Callable[[], UIWindowSnapshot],
    *,
    expected_process: str | None = None,
    expected_hwnd: int | None = None,
) -> VerificationOutcome:
    """Verifica se a janela alvo está em foco e livre de diálogos modais."""
    try:
        snapshot = uia_observer()
    except Exception as exc:
        return VerificationOutcome(
            status=VerificationStatus.FAILED,
            message=f"Falha ao inspecionar a janela ativa: {exc}",
            method="uia",
            can_retry=False,
        )

    if snapshot.coverage == "none" or not snapshot.hwnd:
        return VerificationOutcome(
            status=VerificationStatus.WAITING,
            message="Não foi possível confirmar a janela em foco no momento.",
            method="uia",
            can_retry=False,
        )

    if snapshot.has_modal_dialog:
        return VerificationOutcome(
            status=VerificationStatus.WAITING,
            message="Há um diálogo modal aberto na janela. Resolva-o antes de continuar.",
            method="uia",
            can_retry=False,
        )

    if expected_hwnd is not None and snapshot.hwnd != expected_hwnd:
        return VerificationOutcome(
            status=VerificationStatus.WAITING,
            message="A janela esperada não está em foco.",
            method="uia",
            can_retry=False,
        )

    if expected_process and not _process_matches(snapshot.process_name, expected_process):
        return VerificationOutcome(
            status=VerificationStatus.WAITING,
            message=(
                f"A janela em foco ({snapshot.process_name or 'desconhecida'}) "
                f"não corresponde ao aplicativo esperado ({expected_process})."
            ),
            method="uia",
            can_retry=False,
        )

    return VerificationOutcome(
        status=VerificationStatus.VERIFIED,
        message="Janela pronta e em foco.",
        method="uia",
        can_retry=False,
    )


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
