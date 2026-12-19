"""Run with .venv/Scripts/python.exe packaging/benchmark_whisper.py on Windows.

Use only local Whisper weights. SAPI generates the same in-memory PCM for
all workers. A separate process per mode isolates native CUDA failures.
"""

import argparse
import io
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import unicodedata
import zipfile

os.environ["HF_HUB_OFFLINE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

COMMANDS = (
    "Que horas são agora?",
    "Abra o navegador.",
    "Aumente o volume.",
    "Minimize a janela atual.",
    "Pesquise previsão do tempo em São Paulo.",
    "Toque música no Spotify.",
)
MODES = ("cpu:int8", "auto:auto", "cuda:float16", "cuda:int8_float16", "cuda:int8_float32", "cuda:int8")


def normalize(text):
    folded = unicodedata.normalize("NFD", text.casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", plain))


def samples():
    from win32com.client import Dispatch

    voice = Dispatch("SAPI.SpVoice")
    voices = list(voice.GetVoices("Language=416"))
    if not voices:
        raise RuntimeError("SAPI pt-BR indisponível")
    voice.Voice = next((v for v in voices if "Maria" in v.GetDescription()), voices[0])
    print("SAPI:", voice.Voice.GetDescription(), flush=True)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for i, text in enumerate(COMMANDS):
            stream = Dispatch("SAPI.SpMemoryStream")
            fmt = Dispatch("SAPI.SpAudioFormat")
            fmt.Type = 18  # SAFT16kHz16BitMono
            stream.Format = fmt
            voice.AudioOutputStream = stream
            voice.Speak(text)
            archive.writestr(str(i), bytes(stream.GetData()))
    return data.getvalue()


def measure(args):
    from panda.audio.base import AudioResult
    from panda.stt.faster_whisper_stt import FasterWhisperSTT

    device, precision = args.worker.split(":")
    if device == "cuda":
        from panda.stt.cuda_runtime import prepare_cuda_runtime

        prepare_cuda_runtime()
        import ctranslate2
        if precision not in ctranslate2.get_supported_compute_types(device):
            print(args.worker, "indisponível")
            return
    with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as archive:
        clips = [AudioResult(pcm_bytes=archive.read(str(i))) for i in range(len(COMMANDS))]
    engine = FasterWhisperSTT(model_size=str(args.model), device=device, compute_type=precision)
    start = time.perf_counter()
    engine.transcribe(clips[0])
    print(f"{args.worker} -> {engine.effective_device}/{engine.effective_compute_type} "
          f"aquecimento {(time.perf_counter()-start):.3f}s", flush=True)
    elapsed = []
    matches = 0
    for _ in range(args.rounds):
        for ref, clip in zip(COMMANDS, clips):
            start = time.perf_counter()
            actual = engine.transcribe(clip).text
            elapsed.append((time.perf_counter() - start) * 1000)
            ok = normalize(actual) == normalize(ref)
            matches += int(ok)
            print(f"{elapsed[-1]:.0f}ms {'OK' if ok else 'DIF'} {ref!r} -> {actual!r}")
    print(f"{args.worker} mediana {statistics.median(elapsed):.0f}ms "
          f"média {statistics.mean(elapsed):.0f}ms acertos {matches}/{len(elapsed)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, help="Local faster-whisper-small directory")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--worker", choices=MODES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if args.worker:
        measure(args)
        return
    if not args.model:
        from huggingface_hub import snapshot_download
        args.model = Path(snapshot_download("Systran/faster-whisper-small", local_files_only=True))
    for name in ("model.bin", "config.json", "tokenizer.json"):
        if not (args.model / name).is_file():
            parser.error(f"Missing local file {args.model / name}")
    print("Modelo:", args.model)
    data = samples()
    failed = []
    for mode in MODES:
        result = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", mode, "--model", str(args.model),
             "--rounds", str(args.rounds)], input=data,
        )
        if result.returncode:
            failed.append((mode, result.returncode))
    if failed:
        raise SystemExit(f"Falhas: {failed}")


if __name__ == "__main__":
    main()
