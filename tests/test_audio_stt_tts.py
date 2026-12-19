"""Black-box unit tests for AudioCapture, STT engines, and TTS fallback chain."""

from __future__ import annotations

import builtins
import io
import sys
import wave
from threading import Event
from pathlib import Path
from types import SimpleNamespace

import pytest

from panda.audio.base import AudioCaptureError, AudioDeviceInfo, AudioResult
from panda.audio.capture import (
    BufferCapture,
    QtAudioCapture,
    SoundDeviceCapture,
    WavBufferCapture,
)
from panda.config import PandaConfig
from panda.stt.base import STTUnavailableError, TranscriptionResult
from panda.stt.faster_whisper_stt import FasterWhisperSTT, MockSTTEngine
from panda.tts import (
    NullTTSEngine,
    PiperTTSEngine,
    TTSResult,
    TTSUnavailableError,
    WindowsSapiTTSEngine,
    create_tts_engine,
)


@pytest.mark.parametrize("cached", [True, False])
def test_whisper_warmup_reuses_local_model_or_falls_back(monkeypatch, cached):
    calls = []
    started, release = Event(), Event()
    model = object()

    def factory(size, *, device, compute_type, local_files_only=False):
        calls.append(local_files_only)
        if local_files_only:
            started.set()
            assert release.wait(3)
            if not cached:
                raise FileNotFoundError
        return model

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=factory))
    engine = FasterWhisperSTT()
    engine.warm_up_local()
    assert started.wait(3)
    engine.warm_up_local()
    release.set()
    assert engine._load_model() is model
    engine.warm_up_local()
    assert engine._load_model() is model
    assert calls == ([True] if cached else [True, False])


def test_buffer_capture_and_wav_buffer_capture_roundtrip(
    sample_pcm_bytes: bytes,
    sample_wav_bytes: bytes,
) -> None:
    assert WavBufferCapture is BufferCapture

    cap = WavBufferCapture()
    devices = cap.list_input_devices()
    assert len(devices) == 1
    assert devices[0].is_default is True

    # Empty queue raises explicit AudioCaptureError
    with pytest.raises(AudioCaptureError):
        cap.capture_utterance()

    cap.push(sample_wav_bytes)
    cap.push(sample_pcm_bytes)

    res1 = cap.capture_utterance()
    assert not res1.is_empty
    assert res1.sample_rate == 16000
    assert res1.to_pcm_bytes() == sample_pcm_bytes

    cap.start_capture()
    res2 = cap.stop_capture()
    assert res2.to_pcm_bytes() == sample_pcm_bytes
    assert res2.to_wav_bytes()[:4] == b"RIFF"


def test_qt_audio_capture_list_input_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_fmt = SimpleNamespace(sampleRate=lambda: 48000)
    fake_dev_default = SimpleNamespace(
        id=lambda: b"dev-0",
        description=lambda: "Microfone Padrão",
        maximumChannelCount=lambda: 2,
        preferredFormat=lambda: fake_fmt,
        isNull=lambda: False,
    )
    fake_dev_secondary = SimpleNamespace(
        id=lambda: b"dev-1",
        description=lambda: "Headset USB",
        maximumChannelCount=lambda: 1,
        preferredFormat=lambda: fake_fmt,
        isNull=lambda: False,
    )
    fake_qt_multimedia = SimpleNamespace(
        QMediaDevices=SimpleNamespace(
            audioInputs=lambda: [fake_dev_default, fake_dev_secondary],
            defaultAudioInput=lambda: fake_dev_default,
        )
    )
    monkeypatch.setattr(
        QtAudioCapture,
        "_import_qt_multimedia",
        staticmethod(lambda: (None, fake_qt_multimedia)),
    )

    qt_cap = QtAudioCapture()
    devices = qt_cap.list_input_devices()
    assert [d.name for d in devices] == ["Microfone Padrão", "Headset USB"]
    assert devices[0].is_default is True
    assert devices[1].is_default is False
    assert devices[0].default_sample_rate == 48000.0


def test_qt_audio_capture_real_list_input_devices_smoke() -> None:
    """Real PySide6.QtMultimedia device listing returns a list of AudioDeviceInfo."""
    qt_cap = QtAudioCapture()
    devices = qt_cap.list_input_devices()
    assert isinstance(devices, list)
    assert all(isinstance(d, AudioDeviceInfo) for d in devices)


