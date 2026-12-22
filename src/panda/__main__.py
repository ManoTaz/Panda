"""CLI entrypoint for Panda (`python -m panda`)."""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Sequence

from panda.actions.registration import ActionDependencies, register_all_actions
from panda.config import PandaConfig, load_effective_config
from panda.core.orchestrator import AssistantState, PandaOrchestrator, PipelineResult
from panda.logging_setup import setup_logging
from panda.registry.registry import FunctionRegistry
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)


def build_orchestrator(
    *,
    data_dir: Path | None = None,
    silent_mode: bool = False,
) -> tuple[PandaOrchestrator, DatabaseManager]:
    """Bootstrap SQLite, repositories, registry, actions, and PandaOrchestrator."""
    base_config = PandaConfig(data_dir=data_dir) if data_dir is not None else PandaConfig()
    setup_logging(base_config.data_dir)
    if data_dir is not None:
        from panda.ai.personality import load_personality
        load_personality(base_config.data_dir)

    db = DatabaseManager(base_config.db_path)
    db.initialize()

    settings_repo = SettingsRepo(db)
    apps_repo = AppsRepo(db)
    sites_repo = SitesRepo(db)
    routines_repo = RoutinesRepo(db)
    history_repo = HistoryRepo(db)

    effective_config = load_effective_config(base_config, settings_repo)
    registry = FunctionRegistry()
    confirmation_gate = ConfirmationGate(ttl_seconds=effective_config.confirmation_ttl_seconds)

    deps = ActionDependencies(
        config=effective_config,
        db=db,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
    )
    register_all_actions(registry, deps)

    orchestrator = PandaOrchestrator(
        config=effective_config,
        db=db,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        silent_mode=silent_mode,
        action_deps=deps,
    )
    deps.on_free_vram = orchestrator.free_vram
    return orchestrator, db


def _print_result(result: PipelineResult) -> None:
    if result.transcript:
        print(f"Você: {result.transcript}")
    print(f"Panda: {result.message}")


def _handle_pending_tty(orchestrator: PandaOrchestrator, result: PipelineResult, *, speak: bool) -> PipelineResult:
    while (
        result.state in (AssistantState.AWAITING_CONFIRMATION, AssistantState.AWAITING_CLARIFICATION)
        and sys.stdin is not None
        and sys.stdin.isatty()
    ):
        try:
            reply = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            orchestrator.cancel_pending()
            break
        if not reply:
            continue
        result = orchestrator.process_text(reply, source="text", speak=speak)
        _print_result(result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="panda",
        description="Panda — Assistente de voz desktop em português brasileiro para Windows.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--text",
        type=str,
        help="Executa um comando de texto único e encerra.",
    )
    mode_group.add_argument(
        "--voice",
        action="store_true",
        help="Captura um comando de voz do microfone, transcreve e executa.",
    )
    mode_group.add_argument(
        "--gui",
        action="store_true",
        help="Inicia a interface gráfica PySide6 (Milestone 3).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Pasta privada fora do projeto.",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="Desativa saída de voz (TTS) durante a execução CLI.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.add_argument("--choose-data-dir", action="store_true", help="Escolher outra pasta privada pela interface.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.gui or args.choose_data_dir:
        try:
            app_module = importlib.import_module("panda.app")
        except ModuleNotFoundError as exc:
            if exc.name in ("panda.app", "panda"):
                print(
                    "Interface gráfica (panda.app / Milestone 3) ainda não está instalada.",
                    file=sys.stderr,
                )
                return 1
            raise

        entry = getattr(app_module, "main", None) or getattr(app_module, "run_gui", None)
        if entry is None:
            print(
                "Módulo 'panda.app' não expõe função 'main' ou 'run_gui'.",
                file=sys.stderr,
            )
            return 1

        res = entry(data_dir=args.data_dir, choose=args.choose_data_dir)
        return int(res) if isinstance(res, int) else 0

    if args.text is None and not args.voice:
        parser.print_help()
        return 0

    from panda.private_data import select_folder
    try:
        folder = select_folder(args.data_dir, gui=False)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    orchestrator, db = build_orchestrator(
        data_dir=folder,
        silent_mode=args.silent,
    )
    try:
        speak = not args.silent
        if args.text is not None:
            result = orchestrator.process_text(args.text, source="text", speak=speak)
        else:
            result = orchestrator.process_voice_once(speak=speak)

        _print_result(result)
        result = _handle_pending_tty(orchestrator, result, speak=speak)

        if result.status in ("ai_error", "execution_error", "validation_error"):
            return 1
        return 0
    finally:
        try:
            orchestrator.close()
        finally:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
