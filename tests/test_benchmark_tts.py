"""Testes unitários leves do script `packaging/benchmark_tts.py` (sem downloads)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def _load_module():
    path = Path(__file__).resolve().parent.parent / "packaging" / "benchmark_tts.py"
    spec = importlib.util.spec_from_file_location("benchmark_tts", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["benchmark_tts"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_parse_args_and_unavailable_engine(tmp_path: Path):
    mod = _load_module()
    args = mod.parse_args(
        ["--engines", "pipoca,qwen3_tts", "--out-dir", str(tmp_path), "--qwen-instruct", "voz alegre"]
    )
    assert args.engines == "pipoca,qwen3_tts"
    assert args.out_dir == str(tmp_path)
    assert args.qwen_instruct == "voz alegre"

    res = mod.run_engine_benchmark(
        "qwen3_tts",
        None,
        tmp_path,
        unavailable_reason="qwen-tts ausente",
    )
    assert res.status == "unavailable"
    assert "ausente" in res.reason


def test_fake_adapter_generates_five_wavs_summary_and_table(tmp_path: Path):
    mod = _load_module()

    def _fake_loader():
        def _synth(_text: str):
            # 0.25s de silêncio em 16kHz
            return [0.0] * 4000, 16000

        return _synth

    res = mod.run_engine_benchmark("fake_tts", _fake_loader, tmp_path)
    assert res.status == "ok"
    assert res.phrases is not None and len(res.phrases) == 5
    assert res.total_audio_s > 1.0
    assert res.avg_latency_s >= 0.0
    assert res.rtf >= 0.0

    for pid, _ in mod.BENCHMARK_PHRASES:
        wav_file = tmp_path / "fake_tts" / f"{pid}.wav"
        assert wav_file.is_file() and wav_file.stat().st_size > 44

    table = mod.format_summary_table([res])
    assert "fake_tts" in table
    assert "RTF" in table

    summary_path = tmp_path / "summary.json"
    summary_path.write_text(json.dumps({"engine": res.engine, "rtf": res.rtf}), encoding="utf-8")
    assert summary_path.is_file()
