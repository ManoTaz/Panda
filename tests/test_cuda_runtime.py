from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from panda.stt import cuda_runtime as runtime


@pytest.mark.parametrize("frozen", [False, True])
def test_cuda_loads_only_known_dlls_once(tmp_path, monkeypatch, frozen):
    root = tmp_path / "packages"
    directory = root / "nvidia" / "cublas" / "bin"
    directory.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    Path("cublas64_12.dll").touch()
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(
        platform="win32", frozen=frozen, _MEIPASS=str(root if frozen else tmp_path)
    ))
    monkeypatch.setattr(runtime, "sysconfig", SimpleNamespace(
        get_path=lambda _: str(tmp_path if frozen else root)
    ))
    add, load = Mock(), Mock()
    monkeypatch.setattr(runtime, "os", SimpleNamespace(add_dll_directory=add))
    monkeypatch.setattr(runtime, "ctypes", SimpleNamespace(WinDLL=load))
    monkeypatch.setattr(runtime, "_directories", {})
    monkeypatch.setattr(runtime, "_libraries", {})
    runtime.prepare_cuda_runtime()
    add.assert_not_called()
    load.assert_not_called()
    names = ["cublasLt64_12.dll", "cublas64_12.dll"]
    for name in [*names, "unrelated.dll"]:
        (directory / name).touch()
    runtime.prepare_cuda_runtime()
    runtime.prepare_cuda_runtime()
    add.assert_called_once_with(str(directory.resolve()))
    assert [item.args[0] for item in load.call_args_list] == [
        str((directory / name).resolve()) for name in names
    ]
