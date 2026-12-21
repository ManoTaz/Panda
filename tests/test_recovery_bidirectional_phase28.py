"""Testes unitários da Etapa 2.8 — Recuperação, interação bidirecional e emergência."""

from __future__ import annotations

from panda.core.task_runner import (
    PauseKind,
    StepResult,
    TaskPlan,
    TaskRunner,
    TaskStatus,
    TaskStep,
)
from panda.verification import VerificationStatus


def test_bidirectional_conflict_pause_updates_existing_task():
    applied_strategy: list[str] = []

    def _detect_conflict(_plan: TaskPlan, _step: TaskStep) -> StepResult:
        return StepResult(
            verification=VerificationStatus.WAITING,
            message="Existem arquivos repetidos. Quer numerar ou manter onde estão?",
            pause=True,
            pause_kind=PauseKind.CONFLICT,
            pause_options=("Numerar duplicados", "Manter onde estão"),
        )

    def _organize(plan: TaskPlan, _step: TaskStep) -> StepResult:
        choice = str(plan.shared_data.get("user_choice") or "")
        applied_strategy.append(choice)
        return StepResult(verification=VerificationStatus.VERIFIED, message=f"Organizei usando: {choice}")

    runner = TaskRunner(handlers={"conflict": _detect_conflict, "organize": _organize})
    plan = TaskPlan(
        task_id="org_1",
        goal="Organizar documentos por extensão",
        steps=[
            TaskStep("s1", "conflict", "Checar conflitos"),
            TaskStep("s2", "organize", "Organizar arquivos"),
        ],
    )

    paused = runner.start(plan)
    assert paused.task_status == TaskStatus.PAUSED
    assert paused.pause_kind == PauseKind.CONFLICT
    assert paused.pause_options == ("Numerar duplicados", "Manter onde estão")
    assert runner.active_task is plan  # mesma tarefa mantida

    done = runner.resume(approved=True, user_text="Coloca um número no final.")
    assert done.task_status == TaskStatus.COMPLETED
    assert applied_strategy == ["Coloca um número no final."]
    assert plan.pending_info == []


def test_partial_replanning_recovers_without_touching_constraints():
    replan_calls = 0

    def _replanner(_plan: TaskPlan, _reason: str) -> list[TaskStep]:
        nonlocal replan_calls
        replan_calls += 1
        return [TaskStep("s_alt", "ok_step", "Caminho alternativo")]

    def _fail_recoverable(_plan: TaskPlan, _step: TaskStep) -> StepResult:
        return StepResult(
            verification=VerificationStatus.FAILED,
            message="Botão ainda indisponível",
            failed=True,
            recoverable=True,
        )

    runner = TaskRunner(
        handlers={
            "fail_step": _fail_recoverable,
            "ok_step": lambda _p, _s: StepResult(verification=VerificationStatus.VERIFIED, message="Concluído"),
        },
        replanner=_replanner,
    )
    plan = TaskPlan(
        task_id="rec_1",
        goal="Exportar arquivo",
        steps=[TaskStep("s1", "fail_step", "Clicar Exportar")],
        constraints=("Não sobrescrever",),
    )

    res = runner.start(plan)
    assert res.task_status == TaskStatus.COMPLETED
    assert replan_calls == 1
    assert plan.constraints == ("Não sobrescrever",)


def test_loop_detection_pauses_instead_of_repeating_forever():
    def _always_replan(_plan: TaskPlan, _reason: str) -> list[TaskStep]:
        return [TaskStep("same", "fail_step", "Mesmo passo", params={"target": "btn"})]

    runner = TaskRunner(
        handlers={
            "fail_step": lambda _p, _s: StepResult(
                verification=VerificationStatus.FAILED,
                message="Não respondeu",
                failed=True,
                recoverable=True,
            )
        },
        replanner=_always_replan,
        max_repeated_signatures=3,
    )
    plan = TaskPlan(
        task_id="loop_1",
        goal="Testar ciclo",
        steps=[TaskStep("same", "fail_step", "Mesmo passo", params={"target": "btn"})],
    )

    res = runner.start(plan)
    assert res.task_status == TaskStatus.PAUSED
    assert res.pause_kind == PauseKind.CLARIFICATION
    assert "repetição" in res.message.casefold()


def test_emergency_stop_cancels_task_and_releases_inputs():
    released: list[str] = []
    executed: list[str] = []

    def _step1(_plan: TaskPlan, _step: TaskStep) -> StepResult:
        executed.append("s1")
        return StepResult(verification=VerificationStatus.WAITING, message="Pausando", pause=True)

    def _step2(_plan: TaskPlan, _step: TaskStep) -> StepResult:
        executed.append("s2")
        return StepResult(verification=VerificationStatus.VERIFIED, message="ok")

    runner = TaskRunner(handlers={"s1": _step1, "s2": _step2})
    plan = TaskPlan(
        task_id="em_1",
        goal="Operação longa",
        steps=[TaskStep("1", "s1", "Passo 1"), TaskStep("2", "s2", "Passo 2")],
    )
    paused = runner.start(plan)
    assert paused.task_status == TaskStatus.PAUSED

    stopped = runner.emergency_stop(release_inputs_fn=lambda: released.append("released") or ["key:Ctrl"])
    assert stopped.task_status == TaskStatus.CANCELLED
    assert released == ["released"]
    assert runner.active_task is None
    assert executed == ["s1"]  # s2 nunca executou
