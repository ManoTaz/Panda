"""Benchmark comparativo de vozes TTS em pt-BR (Fase 5.2 — Parte 1).

Como rodar:
  1) Kokoro (Pipoca Original + pf_dora) no ambiente padrão:
     .venv\\Scripts\\python.exe packaging\\benchmark_tts.py --engines pipoca,kokoro_dora
  2) Qwen3-TTS VoiceDesign no ambiente dedicado (.venv-tts):
     .venv-tts\\Scripts\\python.exe packaging\\benchmark_tts.py --engines qwen3_tts
  3) Rodar tudo o que estiver instalado no ambiente atual:
     python packaging\\benchmark_tts.py --engines auto
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

DEFAULT_QWEN_INSTRUCT = (
    "Jovem voz feminina brasileira, alegre, expressiva, levemente animada e natural, "
    "com dicção clara."
)

BENCHMARK_PHRASES: list[tuple[str, str]] = [
    ("01_saudacao", "Oi! Que bom te ver de novo. Em que eu posso te ajudar hoje?"),
    ("02_pergunta", "Hmm, você quer que eu salve esse resumo numa nova nota ou só mostre na tela?"),
    ("03_informativa", "Pronto! Encontrei 3 arquivos recentes e 2 lembretes pendentes para hoje às 19:30."),
    ("04_modo_foco", "Ei, você não tava focado em estudar Godot? Volta lá antes que eu feche essa aba, hein!"),
    ("05_alerta_neutro", "Atenção: esta ação altera configurações do sistema. Confirme para continuar."),
]

ALL_ENGINES: tuple[str, ...] = ("pipoca", "kokoro_dora", "qwen3_tts", "chatterbox")


@dataclass
class PhraseMetric:
    phrase_id: str
    gen_time_s: float
    audio_duration_s: float
    sample_rate: int
    wav_path: str


@dataclass
class EngineBenchmarkResult:
    engine: str
    status: str  # "ok" | "unavailable" | "error"
    reason: str = ""
    load_time_s: float = 0.0
    avg_latency_s: float = 0.0
    total_gen_s: float = 0.0
    total_audio_s: float = 0.0
    rtf: float = 0.0
    peak_vram_mb: float | None = None
    phrases: list[PhraseMetric] | None = None


def _default_data_dir() -> Path:
    env_dir = os.environ.get("PANDA_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "Panda"
    return Path.home() / "AppData" / "Local" / "Panda"


def _write_wav(path: Path, samples: Any, sample_rate: int) -> float:
    """Salva array float/int16 em WAV mono PCM16 e retorna a duração em segundos."""
    import struct

    path.parent.mkdir(parents=True, exist_ok=True)
    # Suporta lista Python, numpy array ou tensor torch sem exigir numpy globalmente.
    if hasattr(samples, "detach"):
        samples = samples.detach().cpu().float().numpy()
    if hasattr(samples, "reshape"):
        samples = samples.reshape(-1)
    if hasattr(samples, "tolist"):
        seq = samples.tolist()
    else:
        seq = list(samples)

    if seq and isinstance(seq[0], float):
        pcm = [max(-32767, min(32767, int(v * 32767.0))) for v in seq]
    else:
        pcm = [max(-32767, min(32767, int(v))) for v in seq]

    raw = struct.pack(f"<{len(pcm)}h", *pcm) if pcm else b""
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(raw)
    return len(pcm) / float(sample_rate) if sample_rate > 0 else 0.0


def _peak_vram_mb() -> float | None:
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
    except Exception:
        pass
    return None


def _reset_vram() -> None:
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
    except Exception:
        pass


def _resolve_device(requested: str) -> str:
    req = (requested or "auto").strip().casefold()
    if req in {"cuda", "cpu"}:
        return req
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _make_kokoro_adapter(voice: str, data_dir: Path | None) -> tuple[Callable[[], Any] | None, str]:
    if importlib.util.find_spec("kokoro_onnx") is None:
        return None, "kokoro-onnx não está instalado neste ambiente."
    repo_src = Path(__file__).resolve().parent.parent / "src"
    if str(repo_src) not in sys.path:
        sys.path.insert(0, str(repo_src))
    from panda.tts.kokoro_tts import KokoroTTSEngine

    resolved_data = data_dir or _default_data_dir()
    engine = KokoroTTSEngine(data_dir=resolved_data, voice=voice, lang="pt-br", speed=1.0)
    if not engine.is_available():
        return None, f"Modelos Kokoro não encontrados em {resolved_data / 'models' / 'kokoro'}."

    def _loader():
        kokoro = engine._get_kokoro()

        def _synth(text: str) -> tuple[Any, int]:
            return engine._synthesize(kokoro, text)

        return _synth

    return _loader, ""


def _make_qwen3_adapter(device: str, instruct: str) -> tuple[Callable[[], Any] | None, str]:
    if importlib.util.find_spec("qwen_tts") is None:
        return None, "qwen-tts não está instalado neste ambiente (use o .venv-tts)."
    if importlib.util.find_spec("torch") is None:
        return None, "PyTorch não está instalado neste ambiente."

    resolved_device = _resolve_device(device)

    def _loader():
        import torch  # type: ignore[import-not-found]
        from qwen_tts import Qwen3TTSModel  # type: ignore[import-not-found]

        dtype = torch.bfloat16 if resolved_device == "cuda" else torch.float32
        device_map = "cuda:0" if resolved_device == "cuda" else "cpu"
        model = Qwen3TTSModel.from_pretrained(
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
            device_map=device_map,
            dtype=dtype,
            attn_implementation="sdpa",
        )

        def _synth(text: str) -> tuple[Any, int]:
            wavs, sr = model.generate_voice_design(
                text=text,
                language="Portuguese",
                instruct=instruct,
            )
            audio = wavs[0] if isinstance(wavs, (list, tuple)) else wavs
            return audio, int(sr)

        return _synth

    return _loader, ""


def _make_chatterbox_adapter(device: str) -> tuple[Callable[[], Any] | None, str]:
    if importlib.util.find_spec("chatterbox") is None:
        return None, "chatterbox não está instalado neste ambiente."
    resolved_device = _resolve_device(device)

    def _loader():
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # type: ignore[import-not-found]

        model = ChatterboxMultilingualTTS.from_pretrained(device=resolved_device)
        sr = int(getattr(model, "sr", 24000))

        def _synth(text: str) -> tuple[Any, int]:
            wav = model.generate(text, language_id="pt")
            return wav, sr

        return _synth

    return _loader, ""


def run_engine_benchmark(
    engine_name: str,
    loader: Callable[[], Callable[[str], tuple[Any, int]]] | None,
    out_dir: Path,
    *,
    unavailable_reason: str = "",
    phrases: list[tuple[str, str]] | None = None,
) -> EngineBenchmarkResult:
    if loader is None:
        return EngineBenchmarkResult(
            engine=engine_name,
            status="unavailable",
            reason=unavailable_reason or "Dependência não instalada.",
        )

    items = phrases if phrases is not None else BENCHMARK_PHRASES
    _reset_vram()
    try:
        t0 = time.perf_counter()
        synth_fn = loader()
        load_time = time.perf_counter() - t0
    except Exception as exc:
        return EngineBenchmarkResult(engine=engine_name, status="error", reason=f"Falha ao carregar: {exc}")

    metrics: list[PhraseMetric] = []
    total_gen = 0.0
    total_audio = 0.0
    engine_dir = out_dir / engine_name

    for pid, text in items:
        try:
            g0 = time.perf_counter()
            samples, sr = synth_fn(text)
            gen_s = time.perf_counter() - g0
            wav_path = engine_dir / f"{pid}.wav"
            dur_s = _write_wav(wav_path, samples, int(sr))
        except Exception as exc:
            return EngineBenchmarkResult(
                engine=engine_name,
                status="error",
                reason=f"Falha na frase '{pid}': {exc}",
                load_time_s=round(load_time, 3),
            )
        total_gen += gen_s
        total_audio += dur_s
        metrics.append(
            PhraseMetric(
                phrase_id=pid,
                gen_time_s=round(gen_s, 3),
                audio_duration_s=round(dur_s, 3),
                sample_rate=int(sr),
                wav_path=str(wav_path),
            )
        )

    avg_lat = (total_gen / len(metrics)) if metrics else 0.0
    rtf = (total_gen / total_audio) if total_audio > 0 else 0.0
    return EngineBenchmarkResult(
        engine=engine_name,
        status="ok",
        load_time_s=round(load_time, 3),
        avg_latency_s=round(avg_lat, 3),
        total_gen_s=round(total_gen, 3),
        total_audio_s=round(total_audio, 3),
        rtf=round(rtf, 3),
        peak_vram_mb=_peak_vram_mb(),
        phrases=metrics,
    )


def format_summary_table(results: list[EngineBenchmarkResult]) -> str:
    header = f"{'Engine':<14} {'Status':<12} {'Load(s)':>8} {'Avg(s)':>8} {'Audio(s)':>9} {'RTF':>7} {'VRAM(MB)':>9}"
    sep = "-" * len(header)
    lines = [header, sep]
    for r in results:
        vram = f"{r.peak_vram_mb:.1f}" if r.peak_vram_mb is not None else "—"
        if r.status != "ok":
            lines.append(f"{r.engine:<14} {r.status:<12} {'—':>8} {'—':>8} {'—':>9} {'—':>7} {'—':>9}  {r.reason}")
        else:
            lines.append(
                f"{r.engine:<14} {r.status:<12} {r.load_time_s:>8.2f} {r.avg_latency_s:>8.2f} "
                f"{r.total_audio_s:>9.2f} {r.rtf:>7.2f} {vram:>9}"
            )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark comparativo de vozes TTS em pt-BR.")
    parser.add_argument(
        "--engines",
        default="auto",
        help="Lista separada por vírgula: pipoca,kokoro_dora,qwen3_tts,chatterbox ou auto.",
    )
    parser.add_argument(
        "--out-dir",
        default=str(Path(tempfile.gettempdir()) / "panda_tts_benchmark"),
        help="Diretório de saída dos arquivos .wav e summary.json.",
    )
    parser.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    parser.add_argument("--qwen-instruct", default=DEFAULT_QWEN_INSTRUCT)
    parser.add_argument("--data-dir", default=None, help="Pasta de dados do Panda para modelos Kokoro.")
    return parser.parse_args(argv)


def _resolve_requested_engines(raw: str) -> list[str]:
    clean = (raw or "auto").strip().casefold()
    if clean == "auto":
        return list(ALL_ENGINES)
    chosen = [item.strip() for item in clean.split(",") if item.strip()]
    return [c for c in chosen if c in ALL_ENGINES]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(args.data_dir) if args.data_dir else None

    engines = _resolve_requested_engines(args.engines)
    results: list[EngineBenchmarkResult] = []
    for name in engines:
        if name == "pipoca":
            loader, reason = _make_kokoro_adapter("Pipoca Original", data_dir)
        elif name == "kokoro_dora":
            loader, reason = _make_kokoro_adapter("pf_dora", data_dir)
        elif name == "qwen3_tts":
            loader, reason = _make_qwen3_adapter(args.device, args.qwen_instruct)
        elif name == "chatterbox":
            loader, reason = _make_chatterbox_adapter(args.device)
        else:
            loader, reason = None, f"Motor desconhecido: {name}"
        results.append(run_engine_benchmark(name, loader, out_dir, unavailable_reason=reason))

    summary_path = out_dir / "summary.json"
    summary_path.write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(format_summary_table(results))
    print(f"\nArquivos .wav e summary.json salvos em: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
