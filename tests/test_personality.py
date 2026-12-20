from panda.ai.base import InterpretationContext
from panda.ai.personality import DEFAULT, LIMIT, load_personality
from panda.ai.prompts import build_system_prompt, build_inspection_messages


def test_edit_profile(tmp_path):
    assert "tsundere" in load_personality(tmp_path)
    path = tmp_path / "PERSONALITY.md"
    assert path.read_text(encoding="utf8") == DEFAULT
    path.write_text("Jeito calmo", encoding="utf-8-sig")
    for catalog in (None, frozenset()):
        ctx = InterpretationContext(user_text="Oi", personality=load_personality(tmp_path),
                                    limited_catalog=catalog)
        assert build_system_prompt(ctx).count("Jeito calmo") == 1
        assert "Jeito calmo" in build_inspection_messages(ctx, [])[0]["content"]
    assert path.read_text(encoding="utf-8-sig") == "Jeito calmo"


def test_invalid_profile_preserved(tmp_path):
    path = tmp_path / "PERSONALITY.md"
    for data in (b"", b"X" * (LIMIT + 1), b"\xff"):
        path.write_bytes(data)
        assert load_personality(tmp_path) == DEFAULT
        assert path.read_bytes() == data
