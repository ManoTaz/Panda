"""Vision UI regressions. Tests never access desktop pixels."""

import os
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QRect, QThread, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from panda.gui.vision import RegionDialog, VisionCapture


@pytest.fixture
def ui():
    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    capture = VisionCapture(owner)
    yield app, capture
    capture.shutdown()
    owner.close()


def test_worker_capture_cancel(ui, monkeypatch):
    app, capture = ui
    called = []

    def choose(*args):
        called.append(QThread.currentThread() == app.thread())
        return None

    monkeypatch.setattr(capture, "_choose", choose)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(capture.capture, "compare", "test")
        for _ in range(100):
            if future.done():
                break
            QTest.qWait(10)
        capture.shutdown()
        assert future.result(timeout=1) == []
    assert called == [True]


def test_compare_cancellation_closes_first_image(ui, monkeypatch):
    _, capture = ui
    first = Image.new("RGB", (20, 20))
    answers = iter(["region", None])
    monkeypatch.setattr(capture, "_choose", lambda *_: next(answers))
    monkeypatch.setattr(capture, "_screen", lambda *_: first)
    assert capture.capture("compare", "test") == []
    with pytest.raises(ValueError):
        first.getpixel((1, 1))


def test_region_dpi_and_escape(ui):
    _, capture = ui
    pix = QPixmap(400, 200)
    pix.fill(Qt.red)
    dialog = RegionDialog(pix, QRect(0, 0, 200, 100))
    dialog.selection = QRect(20, 10, 30, 40)
    assert dialog.crop().size().toTuple() == (60, 80)
    QTimer.singleShot(10, lambda: QTest.keyClick(dialog, Qt.Key_Escape))
    assert not capture._exec(dialog)