def test_sounddevice_capture_errors_when_package_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "sounddevice":
            raise ModuleNotFoundError("No module named 'sounddevice'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delitem(sys.modules, "sounddevice", raising=False)

    cap = SoundDeviceCapture()
    with pytest.raises(AudioCaptureError, match="sounddevice"):
        cap.list_input_devices()

    with pytest.raises(AudioCaptureError, match="sounddevice"):
        cap.capture_utterance()


def test_faster_whisper_stt_raises_explicit_error_when_missing_and_never_fakes(
    monkeypatch: pytest.MonkeyPatch,
    sample_wav_bytes: bytes,
) -> None:
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper":
            raise ModuleNotFoundError("No module named 'faster_whisper'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)

    stt = FasterWhisperSTT(model_size="small", language="pt")
    assert stt.is_available() is False

    # Empty audio yields empty transcription without calling model
    empty_res = stt.transcribe(AudioResult.from_pcm(b""))
    assert empty_res.text == ""

    # Non-empty audio must raise STTUnavailableError (never fake a transcription)
    audio = AudioResult.from_wav(sample_wav_bytes)
    with pytest.raises(STTUnavailableError, match="faster-whisper"):
        stt.transcribe(audio)


def test_faster_whisper_stt_with_mocked_whisper_model(
    monkeypatch: pytest.MonkeyPatch,
    sample_wav_bytes: bytes,
) -> None:
    class _FakeWhisperModel:
        def __init__(self, model_size: str, device: str, compute_type: str) -> None:
            self.init_args = (model_size, device, compute_type)

        def transcribe(self, stream, language: str, vad_filter: bool):
            assert language == "pt"
            assert vad_filter is True
            segments = [
                SimpleNamespace(start=0.0, end=0.8, text=" Que horas", avg_logprob=-0.1),
                SimpleNamespace(start=0.8, end=1.4, text="são? ", avg_logprob=-0.1),
            ]
            info = SimpleNamespace(language="pt", duration=1.4)
            return iter(segments), info

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=_FakeWhisperModel),
    )

    stt = FasterWhisperSTT(model_size="small", language="pt")
    result = stt.transcribe(AudioResult.from_wav(sample_wav_bytes))
    assert result.text == "Que horas são?"
    assert result.language == "pt"
    assert len(result.segments) == 2
    assert result.confidence is not None and 0.0 < result.confidence <= 1.0


def test_mock_stt_engine_modes(sample_wav_bytes: bytes) -> None:
    audio = AudioResult.from_wav(sample_wav_bytes)

    stt_queue = MockSTTEngine(["primeiro comando", "segundo comando"])
    assert stt_queue.transcribe(audio).text == "primeiro comando"
    assert stt_queue.transcribe(audio).text == "segundo comando"
    assert stt_queue.transcribe(audio).text == ""

    stt_callable = MockSTTEngine(
        lambda a: TranscriptionResult(text=f"dur:{a.duration_ms}", language="pt", duration_ms=a.duration_ms)
    )
    res = stt_callable.transcribe(audio)
    assert res.text == f"dur:{audio.duration_ms}"


def test_piper_and_sapi_tts_errors_and_fallback_to_null_tts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # NullTTSEngine
    null_tts = NullTTSEngine()
    null_res = null_tts.speak("Olá")
    assert null_res == TTSResult(spoken=False, backend="null", text="Olá", duration_ms=0)

    # PiperTTSEngine without voice model raises TTSUnavailableError
    piper_missing = PiperTTSEngine(executable=tmp_path / "missing.exe", voice_model=tmp_path / "missing.onnx")
    assert piper_missing.is_available() is False
    with pytest.raises(TTSUnavailableError):
        piper_missing.speak("Teste")

    # PiperTTSEngine succeeds when executable/model exist and subprocess outputs valid WAV
    fake_exe = tmp_path / "piper.exe"
    fake_exe.write_bytes(b"MZ")
    fake_model = tmp_path / "pt_BR.onnx"
    fake_model.write_bytes(b"onnx")
    played_paths: list[Path] = []

    def fake_subprocess_run(cmd, **_kwargs):
        out_idx = cmd.index("--output_file") + 1
        out_wav = Path(cmd[out_idx])
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 1600)
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr("panda.tts.piper_tts.subprocess.run", fake_subprocess_run)
    piper_ok = PiperTTSEngine(
        executable=fake_exe,
        voice_model=fake_model,
        player=lambda p: played_paths.append(p),
    )
    assert piper_ok.is_available() is True
    piper_res = piper_ok.speak("Olá mundo")
    assert piper_res.spoken is True
    assert piper_res.backend == "piper"
    assert piper_res.duration_ms == 100
    assert len(played_paths) == 1

    # WindowsSapiTTSEngine raises TTSUnavailableError on COM failure
    monkeypatch.setattr(
        WindowsSapiTTSEngine,
        "_create_voice",
        staticmethod(lambda: (_ for _ in ()).throw(TTSUnavailableError("COM indisponível"))),
    )
    assert WindowsSapiTTSEngine.is_available() is False
    with pytest.raises(TTSUnavailableError):
        WindowsSapiTTSEngine().speak("Olá")

    # create_tts_engine fallback chain: auto -> piper unavailable -> sapi unavailable -> NullTTSEngine
    cfg_none = PandaConfig(data_dir=tmp_path, tts_backend="none")
    assert isinstance(create_tts_engine(cfg_none), NullTTSEngine)

    cfg_auto = PandaConfig(data_dir=tmp_path, tts_backend="auto")
    engine = create_tts_engine(cfg_auto)
    assert isinstance(engine, NullTTSEngine)

    # When SAPI is available and Piper is not, auto selects WindowsSapiTTSEngine
    monkeypatch.setattr(WindowsSapiTTSEngine, "is_available", classmethod(lambda cls: True))
    assert isinstance(create_tts_engine(cfg_auto), WindowsSapiTTSEngine)
