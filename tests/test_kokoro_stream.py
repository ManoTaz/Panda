import wave
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from pygame import mixer

from panda.tts.kokoro_tts import KokoroTTSEngine, _speech_parts


def test_chunk_boundaries():
    text = "Olá, Dra. Ana! O valor é 3.14. " + "uma palavra " * 30
    parts = list(_speech_parts(text))
    assert parts[:2] == ["Olá, Dra. Ana!", "O valor é 3.14."]
    assert " ".join(parts).split() == text.split()
    assert max(map(len, parts)) <= 120


@pytest.mark.parametrize("interrupt", [False, True])
def test_stream_starts_before_second_inference_and_retains_attack(monkeypatch, tmp_path, interrupt):
    events = []
    channel = Mock()
    channel.get_busy.side_effect = [False, True, False, False, False, False]
    channel.get_queue.return_value = None
    channel.queue.side_effect = lambda sound: events.append("queue")
    buffers = []

    def load_sound(file):
        with wave.open(file, "rb") as wav:
            buffers.append(np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2"))
        sound = Mock()
        sound.play.side_effect = lambda: events.append("play") or channel
        return sound

    monkeypatch.setattr(mixer, "get_init", lambda: (44100, -16, 2))
    monkeypatch.setattr(mixer, "Sound", load_sound)
    model = Mock()
    model.get_voice_style.return_value = np.ones(2)

    def create(text, *, trim, **kwargs):
        assert not trim
        events.append(text)
        if interrupt and text == "Segunda.":
            engine.interrupt()
        data = np.full(4800, .2, dtype=np.float32)
        data[:1700] = .002
        return data, 24000

    model.create.side_effect = create
    engine = KokoroTTSEngine(Path(__file__), Path(__file__), data_dir=tmp_path,
                             kokoro_factory=lambda *_: model)
    result = engine.speak("Primeira. Segunda.")
    assert result.spoken == (not interrupt)
    assert events == ["Primeira.", "play", "Segunda."] + ([] if interrupt else ["queue"])
    assert not buffers[0][:3600].any()
    assert buffers[0][3600] > 0
    if interrupt:
        assert channel.stop.called
    else:
        assert buffers[1][0] > 0
        assert channel.get_busy.call_count == 6
    assert not list(tmp_path.iterdir())
