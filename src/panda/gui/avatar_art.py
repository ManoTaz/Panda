"""Arte vetorial do Panda em coordenadas lógicas de 88 x 88."""
from math import sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QRadialGradient

from panda.core.orchestrator import AssistantState as State

MINT = "#70f4b1"
FOCUS_RED = "#ff5c6c"
INK = "#10141f"
COLORS = {
    State.IDLE: MINT, State.LISTENING: "#47e5f6", State.TRANSCRIBING: "#37b8ff",
    State.INTERPRETING: "#c1a0ff", State.AWAITING_FOLLOWUP: "#2de2d6",
    State.AWAITING_CONFIRMATION: "#ffd174",
    State.AWAITING_CLARIFICATION: "#ffe560", State.EXECUTING: "#32baff",
    State.RESPONDING: MINT,
    State.VISION: "#36cecf",
    State.RESEARCH: "#77baff",
}


def _pen(color=INK, width=2.0):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _dot(p, x, y, w, h, fill):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(fill) if isinstance(fill, str) else fill)
    p.drawEllipse(QPointF(x, y), w, h)


def _curve(p, start, mid, end, width=2.1, color=INK):
    path = QPainterPath(QPointF(*start))
    path.quadTo(QPointF(*mid), QPointF(*end))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(color, width))
    p.drawPath(path)


def _gradient(x, y, radius, *colors):
    g = QRadialGradient(x, y, radius)
    for i, color in enumerate(colors):
        g.setColorAt(i / (len(colors)-1), QColor(color))
    return g


def _polygon(points):
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))
    path.closeSubpath()
    return path


