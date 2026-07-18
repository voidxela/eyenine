from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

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


class StatusBars(QWidget):
    def __init__(self, records: list[HistoryRecord] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.records = list(reversed(records or []))
        self.setMinimumHeight(30)
        self.setMaximumHeight(34)
        self.setToolTip("Recent checks · oldest to newest")

    def set_records(self, records: list[HistoryRecord]) -> None:
        self.records = list(reversed(records))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        c = colors(self)
        count = 44
        gap = 3.0
        width = max(2.0, (self.width() - gap * (count - 1)) / count)
        shown = self.records[-count:]
        missing = count - len(shown)
        for index in range(count):
            if index < missing:
                color = QColor(c["border"])
            else:
                status = shown[index - missing].status
                color = QColor(c.get(status.value, c["unknown"]))
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(index * (width + gap), 4, width, self.height() - 8), 2, 2)


class LatencyChart(QWidget):
    def __init__(self, records: list[HistoryRecord] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.records = list(reversed(records or []))
        self.setMinimumHeight(170)

    def set_records(self, records: list[HistoryRecord]) -> None:
        self.records = list(reversed(records))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        c = colors(self)
        chart = self.rect().adjusted(14, 12, -14, -20)
        painter.setPen(QPen(QColor(c["border"]), 1))
        for fraction in (0.0, 0.5, 1.0):
            y = chart.top() + chart.height() * fraction
            painter.drawLine(chart.left(), int(y), chart.right(), int(y))
        values = [record.response_ms for record in self.records[-80:]]
        if len(values) < 2:
            painter.setPen(QColor(c["muted"]))
            painter.drawText(self.rect(), Qt.AlignCenter, "More data is needed to draw a trend")
            return
        high = max(values) or 1
        path = QPainterPath()
        points: list[QPointF] = []
        for index, value in enumerate(values):
            x = chart.left() + index / (len(values) - 1) * chart.width()
            y = chart.bottom() - value / high * chart.height()
            points.append(QPointF(x, y))
        path.moveTo(points[0])
        for point in points[1:]:
            path.lineTo(point)
        painter.setPen(QPen(QColor(c["primary"]), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)
        painter.setPen(QColor(c["muted"]))
        painter.drawText(14, self.height() - 3, f"Peak {high:.0f} ms")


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
