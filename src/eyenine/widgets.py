from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Property, QEasingCurve, QPointF, QRectF, QSize, Qt, Signal, QPropertyAnimation
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .models import HistoryRecord, Status


def colors(widget: QWidget) -> dict[str, str]:
    from PySide6.QtWidgets import QApplication
    return QApplication.instance().property("eyenineColors") or {
        "up": "#3A7C0A", "down": "#B4233B", "degraded": "#7C5200",
        "unknown": "#607887", "border": "#C8D6E0", "muted": "#405B6D", "primary": "#0B5F98",
    }


class ClickableCard(QFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("card", True)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ElidedLabel(QLabel):
    """Single-line label which never forces its parent wider than available space."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__("", parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._update_elision()

    def text(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elision()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_elision()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        full_width = self.fontMetrics().horizontalAdvance(self._full_text)
        return QSize(min(220, full_width), hint.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def _update_elision(self) -> None:
        available = max(0, self.contentsRect().width())
        rendered = self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, available)
        QLabel.setText(self, rendered)


class StatusBadge(QLabel):
    def __init__(self, status: Status = Status.UNKNOWN, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setFixedHeight(28)
        self.set_status(status)

    def set_status(self, status: Status) -> None:
        c = colors(self)
        color = c.get(status.value, c["unknown"])
        background = c.get(f"{status.value}_surface", c.get("surface_alt", "#E7EEF2"))
        self.setText(f"●  {status.value.upper()}")
        self.setStyleSheet(
            f"color: {color}; background: {background}; "
            "border-radius: 9px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
        )


class AnimatedStatusLabel(QLabel):
    """A small fade transition for coalesced status messages."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._fade_out = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade_in = QPropertyAnimation(self._effect, b"opacity", self)
        for animation in (self._fade_out, self._fade_in):
            animation.setDuration(400)
            animation.setEasingCurve(QEasingCurve.InOutCubic)
        self._fade_out.setStartValue(1.0)
        self._fade_out.setEndValue(0.0)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._pending_text = text
        self._fade_out.finished.connect(self._swap_text)

    def fade_to(self, text: str) -> None:
        if text == self.text() and self._fade_out.state() != QPropertyAnimation.Running:
            return
        self._pending_text = text
        self._fade_in.stop()
        self._fade_out.stop()
        self._fade_out.setStartValue(self._effect.opacity())
        self._fade_out.start()

    def _swap_text(self) -> None:
        QLabel.setText(self, self._pending_text)
        self._fade_in.start()


class StatusBars(QWidget):
    BLOCK_HEIGHT = 22.0
    BLOCK_GAP = 3.0
    BLOCK_COUNT = 44

    def __init__(
        self,
        records: list[HistoryRecord] | None = None,
        parent: QWidget | None = None,
        *,
        compact: bool = False,
    ):
        super().__init__(parent)
        self.compact = compact
        self.records = list(reversed(records or []))
        self._previous_records: list[HistoryRecord] = []
        self._added_count = 0
        self._transition = 1.0
        self._animation = QPropertyAnimation(self, b"transition", self)
        self._animation.setDuration(360)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        if compact:
            # 22px blocks in a 25px row create the same 3px vertical gap as
            # the horizontal gap between blocks.
            self.setFixedHeight(int(self.BLOCK_HEIGHT + self.BLOCK_GAP))
        else:
            self.setMinimumHeight(30)
            self.setMaximumHeight(34)
        self.setToolTip("Recent checks · oldest to newest")

    def set_records(self, records: list[HistoryRecord], *, animate: bool = True) -> None:
        current = list(reversed(records))
        added = _appended_count(self.records, current)
        if not animate or not added:
            self._animation.stop()
            self.records = current
            self._transition = 1.0
            self.update()
            return
        self._previous_records = self.records
        self.records = current
        self._added_count = min(44, added)
        self._animation.stop()
        self.set_transition(0.0)
        self._animation.start()

    def get_transition(self) -> float:
        return self._transition

    def set_transition(self, value: float) -> None:
        self._transition = value
        self.update()

    transition = Property(float, get_transition, set_transition)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(self.rect())
        c = colors(self)
        count = self.BLOCK_COUNT
        gap = self.BLOCK_GAP
        width = max(2.0, (self.width() - gap * (count - 1)) / count)
        step = width + gap
        block_height = min(self.BLOCK_HEIGHT, max(2.0, self.height() - 2.0))
        block_top = (self.height() - block_height) / 2.0

        def palette(records: list[HistoryRecord]) -> list[QColor]:
            shown = records[-count:]
            result = [QColor(c["border"])] * (count - len(shown))
            result.extend(QColor(c.get(item.status.value, c["unknown"])) for item in shown)
            return result

        def draw_bar(index: int, color: QColor, offset: float = 0.0) -> None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(index * step + offset, block_top, width, block_height), 2, 2
            )

        if self._transition < 1.0 and self._added_count:
            distance = self._added_count * step
            shift = distance * self._transition
            for index, color in enumerate(palette(self._previous_records)):
                draw_bar(index, color, -shift)
            incoming = palette(self.records)[-self._added_count:]
            first = count - self._added_count
            for offset, color in enumerate(incoming):
                draw_bar(first + offset, color, distance - shift)
            return

        for index, color in enumerate(palette(self.records)):
            draw_bar(index, color)


