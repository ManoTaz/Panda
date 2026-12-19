"""Black-box unit tests for FunctionRegistry, ConfirmationGate, and security guards."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry, panda_action
from panda.registry.schema import (
    ActionNotFoundError,
    ActionResult,
    ActionValidationError,
    RegistryError,
    SafetyLevel,
    ToolCall,
)
from panda.registry.security import (
    ConfirmationGate,
    is_blocked_shell_interpreter,
    is_protected_system_process,
    validate_executable_path,
    validate_http_url,
    validate_safe_open_path,
)


class _SampleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(..., min_length=1)
    force: bool = False


def test_decorator_registration_and_export_ollama_tools(registry: FunctionRegistry) -> None:
    @panda_action(
        name="sample_action",
        description="Executa ação de exemplo.",
        args_model=_SampleArgs,
        registry=registry,
        safety_level=SafetyLevel.MODERATE,
        category="core",
    )
    def handle_sample(args: _SampleArgs) -> ActionResult:
        return ActionResult(success=True, message=f"ok:{args.target}")

    # Standalone decorator without registry -> register_decorated
    @panda_action(
        name="second_action",
        description="Segunda ação.",
        args_model=_SampleArgs,
        category="system",
    )
    def handle_second(args: _SampleArgs) -> ActionResult:
        return ActionResult(success=True, message=args.target)

    registry.register_decorated(handle_second)

    assert "sample_action" in registry
    assert "second_action" in registry
    assert len(registry) == 2
    assert [s.name for s in registry.list_specs(category="system")] == ["second_action"]

    tools = registry.export_ollama_tools()
    assert len(tools) == 2
    first_tool = tools[0]
    assert first_tool["type"] == "function"
    assert first_tool["function"]["name"] == "sample_action"
    assert first_tool["function"]["description"] == "Executa ação de exemplo."
    params = first_tool["function"]["parameters"]
    assert params["additionalProperties"] is False
    assert "target" in params["properties"]
    assert "force" in params["properties"]

    # Duplicate registration without overwrite must fail
    with pytest.raises(RegistryError):
        registry.register(
            name="sample_action",
            description="Dup",
            args_model=_SampleArgs,
            handler=handle_sample,
        )


def test_validate_call_rejects_unknown_action_and_invalid_arguments(
    registry: FunctionRegistry,
) -> None:
    registry.register(
        name="ping_host",
        description="Ping",
        args_model=_SampleArgs,
        handler=lambda args: ActionResult(success=True, message=args.target),
    )

    with pytest.raises(ActionNotFoundError):
        registry.validate_call("non_existent_action", {"target": "x"})

    # Extra unexpected argument
    with pytest.raises(ActionValidationError):
        registry.validate_call("ping_host", {"target": "abc", "unexpected": 123})

    # Missing required argument / empty / wrong type / None payload
    with pytest.raises(ActionValidationError):
        registry.validate_call("ping_host", {})

    with pytest.raises(ActionValidationError):
        registry.validate_call("ping_host", {"target": ""})

    with pytest.raises(ActionValidationError):
        registry.validate_call("ping_host", None)

    spec, validated = registry.validate_call("ping_host", {"target": "ok", "force": True})
    assert spec.name == "ping_host"
    assert validated.target == "ok"
    assert validated.force is True


def test_needs_confirmation_flags_and_predicate(registry: FunctionRegistry) -> None:
    safe_spec = registry.register(
        name="safe_op",
        description="Safe",
        args_model=_SampleArgs,
        handler=lambda a: ActionResult(success=True, message="ok"),
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
    )
    destructive_spec = registry.register(
        name="wipe_op",
        description="Destructive",
        args_model=_SampleArgs,
        handler=lambda a: ActionResult(success=True, message="ok"),
        safety_level=SafetyLevel.DESTRUCTIVE,
    )
    explicit_spec = registry.register(
        name="close_op",
        description="Always confirm",
        args_model=_SampleArgs,
        handler=lambda a: ActionResult(success=True, message="ok"),
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=True,
    )
    predicate_spec = registry.register(
        name="conditional_op",
        description="Predicate",
        args_model=_SampleArgs,
        handler=lambda a: ActionResult(success=True, message="ok"),
        safety_level=SafetyLevel.MODERATE,
        confirmation_predicate=lambda args: bool(args.force),
    )

    assert registry.needs_confirmation(safe_spec, _SampleArgs(target="a")) is False
    assert registry.needs_confirmation(destructive_spec, _SampleArgs(target="a")) is True
    assert registry.needs_confirmation(explicit_spec, _SampleArgs(target="a", force=False)) is True
    assert registry.needs_confirmation(predicate_spec, _SampleArgs(target="a", force=False)) is False
    assert registry.needs_confirmation(predicate_spec, _SampleArgs(target="a", force=True)) is True


def test_confirmation_gate_ttl_expiration_and_resolve() -> None:
    now = [100.0]
    gate = ConfirmationGate(ttl_seconds=30, clock=lambda: now[0])

    pending = gate.create(
        action_name="shutdown_computer",
        arguments={"delay_seconds": 0},
        prompt="Confirmar desligamento?",
        safety_level=SafetyLevel.DESTRUCTIVE,
        remaining_calls=[ToolCall(name="get_datetime", arguments={})],
    )
    assert gate.get_active() is pending

    # Wrong token does not consume pending
    assert gate.resolve("wrong-token", True) is None
    assert gate.get_active() is pending

    # Advance past TTL -> active becomes None and pop_expired yields it once
    now[0] = 130.0
    assert gate.get_active() is None
    expired = gate.pop_expired()
    assert expired is not None
    assert expired.token == pending.token
    assert gate.pop_expired() is None

    # Active confirmation resolves and clears on valid token
    pending2 = gate.create(
        action_name="restart_computer",
        arguments={},
        prompt="Confirmar reinício?",
        safety_level=SafetyLevel.DESTRUCTIVE,
    )
    now[0] = 145.0
    resolved = gate.resolve(pending2.token, True)
    assert resolved is not None
    assert resolved.action_name == "restart_computer"
    assert gate.get_active() is None


@pytest.mark.parametrize(
    ("phrase", "expected_aff", "expected_neg"),
    [
        ("sim", True, False),
        ("Sim!", True, False),
        ("pode fazer", True, False),
        ("Confirmo.", True, False),
        ("com certeza", True, False),
        ("não", False, True),
        ("Nao!", False, True),
        ("cancela", False, True),
        ("deixa quieto", False, True),
        ("aborta", False, True),
        ("talvez depois", False, False),
        ("que horas são?", False, False),
    ],
)
def test_confirmation_gate_ptbr_phrases(
    phrase: str,
    expected_aff: bool,
    expected_neg: bool,
) -> None:
    assert ConfirmationGate.is_affirmative_ptbr(phrase) is expected_aff
    assert ConfirmationGate.is_negative_ptbr(phrase) is expected_neg


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://github.com/openai", "https://github.com/openai"),
        ("http://example.com/path?q=1", "http://example.com/path?q=1"),
        ("github.com", "https://github.com"),
        ("localhost:11434/api/chat", "https://localhost:11434/api/chat"),
    ],
)
def test_validate_http_url_accepts_safe_urls(raw_url: str, expected: str) -> None:
    assert validate_http_url(raw_url) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "file:///C:/Windows/System32/calc.exe",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "",
        "   ",
        "https://evil site.com",
    ],
)
def test_validate_http_url_blocks_dangerous_schemes(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_http_url(bad_url)


@pytest.mark.parametrize(
    "unc_path",
    [
        r"\\server\share\doc.txt",
        r"\\192.168.1.10\c$\secret.txt",
        "//server/share/doc.txt",
    ],
)
def test_validate_safe_open_path_blocks_unc_paths(unc_path: str) -> None:
    with pytest.raises(ValueError):
        validate_safe_open_path(unc_path)


@pytest.mark.parametrize(
    "ext",
    [".exe", ".bat", ".ps1", ".cmd", ".lnk", ".vbs", ".js", ".msi", ".hta", ".scr"],
)
def test_validate_safe_open_path_blocks_executable_extensions(tmp_path: Path, ext: str) -> None:
    dangerous_file = tmp_path / f"payload{ext}"
    dangerous_file.write_text("dummy", encoding="utf-8")

    with pytest.raises(ValueError):
        validate_safe_open_path(str(dangerous_file))


def test_validate_safe_open_path_allows_existing_safe_file_and_dir(tmp_path: Path) -> None:
    doc = tmp_path / "notas.txt"
    doc.write_text("olá panda", encoding="utf-8")

    assert validate_safe_open_path(str(doc)) == doc.resolve()
    assert validate_safe_open_path(str(tmp_path)) == tmp_path.resolve()

    with pytest.raises(FileNotFoundError):
        validate_safe_open_path(str(tmp_path / "inexistente.txt"))


@pytest.mark.parametrize(
    ("target", "expected_blocked"),
    [
        ("cmd.exe", True),
        ("cmd", True),
        (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", True),
        ("pwsh.exe", True),
        ("wscript.exe", True),
        ("cscript.exe", True),
        ("mshta.exe", True),
        ("rundll32.exe", True),
        ("regsvr32.exe", True),
        ("bash.exe", True),
        ("wsl.exe", True),
        (r"C:\Program Files\Spotify\Spotify.exe", False),
        ("notepad.exe", False),
    ],
)
def test_is_blocked_shell_interpreter(target: str, expected_blocked: bool) -> None:
    assert is_blocked_shell_interpreter(target) is expected_blocked


def test_validate_executable_path_guards(tmp_path: Path) -> None:
    app_exe = tmp_path / "meu_app.exe"
    app_exe.write_bytes(b"MZ")

    assert validate_executable_path(str(app_exe)) == app_exe.resolve()
    assert validate_executable_path(f'"{app_exe}"') == app_exe.resolve()

    # Rejects embedded args, shell operators, blocked interpreters, non-exe
    with pytest.raises(ValueError):
        validate_executable_path(f'"{app_exe}" --flag')
    with pytest.raises(ValueError):
        validate_executable_path(f"{app_exe} && calc.exe")
    with pytest.raises(ValueError):
        validate_executable_path(r"\\server\share\app.exe")
    with pytest.raises(ValueError):
        validate_executable_path("powershell.exe")

    bad_script = tmp_path / "run.ps1"
    bad_script.write_text("echo 1", encoding="utf-8")
    with pytest.raises(ValueError):
        validate_executable_path(str(bad_script))


@pytest.mark.parametrize(
    ("name_or_pid", "expected"),
    [
        ("System", True),
        ("Idle", True),
        ("csrss.exe", True),
        ("wininit.exe", True),
        ("lsass.exe", True),
        ("smss.exe", True),
        ("services.exe", True),
        ("winlogon.exe", True),
        (r"C:\Windows\System32\csrss.exe", True),
        (0, True),
        (4, True),
        ("notepad.exe", False),
        ("spotify.exe", False),
    ],
)
def test_is_protected_system_process(name_or_pid: str | int, expected: bool) -> None:
    assert is_protected_system_process(name_or_pid) is expected


def test_is_protected_system_process_by_pid_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "panda.registry.security.psutil.Process",
        lambda pid: SimpleNamespace(name=lambda: "lsass.exe" if pid == 999 else "notepad.exe"),
    )
    assert is_protected_system_process(999) is True
    assert is_protected_system_process(1234) is False
