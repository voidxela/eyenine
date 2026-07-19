from __future__ import annotations

from html import escape

from PySide6.QtCore import QLineF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .models import Endpoint, HistoryRecord, Status
from .widgets import ElidedLabel, StatusBars, colors, format_time


IDENTITY_WIDTH = 230


class ViewModeButton(QPushButton):
    """Theme-aware vector icon button which stays crisp at any scale."""

    def __init__(self, mode: str, label: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.mode = mode
        self.setProperty("viewToggle", True)
        self.setCheckable(True)
        self.setFixedSize(36, 30)
        self.setToolTip(label)
        self.setAccessibleName(label)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        palette = colors(self)
        color = palette["primary"] if self.isChecked() else palette["muted"]
        if self.underMouse() and not self.isChecked():
            color = palette["text"]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.mode == "standard":
            left = (self.width() - 18) / 2.0
            top = (self.height() - 15) / 2.0
            for row in range(3):
                y = top + row * 6
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(QRectF(left, y, 3, 3), 1, 1)
                painter.drawLine(QLineF(left + 7, y + 1.5, left + 18, y + 1.5))
        else:
            size = 3.5
            gap = 2.5
            extent = size * 3 + gap * 2
            left = (self.width() - extent) / 2.0
            top = (self.height() - extent) / 2.0
            painter.setBrush(QColor(color))
            painter.setPen(Qt.NoPen)
            for row in range(3):
                for column in range(3):
                    painter.drawRoundedRect(
                        QRectF(
                            left + column * (size + gap),
                            top + row * (size + gap),
                            size,
                            size,
                        ),
                        1,
                        1,
                    )


class ViewSwitcher(QFrame):
    """A restrained, accessible list/matrix mode control."""

    mode_changed = Signal(str)

    def __init__(self, mode: str = "standard", parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("viewSwitcher", True)
        self.setAccessibleName("Endpoint view")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(1)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.standard_button = self._button("standard", "Standard view", 0)
        self.matrix_button = self._button("matrix", "Matrix view", 1)
        layout.addWidget(self.standard_button)
        layout.addWidget(self.matrix_button)
        self.group.idClicked.connect(self._mode_clicked)
        self.set_mode(mode)

    def _button(self, mode: str, label: str, button_id: int) -> ViewModeButton:
        button = ViewModeButton(mode, label)
        self.group.addButton(button, button_id)
        return button

    def _mode_clicked(self, button_id: int) -> None:
        self.mode_changed.emit("matrix" if button_id == 1 else "standard")

    def set_mode(self, mode: str) -> None:
        normalized = "matrix" if mode == "matrix" else "standard"
        self.group.button(1 if normalized == "matrix" else 0).setChecked(True)

    def mode(self) -> str:
        return "matrix" if self.matrix_button.isChecked() else "standard"


class MatrixStatusDot(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = "unknown"
        self.setFixedSize(14, 14)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def set_state(self, state: str) -> None:
        self.state = state
        label = {
            "up": "Up",
            "down": "Down",
            "degraded": "Degraded",
            "paused": "Paused",
        }.get(state, "No data")
        self.setAccessibleName(f"Current status: {label}")
        self.update()

    def paintEvent(self, event) -> None:
        palette = colors(self)
        color = palette.get(self.state, palette["unknown"])
        if self.state == "paused":
            color = palette["disabled"]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(3, 3, 8, 8))


class MatrixRow(QFrame):
    endpoint_selected = Signal(str)

    def __init__(
        self,
        endpoint: Endpoint,
        records: list[HistoryRecord],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.endpoint = endpoint
        self.records = records
        self.setProperty("matrixRow", True)
        self.setProperty("endpointId", endpoint.id)
        self.setFixedHeight(int(StatusBars.BLOCK_HEIGHT + StatusBars.BLOCK_GAP))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(8)
        self.title = ElidedLabel(endpoint.name)
        self.title.setProperty("matrixName", True)
        self.title.setFixedWidth(IDENTITY_WIDTH)
        self.title.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.status_bars = StatusBars(records[: StatusBars.BLOCK_COUNT], compact=True)
        self.status_bars.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.status_dot = MatrixStatusDot()
        layout.addWidget(self.title)
        layout.addWidget(self.status_bars, 1)
        layout.addWidget(self.status_dot)
        for child in (self.title, self.status_bars, self.status_dot):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.update_data(endpoint, records, animate=False)

    def update_data(
        self,
        endpoint: Endpoint,
        records: list[HistoryRecord],
        *,
        animate: bool = True,
    ) -> None:
        self.endpoint = endpoint
        self.records = records
        self.title.setText(endpoint.name)
        self.status_bars.set_records(
            records[: StatusBars.BLOCK_COUNT], animate=animate
        )
        latest = records[0] if records else None
        if not endpoint.enabled:
            state = "paused"
        elif latest is None or latest.status == Status.UNKNOWN:
            state = "unknown"
        else:
            state = latest.status.value
        self.status_dot.set_state(state)
        tooltip, accessible = self._details(state, latest)
        self.setToolTip(tooltip)
        self.setAccessibleName(f"Open {endpoint.name}")
        self.setAccessibleDescription(accessible)
        for child in (self.title, self.status_bars, self.status_dot):
            child.setToolTip(tooltip)

    def _details(
        self, state: str, latest: HistoryRecord | None
    ) -> tuple[str, str]:
        state_label = {
            "up": "Up",
            "down": "Down",
            "degraded": "Degraded",
            "paused": "Paused",
        }.get(state, "No data")
        lines = [
            f"<b>{escape(self.endpoint.name)}</b>",
            f"{escape(self.endpoint.endpoint_type.value.upper())} · "
            f"{escape(self.endpoint.target)}",
            f"<b>{escape(state_label)}</b>",
        ]
        plain = [
            self.endpoint.name,
            f"{self.endpoint.endpoint_type.value} {self.endpoint.target}",
            state_label,
        ]
        if latest:
            result = (
                f"{format_time(latest.checked_at)} · {latest.status.value.title()} · "
                f"{latest.response_ms:.0f} ms"
            )
            lines.append(escape(result))
            plain.append(result)
            if latest.status != Status.UP and latest.message.strip():
                reason = latest.message.strip()
                if len(reason) > 260:
                    reason = reason[:257].rstrip() + "…"
                lines.append(escape(reason))
                plain.append(reason)
        return (
            "<div style='max-width:380px'>" + "<br>".join(lines) + "</div>",
            ". ".join(plain),
        )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.endpoint_selected.emit(self.endpoint.id)
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event) -> None:
        QToolTip.showText(
            self.mapToGlobal(self.rect().bottomLeft()), self.toolTip(), self, self.rect()
        )
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        QToolTip.hideText()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.endpoint_selected.emit(self.endpoint.id)
            event.accept()
            return
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.focusNextPrevChild(event.key() == Qt.Key_Down)
            event.accept()
            return
        super().keyPressEvent(event)


class MatrixGridCard(QFrame):
    endpoint_selected = Signal(str)

    def __init__(
        self,
        endpoints: list[Endpoint],
        histories: dict[str, list[HistoryRecord]],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setProperty("card", True)
        self.setProperty("matrixGrid", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(0)
        self.rows: dict[str, MatrixRow] = {}
        for endpoint in endpoints:
            row = MatrixRow(endpoint, histories.get(endpoint.id, []))
            row.endpoint_selected.connect(self.endpoint_selected)
            self.rows[endpoint.id] = row
            layout.addWidget(row)
