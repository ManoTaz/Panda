"""Testes da Fase 2.2 — Estados de verificação e recuperação segura."""

from __future__ import annotations

from panda.services.ui_automation import UIElementSnapshot, UIWindowSnapshot
from panda.verification import (
    VerificationOutcome,
    VerificationStatus,
    can_escalate_close_force,
    should_auto_retry,
    verify_text_insertion,
    verify_window_ready,
)


def _snap(
    *,
    hwnd: int = 100,
    process_name: str = "notepad.exe",
    coverage: str = "full",
    value_preview: str | None = None,
    is_password: bool = False,
    has_modal_dialog: bool = False,
) -> UIWindowSnapshot:
    focused = UIElementSnapshot(
        name="Editor",
        control_type="Edit",
        is_password=is_password,
        is_editable=True,
        value_preview=value_preview,
        has_focus=True,
    )
    return UIWindowSnapshot(
        hwnd=hwnd,
        title="Editor",
        process_name=process_name,
        focused_element=focused,
        has_modal_dialog=has_modal_dialog,
        coverage=coverage,  # type: ignore[arg-type]
    )


def test_verification_status_has_all_five_states():
    values = {s.value for s in VerificationStatus}
    assert values == {"waiting", "sent", "verified", "inconclusive", "failed"}


def test_verify_text_insertion_verified_on_first_and_second_observation():
    obs1 = _snap(value_preview="Olá, mundo do Panda!")
    r1 = verify_text_insertion("mundo do panda", lambda: obs1, expected_hwnd=100, delay_s=0)
    assert r1.status == VerificationStatus.VERIFIED
    assert r1.method == "uia"
    assert r1.can_retry is False
    assert r1.suggest_ocr is False

    # 1ª observação ainda não contém o texto; 2ª observação confirma sem repetir ação
    seq = iter([
        _snap(value_preview="Texto antigo"),
        _snap(value_preview="Texto antigo — resumo pronto"),
    ])
    calls = 0

    def _observer() -> UIWindowSnapshot:
        nonlocal calls
        calls += 1
        return next(seq)

    r2 = verify_text_insertion("resumo pronto", _observer, expected_hwnd=100, max_observations=2, delay_s=0)
    assert calls == 2
    assert r2.status == VerificationStatus.VERIFIED
    assert r2.method == "uia"


def test_verify_text_insertion_limited_or_none_suggests_ocr_without_retry():
    for cov in ("partial", "limited", "none"):
        r = verify_text_insertion(
            "meu texto",
            lambda c=cov: _snap(coverage=c, value_preview=None),
            expected_hwnd=100,
            max_observations=2,
            delay_s=0,
        )
        assert r.status == VerificationStatus.INCONCLUSIVE
        assert r.method == "uia"
        assert r.can_retry is False
        assert r.suggest_ocr is True


def test_verify_text_insertion_hwnd_changed_or_password_blocks_retry_and_ocr():
    r_hwnd = verify_text_insertion(
        "meu texto",
        lambda: _snap(hwnd=999, value_preview="meu texto"),
        expected_hwnd=100,
        delay_s=0,
    )
    assert r_hwnd.status == VerificationStatus.INCONCLUSIVE
    assert r_hwnd.can_retry is False
    assert r_hwnd.suggest_ocr is False

    r_pwd = verify_text_insertion(
        "segredo",
        lambda: _snap(is_password=True, value_preview="segredo"),
        expected_hwnd=100,
        delay_s=0,
    )
    assert r_pwd.status == VerificationStatus.INCONCLUSIVE
    assert r_pwd.can_retry is False
    assert r_pwd.suggest_ocr is False


def test_verify_window_ready_states():
    r_ok = verify_window_ready(
        lambda: _snap(hwnd=100, process_name="notepad.exe"),
        expected_process="notepad",
        expected_hwnd=100,
    )
    assert r_ok.status == VerificationStatus.VERIFIED

    r_modal = verify_window_ready(
        lambda: _snap(hwnd=100, process_name="notepad.exe", has_modal_dialog=True),
        expected_process="notepad.exe",
    )
    assert r_modal.status == VerificationStatus.WAITING

    r_proc = verify_window_ready(
        lambda: _snap(hwnd=100, process_name="discord.exe"),
        expected_process="notepad.exe",
    )
    assert r_proc.status in {VerificationStatus.WAITING, VerificationStatus.FAILED}

    def _boom() -> UIWindowSnapshot:
        raise RuntimeError("falha uia")

    r_err = verify_window_ready(_boom, expected_process="notepad.exe")
    assert r_err.status == VerificationStatus.FAILED


def test_should_auto_retry_blocks_non_idempotent_actions():
    for status in (VerificationStatus.SENT, VerificationStatus.INCONCLUSIVE):
        outcome = VerificationOutcome(status=status, message="enviado", can_retry=True)
        for kind in ("insert", "paste", "replace", "type", "send", "delete", "close_force"):
            assert should_auto_retry(kind, outcome) is False, (kind, status)

    # Sem escalonamento silencioso de close_app(force=False) -> force=True
    inc = VerificationOutcome(status=VerificationStatus.INCONCLUSIVE, message="não fechou")
    assert can_escalate_close_force(inc) is False
    assert can_escalate_close_force(inc, user_confirmed=False) is False
    assert can_escalate_close_force(inc, user_confirmed=True) is True
