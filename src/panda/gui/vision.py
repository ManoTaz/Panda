"""Interactive, in-memory visual input. No automatic desktop fallback."""

from __future__ import annotations

import os
import sys
from concurrent.futures import Future
from threading import Event

from PIL import Image, ImageOps
from PySide6.QtCore import QObject, QRect, Qt, QThread, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QLabel, QVBoxLayout, QWidget,
)


class RegionDialog(QDialog):
    """Select on a frozen image in logical screen coordinates."""

    def __init__(self, snapshot: QPixmap, geometry: QRect):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setGeometry(geometry)
        self.setCursor(Qt.CrossCursor)
        self.snapshot = snapshot
        self.start = None
        self.selection = QRect()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.drawPixmap(self.rect(), self.snapshot)
            p.fillRect(self.rect(), QColor(0, 0, 0, 95))
            if not self.selection.isEmpty():
                p.save()
                p.setClipRect(self.selection)
                p.drawPixmap(self.rect(), self.snapshot)
                p.restore()
                p.setPen(QPen(QColor("#39ebce"), 2))
                p.drawRect(self.selection)
            else:
                p.fillRect(10, 10, 350, 38, QColor("#142333"))
                p.setPen(Qt.white)
                p.drawText(22, 34, "Panda   •   Arraste para selecionar   •   Esc cancela")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start = event.position().toPoint()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.selection = QRect(self.start, event.position().toPoint()).normalized() & self.rect()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.start is not None and event.button() == Qt.LeftButton:
            self.mouseMoveEvent(event)
            self.start = None
            if min(self.selection.width(), self.selection.height()) >= 4:
                self.accept()

    def crop(self) -> QPixmap:
        sx = self.snapshot.width() / self.width()
        sy = self.snapshot.height() / self.height()
        x, y, w, h = self.selection.getRect()
        return self.snapshot.copy(round(x*sx), round(y*sy), round(w*sx), round(h*sy))


def _windows():
    import win32gui
    import win32process

    active = win32gui.GetForegroundWindow()
    windows = []

    def collect(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        title = win32gui.GetWindowText(hwnd)
        if title and pid != os.getpid() and win32gui.GetClassName(hwnd) not in {
            "Progman", "WorkerW", "Shell_TrayWnd",
        }:
            windows.append((title, (hwnd, pid, title)))

    win32gui.EnumWindows(collect, None)
    windows.sort(key=lambda entry: entry[1][0] != active)
    return windows


def _window_image(target) -> Image.Image:
    if sys.platform != "win32" or not target[0] or target not in _window_targets():
        raise ValueError("A janela mudou ou foi fechada. Selecione novamente.")
    # Request the target's own rendering, never crop the desktop: unrelated
    # windows or notifications could overlap the requested one.
    import ctypes
    import win32gui
    import win32ui

    hwnd = target[0]
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    user32 = ctypes.windll.user32
    if min(w, h) <= 0 or w*h > 32_000_000 or user32.IsHungAppWindow(ctypes.c_void_p(hwnd)):
        raise ValueError("Janela indisponível.")
    source = win32ui.CreateDCFromHandle(win32gui.CreateDC("DISPLAY", None, None))
    try:
        memory = source.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source, w, h)
        previous = memory.SelectObject(bitmap)
        try:
            # PW_RENDERFULLCONTENT supports composited and accelerated windows.
            if not user32.PrintWindow(ctypes.c_void_p(hwnd),
                                      ctypes.c_void_p(memory.GetSafeHdc()), 2):
                raise ValueError("Não foi possível capturar essa janela.")
            image = Image.frombytes("RGB", (w, h), bitmap.GetBitmapBits(True),
                                    "raw", "BGRX", 0, 1)
        finally:
            memory.SelectObject(previous)
            win32gui.DeleteObject(bitmap.GetHandle())
            memory.DeleteDC()
    finally:
        source.DeleteDC()
    if target not in _window_targets() or not image.getbbox():
        image.close()
        raise ValueError("Não foi possível capturar essa janela com segurança.")
    return image


def _window_targets():
    return [item for _, item in _windows()]


def _load_image(path: str) -> Image.Image:
    with Image.open(path, formats=["PNG", "JPEG", "WEBP", "BMP"]) as im:
        if im.width * im.height > 32_000_000:
            raise ValueError("Escolha uma imagem de até 32 megapixels.")
        return ImageOps.exif_transpose(im).convert("RGB")


def select_screen(screens, primary, hint: str = "primary"):
    """Seleciona monitor automaticamente sem diálogo (primário por padrão)."""
    if not screens:
        return None
    if hint == "secondary":
        for screen in screens:
            if screen is not primary:
                return screen
    return primary if primary in screens else screens[0]


