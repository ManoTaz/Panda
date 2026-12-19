"""Seleção de diretório antes da inicialização do banco e dos logs."""
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings


def validate_folder(folder: Path) -> Path:
    path = folder.expanduser().resolve()
    source = Path(__file__).resolve().parents[2]
    if (source / "src/panda/private_data.py").exists() and path.is_relative_to(source):
        raise ValueError("Escolha uma pasta fora do projeto Panda.")
    if getattr(sys, "frozen", False) and path.is_relative_to(Path(sys.executable).resolve().parent):
        raise ValueError("Escolha uma pasta fora da instalação do Panda.")
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise ValueError("Escolha uma pasta fora de repositórios Git.")
    path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=path):
        pass
    return path


def select_folder(explicit: Path | None, *, gui: bool, choose: bool = False) -> Path | None:
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    settings = QSettings("Panda", "Panda")
    override = explicit or os.getenv("PANDA_DATA_DIR", "").strip()
    saved = settings.value("privateFolder", "", type=str)
    if not choose:
        try:
            if override:
                return validate_folder(Path(override))
            if saved and Path(saved).is_dir():
                return validate_folder(Path(saved))
        except (ValueError, OSError) as exc:
            if not gui:
                raise
            QMessageBox.warning(None, "Pasta indisponível", str(exc))
    if not gui:
        raise ValueError("Informe --data-dir ou PANDA_DATA_DIR, ou escolha uma pasta pela interface.")
    while True:
        folder = QFileDialog.getExistingDirectory(
            None, "Escolha uma pasta privada para histórico, preferências, tokens e áudio",
            str(Path.home()), QFileDialog.Option.DontUseNativeDialog,
        )
        if not folder:
            return None
        try:
            path = validate_folder(Path(folder))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(None, "Pasta inválida", str(exc))
            continue
        settings.setValue("privateFolder", str(path))
        settings.sync()
        if settings.status() != settings.Status.NoError:
            QMessageBox.warning(None, "Panda", "Não foi possível lembrar a pasta para a próxima sessão.")
        return path