def badge(p: QPainter, state: State, t: float, *, focus_mode: bool = False):
    """Paint a status glyph centered on the current origin."""
    p.save()
    p.setPen(_pen(INK, 1.8))
    fill = FOCUS_RED if (focus_mode and state in (State.IDLE, State.RESPONDING)) else COLORS[state]
    p.setBrush(QColor(fill))
    if state == State.AWAITING_CONFIRMATION:
        shield = QPainterPath(QPointF(0, -13))
        shield.lineTo(11, -8)
        shield.cubicTo(12, 4, 8, 9, 0, 13)
        shield.cubicTo(-8, 9, -12, 4, -11, -8)
        p.drawPath(shield)
    else:
        p.drawEllipse(QPointF(), 12.5, 12.5)
    p.setPen(_pen("#071426", 2.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if state == State.IDLE:
        _dot(p, 0, 0, 3.5, 3.5, INK)
    elif state == State.RESEARCH:
        p.drawEllipse(QRectF(-7, -7, 11, 11))
        p.drawLine(QPointF(3, 3), QPointF(7, 7))
    elif state == State.VISION:
        p.drawEllipse(QRectF(-8, -5, 16, 10))
        _dot(p, 0, 0, 2.6, 2.6, INK)
    elif state == State.LISTENING:
        p.drawRoundedRect(QRectF(-2.5, -7, 5, 9), 2.5, 2.5)
        p.drawArc(QRectF(-5.5, -6, 11, 11), 180*16, 180*16)
        p.drawLine(0, 5, 0, 8)
        p.drawLine(-3, 8, 3, 8)
    elif state == State.TRANSCRIBING:
        for i in range(-2, 3):
            h = (6 - abs(i)*2) * (1 + 0.25*sin(10*t + i*2))
            p.drawLine(QPointF(3.3*i, -h), QPointF(3.3*i, h))
    elif state == State.INTERPRETING:
        for i in range(3):
            _dot(p, i*5-5, -2*max(0, sin(6*t-i)), 1.7, 1.7, INK)
    elif state == State.AWAITING_FOLLOWUP:
        for i in range(3):
            r = 2.0 + 0.5 * max(0, sin(5 * t - i * 1.4))
            _dot(p, i * 5 - 5, 0, r, r, INK)
    elif state == State.AWAITING_CONFIRMATION:
        p.setPen(_pen(INK, 2.6))
        p.drawPolyline([QPointF(-5, -1), QPointF(-1, 3), QPointF(5, -4)])
    elif state == State.AWAITING_CLARIFICATION:
        q = QPainterPath(QPointF(-3.5, -3.5))
        q.cubicTo(-3.5, -9, 4, -9, 4, -4)
        q.cubicTo(4, 0, 0, -1, 0, 2)
        p.setPen(_pen(INK, 2.7))
        p.drawPath(q)
        _dot(p, 0, 6, 1.6, 1.6, INK)
    elif state == State.EXECUTING:
        p.fillPath(_polygon([(2,-9),(-6,1),(0,1),(-2,9),(6,-2),(1,-2)]), QColor(INK))
    else:
        p.fillPath(_polygon([(-8,-3),(-5,-3),(0,-7),(0,7),(-5,3),(-8,3)]), QColor(INK))
        for r in (4, 7.5):
            p.drawArc(QRectF(-r,-r,2*r,2*r), -48*16, 96*16)
    p.restore()


VALID_EMOTIONS = frozenset({"neutral", "proud", "curious", "shy", "worried", "excited"})


def _draw_emotion_details(p: QPainter, emotion: str, t: float) -> None:
    """Desenha detalhes expressivos sutis preservando anel, cor e badge funcional."""
    if emotion == "proud":
        # Sobrancelhas confiantes e brilho discreto
        for sign in (-1, 1):
            _curve(p, (sign * 8, -14), (sign * 13, -17), (sign * 18, -13), 2.1)
        _dot(p, -20, -14, 1.8, 1.8, "#ffe560")
    elif emotion == "curious":
        # Sobrancelha esquerda erguida e leve brilho lateral
        _curve(p, (-17, -15), (-13, -20), (-8, -15), 2.1)
        _dot(p, 21, -12, 1.6, 1.6, "#75e9ff")
    elif emotion == "shy":
        # Rubor mais quente nas bochechas
        for sign in (-1, 1):
            _dot(p, sign * 20, 12, 10.0, 7.5, _gradient(sign * 20, 12, 9.5, "#ff7d97", "#00ff7d97"))
            _curve(p, (sign * 8, -13), (sign * 13, -11), (sign * 18, -14), 1.8)
    elif emotion == "worried":
        # Sobrancelhas inclinadas e gotinha discreta
        for sign in (-1, 1):
            _curve(p, (sign * 7, -16), (sign * 13, -14), (sign * 19, -10), 2.1)
        _dot(p, 22, -8 + 0.8 * sin(t * 4), 2.2, 3.0, "#77baff")
    elif emotion == "excited":
        # Estrelinhas/brilhos discretos ao lado da cabeça
        pulse = 1.4 + 0.6 * max(0.0, sin(t * 7))
        _dot(p, -24, -10, pulse, pulse, "#ffe560")
        _dot(p, 24, -11, pulse * 0.9, pulse * 0.9, "#70f4b1")


def draw_avatar(
    p: QPainter,
    state: State,
    t: float,
    level: float,
    conversation: bool,
    countdown: float | None = None,
    emotion: str = "neutral",
    float_dy: float = 0.0,
    focus_mode: bool = False,
):
    emo = emotion if emotion in VALID_EMOTIONS else "neutral"
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pulse = (1 + sin(6*t)) / 2
    ring = QColor(FOCUS_RED if focus_mode else MINT)
    if state == State.LISTENING:
        ring = QColor(COLORS[state])
        _dot(p, 42, 44, 39+3*level, 39+3*level, QColor(60, 220, 254, int(40+85*level)))
    elif state == State.AWAITING_FOLLOWUP:
        ring = QColor(COLORS[state])
    p.setPen(_pen(ring, 2.1 + (level*2 if state == State.LISTENING else 0)))
    p.setBrush(QColor("#121c29"))
    p.drawEllipse(QPointF(42,44), 36.5, 36.5)
    if state == State.AWAITING_FOLLOWUP and countdown is not None and countdown > 0.0:
        frac = max(0.0, min(1.0, float(countdown)))
        p.setPen(_pen(COLORS[State.AWAITING_FOLLOWUP], 3.2))
        p.drawArc(QRectF(2.5, 4.5, 79, 79), 90 * 16, -int(frac * 360 * 16))
    if conversation:
        p.setPen(_pen("#75e9ff", 2))
        p.drawArc(QRectF(2,4,80,80), int(55*t*16), 100*16)
    p.save()
    p.translate(42, 44 + float(float_dy))
    if state in (State.AWAITING_CLARIFICATION, State.AWAITING_FOLLOWUP):
        p.rotate(-10 if state == State.AWAITING_CLARIFICATION else -5)
    for sign in (-1, 1):
        x = sign*23
        _dot(p,x,-23,12.6,12.6, _gradient(x-5,-31,21,"#646b79","#212634","#090e18"))
        _dot(p,x,-22,7.7,7.7, _gradient(x,-19,12,"#343747","#10121d"))
    head = QPainterPath(QPointF(0,-28))
    head.cubicTo(20,-28,32,-12,32,6)
    head.cubicTo(32,22,17,29,0,29)
    head.cubicTo(-17,29,-32,22,-32,6)
    head.cubicTo(-32,-12,-20,-28,0,-28)
    p.setPen(_pen("#0c0f1d",1.25))
    p.setBrush(_gradient(-6,-13,45,"#ffffff","#fafbff","#e7eaf5","#acb6d2"))
    p.drawPath(head)
    blink = t % 4.7 > 4.55
    for sign in (-1, 1):
        x = sign*13
        _dot(p, sign*21, 12, 8.5, 7, _gradient(sign*21,12,8,"#ffa0ae","#00ffa0ae"))
        if state == State.TRANSCRIBING:
            _curve(p,(x-6,-1),(x,7),(x+6,-1),3.5)
        elif blink:
            _curve(p,(x-5,0),(x,1),(x+5,0),2.8)
        elif state == State.IDLE:
            _curve(p,(x-6,1),(x,-9),(x+6,1),3.8)
        else:
            p.save()
            p.translate(x, -2)
            p.rotate(-sign*26)
            _dot(p,0,0,8.7,11.1,_gradient(-3,-7,18,"#383c4d","#10121d","#050712"))
            p.restore()
            gaze = -3 if state == State.INTERPRETING else 0
            _dot(p,x-sign*1.3,gaze-2,5.6,6.4,"#050811")
            _dot(p,x-2,gaze-5,2.9,3.2,"white")
            _dot(p,x+2.5,gaze,1.2,1.2,"#d6e2ff")
        if state in (State.EXECUTING, State.AWAITING_CONFIRMATION, State.TRANSCRIBING):
            y = -9 if state == State.EXECUTING else -15 if state == State.AWAITING_CONFIRMATION else -10
            _curve(p,(x-sign*5,y+3),(x,y+1),(x+sign*4,y-2),2.5)
        if state in (State.AWAITING_CLARIFICATION, State.AWAITING_FOLLOWUP) and sign == -1:
            _curve(p,(x-3,-16),(x,-19),(x+4,-16),2.2)
    if state != State.IDLE:
        _dot(p,0,5,3.2,2.2,INK)
    if state == State.RESPONDING:
        h = 8 + 3*sin(t*18) + sin(t*27)
        smile = QPainterPath(QPointF(-7, 9))
        smile.quadTo(0, 11, 7, 9)
        smile.cubicTo(6, 9+h*1.36, -6, 9+h*1.36, -7, 9)
        p.fillPath(smile, QColor(INK))
        p.save()
        p.setClipPath(smile)
        _dot(p,0,9+h,5,h*0.52,"#ff839c")
        p.restore()
    elif state in (State.INTERPRETING, State.AWAITING_CLARIFICATION, State.AWAITING_FOLLOWUP, State.LISTENING):
        _dot(p,0,12,2.7,3.1,INK)
        _dot(p,0,13.3,1.7,1.1,"#ff92ae")
    elif state == State.TRANSCRIBING:
        _curve(p,(-4,13),(0,9),(4,13))
    else:
        _curve(p,(-6,10),(0,18),(6,10),2.5)
    if emo != "neutral":
        _draw_emotion_details(p, emo, t)
    p.restore()
    p.save()
    p.translate(70,68)
    if state == State.LISTENING:
        size = 1 + 0.09*level + 0.025*pulse
        p.scale(size,size)
    badge(p, state, t, focus_mode=focus_mode)
    p.restore()
