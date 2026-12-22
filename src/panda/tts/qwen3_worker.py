"""Worker persistente NDJSON para Qwen3-TTS (VoiceDesign e 0.6B-Base Voice Clone).

Protocolo linha-a-linha em stdin/stdout (stdout reservado exclusivamente a JSON):
  -> {"cmd": "ping"}
  <- {"ok": true, "ready": true, "device": "..."}

  -> {"cmd": "warmup", "ref_audio": "...", "ref_text": "..."}
  <- {"ok": true, "ready": true, "device": "...", "clone_prompt_cached": true}

  -> {"cmd": "synthesize", "text": "...", "instruct": "...", "ref_audio": "...", "ref_text": "...", "out_wav": "..."}
  <- {"ok": true, "out_wav": "...", "sample_rate": 24000}

  -> {"cmd": "quit"}
  <- {"ok": true, "bye": true}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_PROTO_OUT = sys.stdout


def _emit(payload: dict[str, Any]) -> None:
    _PROTO_OUT.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _PROTO_OUT.flush()


def _resolve_device(requested: str) -> str:
    req = (requested or "auto").strip().casefold()
    if req in {"cuda:0", "cuda", "cpu"}:
        return "cuda:0" if req == "cuda" else req
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return "cuda:0"
    except Exception:
        pass
    return "cpu"


def _load_model(model_id: str, device: str) -> Any:
    import torch  # type: ignore[import-not-found]
    from qwen_tts import Qwen3TTSModel  # type: ignore[import-not-found]

    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
    return Qwen3TTSModel.from_pretrained(
        model_id,
        device_map=device,
        dtype=dtype,
        attn_implementation="sdpa",
    )


def main(argv: list[str] | None = None) -> int:
    # Redireciona prints/warnings de bibliotecas (flash-attn, sox, tqdm) para stderr
    # para manter o protocolo NDJSON em `_PROTO_OUT` 100% puro.
    sys.stdout = sys.stderr
    parser = argparse.ArgumentParser(description="Worker persistente Qwen3-TTS NDJSON.")
    parser.add_argument("--model-id", default="Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--default-instruct", default="")
    parser.add_argument("--ref-audio", default="")
    parser.add_argument("--ref-text", default="")
    args = parser.parse_args(argv)

    device = _resolve_device(args.device)
    model: Any = None
    clone_prompt_cache: dict[tuple[str, str], Any] = {}

    def _ensure_model() -> Any:
        nonlocal model
        if model is None:
            model = _load_model(args.model_id, device)
        return model

    def _get_clone_prompt(loaded: Any, ref_audio: str, ref_text: str) -> Any:
        key = (ref_audio, ref_text)
        if key in clone_prompt_cache:
            return clone_prompt_cache[key]
        create_fn = getattr(loaded, "create_voice_clone_prompt", None)
        if not callable(create_fn):
            return None
        kwargs: dict[str, Any] = {"ref_audio": ref_audio}
        if ref_text:
            kwargs["ref_text"] = ref_text
        else:
            kwargs["x_vector_only_mode"] = True
        prompt = create_fn(**kwargs)
        clone_prompt_cache[key] = prompt
        return prompt

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _emit({"ok": False, "error": f"JSON inválido: {exc}"})
            continue

        cmd = str(msg.get("cmd") or "").strip().casefold()
        if cmd == "ping":
            _emit({"ok": True, "ready": model is not None, "device": device})
            continue

        if cmd == "quit":
            _emit({"ok": True, "bye": True})
            return 0

        if cmd == "unload":
            import gc

            model = None
            clone_prompt_cache.clear()
            gc.collect()
            try:
                import torch  # type: ignore[import-not-found]

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            _emit({"ok": True, "ready": False, "unloaded": True})
            continue

        if cmd == "warmup":
            try:
                loaded = _ensure_model()
                ref_audio = str(msg.get("ref_audio") or args.ref_audio or "").strip()
                ref_text = str(msg.get("ref_text") or args.ref_text or "").strip()
                cached = False
                if ref_audio and Path(ref_audio).is_file():
                    cached = _get_clone_prompt(loaded, ref_audio, ref_text) is not None
                _emit({"ok": True, "ready": True, "device": device, "clone_prompt_cached": cached})
            except Exception as exc:
                _emit({"ok": False, "error": str(exc)})
            continue

        if cmd == "synthesize":
            text = str(msg.get("text") or "").strip()
            instruct = str(msg.get("instruct") or args.default_instruct or "").strip()
            ref_audio = str(msg.get("ref_audio") or args.ref_audio or "").strip()
            ref_text = str(msg.get("ref_text") or args.ref_text or "").strip()
            out_wav = str(msg.get("out_wav") or "").strip()
            if not text or not out_wav:
                _emit({"ok": False, "error": "Campos 'text' e 'out_wav' são obrigatórios."})
                continue
            try:
                import soundfile as sf  # type: ignore[import-not-found]
                import torch  # type: ignore[import-not-found]

                loaded = _ensure_model()
                use_clone = (
                    ("base" in args.model_id.casefold() or bool(ref_audio))
                    and bool(ref_audio)
                    and Path(ref_audio).is_file()
                )
                with torch.inference_mode():
                    if use_clone:
                        prompt = _get_clone_prompt(loaded, ref_audio, ref_text)
                        if prompt is not None:
                            wavs, sr = loaded.generate_voice_clone(
                                text=text,
                                language="Portuguese",
                                voice_clone_prompt=prompt,
                            )
                        else:
                            wavs, sr = loaded.generate_voice_clone(
                                text=text,
                                language="Portuguese",
                                ref_audio=ref_audio,
                                ref_text=ref_text or None,
                            )
                    else:
                        wavs, sr = loaded.generate_voice_design(
                            text=text,
                            language="Portuguese",
                            instruct=instruct,
                        )
                audio = wavs[0] if isinstance(wavs, (list, tuple)) else wavs
                target = Path(out_wav)
                target.parent.mkdir(parents=True, exist_ok=True)
                sf.write(str(target), audio, int(sr))
                _emit({"ok": True, "out_wav": str(target), "sample_rate": int(sr)})
            except Exception as exc:
                _emit({"ok": False, "error": str(exc)})
            continue

        _emit({"ok": False, "error": f"Comando desconhecido: {cmd}"})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
