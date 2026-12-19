from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog

from panda import private_data
from panda.config import PandaConfig
from panda.tts import create_tts_engine


def test_select_remember_override_and_cancel(monkeypatch, tmp_path):
    values = {}
    store = Mock(Status=QSettings.Status)
    store.status.return_value = QSettings.Status.NoError
    store.value.side_effect = lambda key, default, **kw: values.get(key, default)
    store.setValue.side_effect = values.__setitem__
    monkeypatch.setattr(private_data, "QSettings", lambda *_: store)
    monkeypatch.delenv("PANDA_DATA_DIR", raising=False)
    with pytest.raises(ValueError):
        private_data.select_folder(None, gui=False)
    choices = iter([str(tmp_path / "A"), "", str(tmp_path / "B")])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: next(choices))
    assert private_data.select_folder(None, gui=True) == tmp_path / "A"
    assert private_data.select_folder(None, gui=True, choose=True) is None
    assert private_data.select_folder(None, gui=False) == tmp_path / "A"
    assert private_data.select_folder(None, gui=True, choose=True) == tmp_path / "B"
    monkeypatch.setenv("PANDA_DATA_DIR", str(tmp_path / "C"))
    assert private_data.select_folder(None, gui=False) == tmp_path / "C"
    assert private_data.select_folder(tmp_path, gui=False) == tmp_path


def test_reject_source_and_git(tmp_path):
    (tmp_path / ".git").mkdir()
    for folder in (Path(__file__).parent, tmp_path / "nested"):
        with pytest.raises(ValueError):
            private_data.validate_folder(folder)
    assert not (tmp_path / "nested").exists()


@pytest.mark.parametrize("backend", ["piper", "kokoro"])
def test_private_audio_folder(tmp_path, backend):
    config = PandaConfig(data_dir=tmp_path, tts_backend=backend)
    assert create_tts_engine(config).data_dir == tmp_path
