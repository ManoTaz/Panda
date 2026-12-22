import sys
from types import SimpleNamespace

import pytest

from panda.audio.base import AudioResult
from panda.stt.base import STTUnavailableError
from panda.stt.faster_whisper_stt import FasterWhisperSTT


@pytest.fixture
def runtime(monkeypatch):
    state = SimpleNamespace(
        calls=[], streams=[], options=[], count=1, failure=None,
        supported={"int8_float16", "int8_float32", "float16"},
    )

    class WhisperModel:
        def __init__(self, size, device, compute_type, local_files_only=False):
            state.calls.append((size, device, compute_type, local_files_only))
            self.device = device
            if device == "cuda" and state.failure == "load":
                raise OSError("cublas64_12.dll not found")

        def transcribe(self, stream, **kwargs):
            state.streams.append(stream.read() if hasattr(stream, "read") else stream.tolist())
            state.options.append(kwargs)

            def segments():
                if self.device == "cuda" and state.failure:
                    yield SimpleNamespace(text="descartar")
                    raise RuntimeError(state.failure)
                yield SimpleNamespace(text="ok")

            return segments(), SimpleNamespace(language="pt")

    monkeypatch.setitem(sys.modules, "panda.stt.cuda_runtime", SimpleNamespace(
        prepare_cuda_runtime=lambda: None,
    ))
    monkeypatch.setitem(sys.modules, "ctranslate2", SimpleNamespace(
        get_cuda_device_count=lambda: state.count,
        get_supported_compute_types=lambda device: state.supported,
    ))
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=WhisperModel))
    return state


@pytest.mark.parametrize("count,device,compute", [(0, "cpu", "int8"), (1, "cuda", "int8_float32")])
def test_auto_warmup(runtime, sample_wav_bytes, count, device, compute):
    runtime.count = count
    engine = FasterWhisperSTT("medium", device="auto", beam_size=7)
    engine.warm_up_local()
    assert engine.transcribe(AudioResult.from_wav(sample_wav_bytes)).text == "ok"
    assert (engine.effective_device, engine.effective_compute_type) == (device, compute)
    assert runtime.calls == [("medium", device, compute, True)]
    assert runtime.options[0]["beam_size"] == 7
    assert runtime.options[0]["vad_filter"] is True


@pytest.mark.parametrize("failure", ["load", "CUDA out of memory", "cudnn64_9.dll missing"])
def test_auto_retries_once_and_reuses_cpu(runtime, sample_wav_bytes, failure):
    runtime.failure = failure
    runtime.supported.remove("int8_float32")
    engine = FasterWhisperSTT(device="auto")
    audio = AudioResult.from_wav(sample_wav_bytes)
    for _ in range(2):
        assert engine.transcribe(audio).text == "ok"
    assert runtime.calls == [
        ("small", "cuda", "int8_float16", False),
        ("small", "cpu", "int8", False),
    ]
    assert (engine.effective_device, engine.effective_compute_type) == ("cpu", "int8")
    assert all(stream == sample_wav_bytes for stream in runtime.streams)
    assert len(runtime.streams) == (2 if failure == "load" else 3)
    assert all(opts == runtime.options[0] for opts in runtime.options)


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_explicit_device_preserved(runtime, sample_wav_bytes, device):
    runtime.failure = "CUDA out of memory"
    engine = FasterWhisperSTT(device=device, compute_type="float32")
    audio = AudioResult.from_wav(sample_wav_bytes)
    if device == "cuda":
        with pytest.raises(STTUnavailableError, match="CUDA"):
            engine.transcribe(audio)
    else:
        assert engine.transcribe(audio).text == "ok"
    assert runtime.calls == [("small", device, "float32", False)]


def test_unrelated_error_does_not_disable_gpu(runtime, sample_wav_bytes):
    runtime.failure = "invalid audio"
    engine = FasterWhisperSTT(device="auto")
    with pytest.raises(STTUnavailableError, match="invalid audio"):
        engine.transcribe(AudioResult.from_wav(sample_wav_bytes))
    assert engine.effective_device == "cuda"


@pytest.mark.parametrize("count,expected", [(1, ("cuda", "float16")), (0, ("cpu", "int8"))])
def test_default_device_and_pcm(runtime, tmp_path, count, expected):
    from panda.config import PandaConfig
    from panda.stt.faster_whisper_stt import create_stt_engine

    runtime.count = count
    engine = create_stt_engine(
        PandaConfig(data_dir=tmp_path, whisper_device="auto", whisper_compute_type="auto")
    )
    audio = AudioResult.from_pcm(b"\x00\x80\x00\x00\x00\x40")
    assert engine.transcribe(audio).text == "ok"
    assert runtime.calls[0][1:3] == expected
    assert runtime.streams == [[-1.0, 0.0, 0.5]]
    assert runtime.options[0]["beam_size"] == 5


def test_wake_word_preserves_detection_settings_after_gpu_failure(runtime):
    from panda.audio.wake_word import WakeWordListener

    runtime.failure = "CUDA out of memory"
    listener = WakeWordListener(device="auto", compute_type="auto")
    for _ in range(2):
        assert listener._transcribe_pcm(bytes(320)) == "ok"
    assert runtime.calls == [("tiny", "cuda", "float16", False), ("tiny", "cpu", "int8", False)]
    for opts in runtime.options:
        assert opts["beam_size"] == 2
        assert opts["vad_parameters"] == {"min_silence_duration_ms": 300, "speech_pad_ms": 200}
        assert "panda" in opts["initial_prompt"]