def _parse_screen_mode(mode: str) -> tuple[str, str]:
    """Separa `mode` (ex.: 'screen:secondary') em `(base_mode, monitor_hint)`."""
    if ":" in mode:
        base, hint = mode.split(":", 1)
        return base, hint
    return mode, "primary"


class VisionCapture(QObject):
    requested = Signal(str, str, object)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.closed = Event()
        self.dialog = None
        self.requested.connect(self._handle, Qt.QueuedConnection)

    def shutdown(self):
        self.closed.set()
        if self.dialog is not None:
            self.dialog.reject()

    def capture(self, mode: str, prompt: str) -> list[Image.Image]:
        if self.closed.is_set():
            return []
        if QThread.currentThread() == self.thread():
            return self._select(mode, prompt)
        result = Future()
        self.requested.emit(mode, prompt, result)
        while not self.closed.is_set():
            try:
                return result.result(timeout=0.1)
            except TimeoutError:
                if result.done():
                    return result.result()
        return []

    @Slot(str, str, object)
    def _handle(self, mode, prompt, result):
        try:
            result.set_result(self._select(mode, prompt))
        except Exception as exc:
            result.set_exception(exc)

    def _exec(self, dialog):
        if self.closed.is_set():
            return False
        self.dialog = dialog
        try:
            dialog.setWindowFlag(Qt.WindowStaysOnTopHint)
            return dialog.exec() == QDialog.Accepted and not self.closed.is_set()
        finally:
            self.dialog = None

    def _choose(self, title, options, action="Capturar"):
        if not options:
            raise ValueError("Nenhuma fonte disponível para a captura.")
        dlg = QDialog()
        dlg.setWindowTitle("Visão do Panda • Esc para cancelar")
        layout = QVBoxLayout(dlg)
        label = QLabel(title)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)
        box = QComboBox()
        box.setFixedWidth(420)
        box.addItems([name for name, _ in options])
        layout.addWidget(box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(action)
        buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        return options[box.currentIndex()][1] if self._exec(dlg) else None

    def _screen(self, mode, title, monitor_hint: str | None = None):
        hint = monitor_hint or getattr(self, "_current_monitor_hint", "primary")
        owner = self.parent()
        all_screens = list(QApplication.screens())
        primary = QApplication.primaryScreen()
        if hint == "choose":
            screens = [(f"Monitor {i} — {s.name()}", s) for i, s in enumerate(all_screens, 1)]
            screen = self._choose(title, screens)
        else:
            screen = select_screen(all_screens, primary, hint)
        if screen is None:
            return None
        visible = owner.isVisible() and not owner.isMinimized()
        try:
            if visible:
                owner.hide()
            QApplication.sync()
            if self.closed.is_set() or screen not in QApplication.screens():
                return None
            pix = screen.grabWindow(0)
            if pix.isNull():
                raise ValueError("Não foi possível capturar o monitor selecionado.")
            if mode == "region":
                dlg = RegionDialog(pix, screen.geometry())
                if not self._exec(dlg):
                    return None
                pix = dlg.crop()
            return Image.fromqimage(pix.toImage()).convert("RGB")
        finally:
            if visible and not self.closed.is_set():
                owner.show()

    def _select(self, mode, prompt):
        base_mode, _hint = _parse_screen_mode(mode)
        if base_mode not in {"screen", "window", "region", "image", "compare"}:
            return []
        images = []
        try:
            if self._collect(mode, prompt, images):
                result, images = images, []
                return result
            return []
        finally:
            for image in images:
                image.close()

    def _collect(self, mode, prompt, images):
        count = 2 if mode == "compare" else 1
        for index in range(count):
            title = f"Imagem {index + 1} de {count} — {prompt[:200]}"
            source = mode
            if mode == "compare":
                source = self._choose(title, [("Recortar região", "region"),
                                              ("Arquivo de imagem", "image")], "Escolher")
            if source is None:
                return []
            if source == "image":
                picker = QFileDialog(None, f"Panda • Imagem {index+1} de {count}")
                picker.setOption(QFileDialog.DontUseNativeDialog)
                picker.setFileMode(QFileDialog.ExistingFile)
                picker.setNameFilter("Imagens (*.jpg *.jpeg *.png *.bmp *.webp)")
                if not self._exec(picker):
                    return []
                image = _load_image(picker.selectedFiles()[0])
            elif source == "window":
                target = self._choose(title, _windows())
                if target is None:
                    return []
                QApplication.sync()
                try:
                    image = _window_image(target)
                except Exception as exc:
                    raise ValueError("Janela indisponível para captura.") from exc
            else:
                base_mode, monitor_hint = _parse_screen_mode(source)
                self._current_monitor_hint = monitor_hint
                try:
                    image = self._screen(base_mode, title)
                finally:
                    self._current_monitor_hint = "primary"
                if image is None:
                    return []
            images.append(image)
        return True
