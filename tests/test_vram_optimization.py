"""Testes unitários das otimizações de VRAM (Ollama, Whisper, Qwen3-TTS e free_vram)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

from panda.actions.system import register_system_actions
from panda.ai.base import InterpretationContext
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.stt.faster_whisper_stt import FasterWhisperSTT
from panda.tts.qwen3_tts import Qwen3TTSEngine


def test_ollama_sends_num_ctx_keep_alive_and_unload_model():
    seen: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Oi!"}})

    interp = OllamaInterpreter(
        base_url="http://127.0.0.1:11434",
        model="gemma4:12b",
        num_ctx=8192,
        keep_alive="2m",
        transport=httpx.MockTransport(_handler),
    )
    ctx = InterpretationContext(user_text="oi")
    interp.interpret(ctx, [])
    assert seen[0]["keep_alive"] == "2m"
    assert seen[0]["options"]["num_ctx"] == 8192

    assert interp.unload_model() is True
    assert seen[1]["keep_alive"] == 0
    assert seen[1]["messages"] == []


def test_whisper_unload_clears_model():
    stt = FasterWhisperSTT(model_size="small", device="cpu", compute_type="int8")
    stt._model = object()
    stt._warmup = object()  # type: ignore[assignment]
    stt.unload()
    assert stt._model is None
    assert stt._warmup is None


def test_qwen3_idle_unload_and_cache_stays_instant(tmp_path: Path):
    class _FakeWorker:
        def __init__(self) -> None:
            self.synth_calls = 0
            self.unload_calls = 0

        def synthesize(self, _text: str, _instruct: str, out_wav: Path, **_kw) -> Path:
            self.synth_calls += 1
            out_wav.parent.mkdir(parents=True, exist_ok=True)
            out_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return out_wav

        def unload(self) -> dict:
            self.unload_calls += 1
            return {"ok": True, "unloaded": True}

        def close(self) -> None:
            pass

    worker = _FakeWorker()
    played: list[Path] = []
    engine = Qwen3TTSEngine(
        worker_client=worker,
        data_dir=tmp_path,
        cache_enabled=True,
        idle_unload_s=1,
        player=lambda p, _ev: played.append(p),
    )
    engine.speak("Prontinho!")
    assert worker.synth_calls == 1
    assert engine.unload_model() is True
    assert worker.unload_calls == 1

    # Mesmo com o modelo descarregado, frase curta em cache toca em 0 ms sem sintetizar!
    engine.speak("Prontinho!")
    assert worker.synth_calls == 1
    assert len(played) == 2

    # Idle timer dispara automaticamente após síntese sem nova fala.
    engine.speak("Outra frase qualquer.")
    assert worker.synth_calls == 2
    time.sleep(1.2)
    assert worker.unload_calls >= 2
    engine.close()


def test_free_vram_action_and_tool_catalog():
    from panda.core.orchestrator import PandaOrchestrator

    called: list[str] = []
    orch = object.__new__(PandaOrchestrator)
    orch.interpreter = SimpleNamespace(unload_model=lambda: called.append("ollama") or True)
    orch.tts_engine = SimpleNamespace(unload_model=lambda: called.append("qwen3") or True)
    orch.stt_engine = SimpleNamespace(unload=lambda: called.append("whisper"))
    msg = orch.free_vram()
    assert called == ["ollama", "qwen3", "whisper"]
    assert "Ollama" in msg and "Qwen3-TTS" in msg and "Whisper" in msg

    reg = FunctionRegistry()
    deps = ActionDependencies(
        config=PandaConfig(),
        db=None,  # type: ignore[arg-type]
        settings_repo=None,  # type: ignore[arg-type]
        apps_repo=None,  # type: ignore[arg-type]
        sites_repo=None,  # type: ignore[arg-type]
        routines_repo=None,  # type: ignore[arg-type]
        history_repo=None,  # type: ignore[arg-type]
        registry=reg,
        confirmation_gate=None,  # type: ignore[arg-type]
        on_free_vram=orch.free_vram,
    )
    register_system_actions(reg, deps)
    assert "free_vram" in reg
    assert reg.get("free_vram").requires_confirmation is False

    tools = [{"function": {"name": s.name}} for s in reg.list_specs()] + [
        {"function": {"name": "change_volume"}},
    ]
    sel = {t["function"]["name"] for t in select_tools("libera a vram da placa de video", tools)}
    assert "free_vram" in sel
    sel_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
    assert "free_vram" not in sel_vol


def test_vram_profiles_keep_alive_default_and_num_gpu():
    from panda.config import resolve_vram_profile

    cfg = PandaConfig()
    assert cfg.ollama_keep_alive == "30s"
    assert cfg.vram_profile == "auto"
    assert cfg.ollama_model == "gemma4:e4b"
    assert cfg.ollama_num_gpu == -1
    assert cfg.ollama_num_ctx == 16384
    assert cfg.whisper_device == "cpu"

    bal = resolve_vram_profile("balanced")
    assert bal["ollama_num_gpu"] == 20 and "ollama_num_ctx" not in bal and bal["whisper_device"] == "cpu"
    gmax = resolve_vram_profile("gpu_max")
    assert gmax["ollama_num_gpu"] == -1 and "ollama_num_ctx" not in gmax and gmax["whisper_device"] == "auto"
    cpu = resolve_vram_profile("cpu_only")
    assert cpu["ollama_num_gpu"] == 0 and "ollama_num_ctx" not in cpu and cpu["whisper_device"] == "cpu"

    seen: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Oi!"}})

    ctx = InterpretationContext(user_text="oi")
    for ng in (20, 0, -1):
        interp = OllamaInterpreter(
            base_url="http://127.0.0.1:11434",
            model="gemma4:12b",
            num_gpu=ng,
            transport=httpx.MockTransport(_handler),
        )
        interp.interpret(ctx, [])

    assert seen[0]["options"]["num_gpu"] == 20
    assert seen[1]["options"]["num_gpu"] == 0
    assert "num_gpu" not in seen[2]["options"]


def test_ollama_keep_alive_zero_int_and_num_gpu_400_retry_and_error_detail():
    from panda.ai.base import DirectReply, InterpretationError

    seen: list[dict] = []

    def _retry_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(400, json={"error": "num_gpu not supported"})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Deu certo!"}})

    interp = OllamaInterpreter(
        base_url="http://127.0.0.1:11434",
        model="gemma4:12b",
        keep_alive="0",
        num_gpu=20,
        transport=httpx.MockTransport(_retry_handler),
    )
    res = interp.interpret(InterpretationContext(user_text="oi"), [])
    assert isinstance(res, DirectReply)
    assert res.message == "Deu certo!"
    assert len(seen) == 2
    assert seen[0]["keep_alive"] == 0 and isinstance(seen[0]["keep_alive"], int)
    assert seen[0]["options"]["num_gpu"] == 20
    assert "num_gpu" not in seen[1]["options"]

    # Erro HTTP >= 400 inclui detalhe real na mensagem.
    err_interp = OllamaInterpreter(
        base_url="http://127.0.0.1:11434",
        model="gemma4:12b",
        num_gpu=-1,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(500, json={"error": "falha interna do runner"})
        ),
    )
    err_res = err_interp.interpret(InterpretationContext(user_text="oi"), [])
    assert isinstance(err_res, InterpretationError)
    assert "HTTP 500" in err_res.message
    assert "falha interna do runner" in err_res.message


def test_main_window_shutdown_calls_free_vram():
    from panda.gui.main_window import MainWindow

    called: list[str] = []
    win = SimpleNamespace(
        _is_shut_down=False,
        _next_turn=SimpleNamespace(stop=lambda: None),
        progress_timer=SimpleNamespace(stop=lambda: None),
        _focus_timer=SimpleNamespace(stop=lambda: None),
        _reminders_timer=SimpleNamespace(stop=lambda: None),
        emergency_key=SimpleNamespace(unregister=lambda: None, remove_filter=lambda: None),
        hotkey_manager=SimpleNamespace(unregister=lambda: None, remove_filter=lambda: None),
        mute_hotkey_manager=SimpleNamespace(unregister=lambda: None, remove_filter=lambda: None),
        conversation_hotkey=SimpleNamespace(unregister=lambda: None, remove_filter=lambda: None),
        wake_listener=SimpleNamespace(stop=lambda: None),
        worker=SimpleNamespace(stop=lambda: None, wait=lambda *_a: True),
        floating_avatar=None,
        tray_icon=None,
        _text_dialogs=[],
        orchestrator=SimpleNamespace(
            emergency_stop=lambda: None,
            on_show_text_window=None,
            on_request_user_input=None,
            on_move_avatar=None,
            on_pause_avatar_motion=None,
            on_resume_avatar_motion=None,
            tts_engine=SimpleNamespace(close=lambda: None),
            free_vram=lambda: called.append("free_vram") or "ok",
        ),
    )
    try:
        MainWindow.shutdown(win)  # type: ignore[arg-type]
    except Exception:
        pass
    assert called == ["free_vram"]