class LatencyChart(QWidget):
    def __init__(self, records: list[HistoryRecord] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.records = list(reversed(records or []))
        self._previous_records: list[HistoryRecord] = []
        self._added_count = 0
        self._transition = 1.0
        self._animation = QPropertyAnimation(self, b"transition", self)
        self._animation.setDuration(360)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self.setMinimumHeight(170)

    def set_records(self, records: list[HistoryRecord], *, animate: bool = True) -> None:
        current = list(reversed(records))
        added = _appended_count(self.records, current)
        if not animate or not added or len(self.records) < 2:
            self._animation.stop()
            self.records = current
            self._transition = 1.0
            self.update()
            return
        self._previous_records = self.records
        self.records = current
        self._added_count = min(80, added)
        self._animation.stop()
        self.set_transition(0.0)
        self._animation.start()

    def get_transition(self) -> float:
        return self._transition

    def set_transition(self, value: float) -> None:
        self._transition = value
        self.update()

    transition = Property(float, get_transition, set_transition)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(self.rect())
        c = colors(self)
        chart = self.rect().adjusted(14, 12, -14, -20)
        painter.setPen(QPen(QColor(c["border"]), 1))
        for fraction in (0.0, 0.5, 1.0):
            y = chart.top() + chart.height() * fraction
            painter.drawLine(chart.left(), int(y), chart.right(), int(y))
        shown = self.records[-80:]
        values = [record.response_ms for record in shown]
        if len(values) < 2:
            painter.setPen(QColor(c["muted"]))
            painter.drawText(self.rect(), Qt.AlignCenter, "More data is needed to draw a trend")
            return
        previous = self._previous_records[-80:]
        previous_values = [record.response_ms for record in previous]
        high = max(values + previous_values) or 1
        path = QPainterPath()
        points: list[QPointF] = []
        previous_indexes = {_record_key(record): index for index, record in enumerate(previous)}
        step = chart.width() / max(1, len(shown) - 1)
        for index, record in enumerate(shown):
            value = record.response_ms
            final_x = chart.left() + index / (len(shown) - 1) * chart.width()
            previous_index = previous_indexes.get(_record_key(record))
            if self._transition < 1.0 and previous_index is None:
                incoming_index = max(0, index - (len(shown) - self._added_count))
                start_x = chart.right() + (incoming_index + 1) * step
            elif self._transition < 1.0 and len(previous) > 1:
                start_x = chart.left() + previous_index / (len(previous) - 1) * chart.width()
            else:
                start_x = final_x
            x = start_x + (final_x - start_x) * self._transition
            y = chart.bottom() - value / high * chart.height()
            points.append(QPointF(x, y))
        path.moveTo(points[0])
        for point in points[1:]:
            path.lineTo(point)
        painter.setPen(QPen(QColor(c["primary"]), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)
        painter.setPen(QColor(c["muted"]))
        painter.drawText(14, self.height() - 3, f"Peak {high:.0f} ms")


def _record_key(record: HistoryRecord) -> tuple[int | None, str]:
    return record.id, record.checked_at


def _appended_count(previous: list[HistoryRecord], current: list[HistoryRecord]) -> int:
    if not current:
        return 0
    if not previous:
        return len(current)
    previous_last = _record_key(previous[-1])
    for index in range(len(current) - 1, -1, -1):
        if _record_key(current[index]) == previous_last:
            return len(current) - index - 1
    return 0


class StatCard(QFrame):
    def __init__(self, title: str, value: str = "—", note: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("card", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(4)
        label = QLabel(title.upper())
        label.setProperty("eyebrow", True)
        self.value_label = QLabel(value)
        self.value_label.setStyleSheet("font-size: 23px; font-weight: 720;")
        self.value_label.setProperty("technical", True)
        self.value_label.setWordWrap(True)
        self.value_label.setMinimumWidth(0)
        self.value_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.note_label = QLabel(note)
        self.note_label.setProperty("muted", True)
        self.note_label.setWordWrap(True)
        self.note_label.setMinimumWidth(0)
        self.note_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.note_label)


def format_time(value: str | None) -> str:
    if not value:
        return "Never"
    try:
        parsed = datetime.fromisoformat(value).astimezone()
        return parsed.strftime("%b %d, %Y · %I:%M:%S %p")
    except ValueError:
        return value


def format_short_time(value: str | None) -> str:
    if not value:
        return "Never"
    try:
        parsed = datetime.fromisoformat(value).astimezone()
        return parsed.strftime("%b %d · %I:%M %p")
    except ValueError:
        return value


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())
