"""Load optional Windows CUDA wheels before CTranslate2 starts inference."""

import ctypes
import os
import sys
import sysconfig
from pathlib import Path
from threading import Lock

_lock = Lock()
_directories: dict[Path, object] = {}
_libraries: dict[Path, object] = {}
_DLLS = ("cublasLt64_12.dll", "cublas64_12.dll")


def _package_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(sysconfig.get_path("platlib"))


def prepare_cuda_runtime() -> None:
    """Keep DLLs and directory handles alive without changing PATH or probing cwd."""
    if sys.platform != "win32":
        return
    root = _package_root().resolve()
    directory = (root / "nvidia" / "cublas" / "bin").resolve()
    if not directory.is_relative_to(root):
        return
    with _lock:
        for name in _DLLS:
            path = (directory / name).resolve()
            if path.parent != directory or not path.is_file() or path in _libraries:
                continue
            if directory not in _directories:
                _directories[directory] = os.add_dll_directory(str(directory))
            # CTranslate2 dynamically loads cuBLAS by basename at inference time.
            _libraries[path] = ctypes.WinDLL(str(path))
