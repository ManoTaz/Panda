from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from panda.config import PandaConfig, THINKING_TASKS, load_effective_config


def test_thinking_defaults_and_saved_checkbox_migration():
    base = PandaConfig()
    assert base.ollama_thinking == dict.fromkeys(THINKING_TASKS, "auto")
    repo = Mock()
    repo.get_all.return_value = {"ollama_thinking": {"writing": False, "plan": True}}
    cfg = load_effective_config(base, repo)
    assert cfg.ollama_thinking == {**base.ollama_thinking, "writing": "never", "plan": "always"}
    with pytest.raises(ValidationError):
        PandaConfig(ollama_thinking={"chat": "sometimes"})


def test_thinking_controls_save_reload_and_reset(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from panda.gui.views.voice_ai_settings_view import VoiceAISettingsView

    app = QApplication.instance() or QApplication([])
    repo = Mock()
    cfg = PandaConfig(data_dir=tmp_path, ollama_thinking={"chat": False, "plan": True})
    service = Mock(config=cfg, conversation_active=False)
    monkeypatch.setattr(VoiceAISettingsView, "refresh_audio_devices", lambda self: None)
    view = VoiceAISettingsView(repo, service)
    try:
        assert set(view.thinking_fields) == set(THINKING_TASKS)
        assert view.thinking_fields["chat"].currentData() == "never"
        assert view.thinking_fields["plan"].currentData() == "always"
        view.auto_thinking_button.click()
        assert all(c.currentData() == "auto" for c in view.thinking_fields.values())
        combo = view.thinking_fields["research"]
        combo.setCurrentIndex(combo.findData("always"))
        view.task_fields["writing"].setText("gemma4:12b")
        assert view.save_settings()
        repo.get_all.return_value = repo.set_many.call_args.args[0]
        saved = load_effective_config(cfg, repo)
        assert saved.ollama_task_models == {"writing": "gemma4:12b"}
        assert saved.ollama_thinking == {**dict.fromkeys(THINKING_TASKS, "auto"), "research": "always"}
    finally:
        view.close()
        app.processEvents()
