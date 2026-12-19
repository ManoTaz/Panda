import os
from pathlib import Path

import pytest

from panda.actions import inspection
from panda.registry.schema import ActionValidationError


@pytest.fixture
def inspect_action(action_deps, tmp_path):
    root = tmp_path / "Downloads"
    root.mkdir()
    action_deps.config.conversation_roots = [root]
    registry = action_deps.registry
    inspection.register_inspection_actions(registry, action_deps)

    def run(action, **kwargs):
        spec, args = registry.validate_call(action, kwargs)
        assert spec.category == "inspection"
        return spec.handler(args)

    return run


def test_navigation_and_recent_metadata(inspect_action, tmp_path, action_deps, monkeypatch):
    root = tmp_path / "Downloads"
    sub = root / "Fotos"
    sub.mkdir()
    old = root / "old.jpg"
    old.touch()
    os.utime(old, (100000, 100000))
    (sub / "new.JPG").touch()
    (sub / "outro.txt").touch()
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("Abriu um arquivo"))
    assert inspect_action("list_folder").data["roots"] == [str(root)]
    result = inspect_action("list_folder", path="downloads/Fotos")
    assert result.context_updates["last_folder"] == str(sub)
    assert len(result.data["entries"]) == 2
    recent = inspect_action("find_recent_files", query=".jpg", limit=1)
    assert recent.data["entries"][0]["name"] == "new.JPG"
    assert recent.data["partial"]
    assert recent.context_updates["last_inspection"] == recent.data
    action_deps.config.conversation_roots = []
    assert not inspect_action("list_folder", path=str(root)).success
    assert not inspect_action("find_recent_files").success


def test_denied_paths_and_sensitive_names(inspect_action, tmp_path):
    root = tmp_path / "Downloads"
    for name in (".env", "senhas.txt", "credentials.json", "id_rsa", "api.key", "atalho.lnk"):
        (root / name).touch()
    for folder in ("Cofre", ".ssh", "AppData", "vault"):
        (root / folder).mkdir()
        (root / folder / "internal.txt").touch()
        assert not inspect_action("list_folder", path=folder).success
    for path in (str(tmp_path), "..", "../Downloads", r"\\server\share", "abc:stream"):
        assert not inspect_action("list_folder", path=path).success
    assert inspect_action("list_folder", path=str(root)).data["entries"] == []
    assert inspect_action("find_recent_files").data["entries"] == []
    with pytest.raises(ActionValidationError):
        inspect_action("list_folder", limit=10000)


def test_link_is_not_followed(inspect_action, tmp_path, monkeypatch):
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "notes.txt").touch()
    link = tmp_path / "Downloads" / "Link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows without SeCreateSymbolicLinkPrivilege: simulate a junction.
        import stat
        from types import SimpleNamespace
        link.mkdir()
        original = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda p: (
            SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            if p == link else original(p)
        ))
        assert not inspect_action("list_folder", path="Link").success
        return
    assert not inspect_action("list_folder", path="Link").success
    assert inspect_action("list_folder", path="Downloads").data["entries"] == []


def test_find_executable(inspect_action, tmp_path, monkeypatch):
    monkeypatch.setattr(inspection.psutil, "process_iter", lambda attrs: iter(()))
    exe = tmp_path / "Downloads" / "Panda.exe"
    exe.touch()
    assert inspect_action("find_executable", name="panda").data["executable"] == str(exe)
    assert not inspect_action("find_executable", name="../panda").success


def test_system_diagnostics(inspect_action, monkeypatch):
    monkeypatch.setattr(inspection, "_gpu", lambda: [{"name": "GPU", "vram_mib": 4096}])
    monkeypatch.setattr(inspection.psutil, "cpu_percent", lambda interval: 95.0)
    result = inspect_action("inspect_system", section="diagnostics")
    assert "cpu" in result.data["alerts"]
    assert result.data["gpu"][0]["vram_mib"] == 4096
    assert result.data["memory"]["total_gib"] > 0
    assert result.data["uptime_seconds"] >= 0
    assert len(result.data["processes"]) <= 10
    assert "ipv4" not in result.data
    with pytest.raises(ActionValidationError):
        inspect_action("inspect_system", section="remote")


def test_application_data_excluded_even_under_shared_parent(inspect_action, action_deps, tmp_path):
    root = tmp_path / "Downloads"
    data = root / "Normal"
    child = data / "logs"
    child.mkdir(parents=True)
    (child / "sample.txt").touch()
    action_deps.config.data_dir = data
    action_deps.config.conversation_roots = [root, data, child]
    assert inspect_action("list_folder").data["roots"] == [str(root)]
    assert inspect_action("list_folder", path=str(root)).data["entries"] == []
    assert not inspect_action("list_folder", path=str(child)).success
    assert inspect_action("find_recent_files").data["entries"] == []
