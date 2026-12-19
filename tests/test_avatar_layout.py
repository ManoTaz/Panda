"""Regression tests for popup bounds, wrap and avatar drawing."""

import os
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRect, QSize
from PySide6.QtWidgets import QApplication

from panda.core.orchestrator import AssistantState
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.speech_bubble import place_bubble, work_area, GAP


@pytest.mark.parametrize("area", [
    QRect(10, 10, 1900, 1010), QRect(-1356, -190, 1346, 705),
    QRect(20, -855, 640, 815), QRect(-620, 55, 600, 430),
])
def test_placement(area):
    for x in (area.left(), area.center().x()-44, area.right()-87):
        for y in (area.top(), area.center().y()-44, area.bottom()-87):
            anchor = QRect(x, y, 88, 88)
            for height in (94, 188, 400):
                popup = place_bubble(area, anchor, QSize(356, height))
                assert area.contains(popup)
                assert not popup.intersects(anchor.adjusted(-GAP, -GAP, GAP, GAP))
                assert popup.height() >= min(155, height)


@pytest.fixture
def avatar():
    app = QApplication.instance() or QApplication([])
    widget = FloatingAvatarWidget()
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    app.processEvents()


def test_long_response_and_action_bar(avatar):
    b = avatar.bubble
    area = work_area(avatar)
    text = "<b>Texto literal</b>\n" + "pasta_muito_longa" * 400
    avatar.show_bubble(text, confirmation_token="ok")
    for pos in (area.topLeft(), area.bottomRight()-avatar.rect().bottomRight(), area.center()):
        avatar.move(pos)
        QApplication.processEvents()
        assert area.contains(b.geometry())
        assert not b.geometry().intersects(avatar.geometry())
        assert b.message_label.text() == text
        assert b.message_label.verticalScrollBar().maximum() > 0
        assert b.message_label.horizontalScrollBar().maximum() == 0
        assert not b._auto_hide_timer.isActive()
        for button in (b.confirm_button, b.cancel_button):
            assert b.rect().contains(button.geometry())
            assert not b.message_label.geometry().intersects(button.geometry())
    avatar.show_bubble("Tudo certo.")
    QApplication.processEvents()
    assert b.message_label.verticalScrollBar().maximum() == 0
    assert not b.confirm_button.isVisible()
    short = b.height()
    avatar.show_bubble("Uma resposta com texto que precisa quebrar em várias linhas. " * 3)
    QApplication.processEvents()
    assert b.height() > short
    assert b._timeout > 7000


def test_states_and_timer(avatar):
    images = []
    for state in AssistantState:
        avatar.set_state(state.value)
        images.append(avatar.grab().toImage())
    assert all(image != prior for i, image in enumerate(images) for prior in images[:i])
    avatar.hide_with_bubble()
    assert not avatar._clock.isActive()
