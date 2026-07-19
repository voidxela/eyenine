from __future__ import annotations

from html import escape

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .models import Endpoint, HistoryRecord, Status
from .widgets import ElidedLabel, colors, format_time


IDENTITY_WIDTH = 270
CURRENT_WIDTH = 88
MAX_BLOCKS = 50
MIN_BLOCK_WIDTH = 9.0
BLOCK_GAP = 3.0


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
        self.standard_button = self._button("☷", "Standard view", 0)
        self.matrix_button = self._button("▦", "Matrix view", 1)
        layout.addWidget(self.standard_button)
        layout.addWidget(self.matrix_button)
        self.group.idClicked.connect(self._mode_clicked)
        self.set_mode(mode)

    def _button(self, glyph: str, label: str, button_id: int) -> QPushButton:
        button = QPushButton(glyph)
        button.setProperty("viewToggle", True)
        button.setCheckable(True)
        button.setFixedSize(40, 30)
        button.setToolTip(label)
        button.setAccessibleName(label)
        self.group.addButton(button, button_id)
        return button

    def _mode_clicked(self, button_id: int) -> None:
        self.mode_changed.emit("matrix" if button_id == 1 else "standard")

    def set_mode(self, mode: str) -> None:
        normalized = "matrix" if mode == "matrix" else "standard"
        self.group.button(1 if normalized == "matrix" else 0).setChecked(True)

    def mode(self) -> str:
        return "matrix" if self.matrix_button.isChecked() else "standard"


class MatrixHeader(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("matrixHeader", True)
        self.setFixedHeight(32)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(12)
        identity = QLabel("ENDPOINT")
        identity.setProperty("eyebrow", True)
        identity.setFixedWidth(IDENTITY_WIDTH)
        history = QLabel("RECENT CHECKS  ·  OLDEST → NEWEST")
        history.setProperty("eyebrow", True)
        layout.addWidget(identity)
        layout.addWidget(history, 1)
        self.density_label = QLabel(f"LAST {MAX_BLOCKS}")
        self.density_label.setProperty("eyebrow", True)
        self.density_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.density_label.setFixedWidth(CURRENT_WIDTH)
        self.density_label.setToolTip(
            "The matrix shows the newest checks that fit. Each block is one check."
        )
        layout.addWidget(self.density_label)

    def set_visible_count(self, count: int) -> None:
        self.density_label.setText(f"LAST {count}")


class MatrixIdentity(QFrame):
    clicked = Signal()

    def __init__(self, endpoint: Endpoint, parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("matrixIdentity", True)
        self.setFixedWidth(IDENTITY_WIDTH)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(
            f"Open {endpoint.name}, {endpoint.endpoint_type.value} endpoint, {endpoint.target}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 6, 3)
        layout.setSpacing(9)
        icon = QLabel("↗" if endpoint.endpoint_type.value == "url" else "◎")
        icon.setProperty("endpointTypeIcon", True)
        icon.setAlignment(Qt.AlignCenter)
        icon.setFixedSize(26, 26)
        icon.setToolTip(f"{endpoint.endpoint_type.value.upper()} endpoint")
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(1)
        name = ElidedLabel(endpoint.name)
        name.setProperty("matrixName", True)
        target = ElidedLabel(endpoint.target)
        target.setProperty("muted", True)
        target.setProperty("technical", True)
        target.setProperty("matrixTarget", True)
        text.addWidget(name)
        text.addWidget(target)
        layout.addWidget(icon)
        layout.addLayout(text, 1)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class MatrixTimeline(QWidget):
    """A lightweight timeline with per-block pointer and keyboard interaction."""

    record_activated = Signal(int)
    visible_count_changed = Signal(int)

    def __init__(
        self,
        endpoint: Endpoint,
        records: list[HistoryRecord],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.endpoint = endpoint
        self.records: list[HistoryRecord] = []
        self._hover_index = -1
        self._focus_index = -1
        self._visible_count = 0
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumWidth(160)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(f"Recent checks for {endpoint.name}")
        self.setAccessibleDescription(
            "Use Left and Right Arrow keys to inspect checks and Enter to open the endpoint."
        )
        self.set_records(records)

    @property
    def visible_count(self) -> int:
        return self._visible_count or self._calculate_visible_count()

    def set_records(self, records: list[HistoryRecord]) -> None:
        # Database histories are newest first; painting reads oldest to newest.
        self.records = list(reversed(records[:MAX_BLOCKS]))
        self._focus_index = self._calculate_visible_count() - 1
        self._update_accessible_description()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(520, 34)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        count = self._calculate_visible_count()
        if count != self._visible_count:
            self._visible_count = count
            self._focus_index = min(max(0, self._focus_index), count - 1)
            self.visible_count_changed.emit(count)
        self.update()

    def _calculate_visible_count(self) -> int:
        width = max(1, self.contentsRect().width())
        fitting = int((width + BLOCK_GAP) / (MIN_BLOCK_WIDTH + BLOCK_GAP))
        return max(1, min(MAX_BLOCKS, fitting))

    def _slots(self) -> list[HistoryRecord | None]:
        count = self._calculate_visible_count()
        shown = self.records[-count:]
        return [None] * (count - len(shown)) + shown

    def _geometry(self) -> tuple[list[HistoryRecord | None], float, float]:
        slots = self._slots()
        gap = BLOCK_GAP
        width = max(
            MIN_BLOCK_WIDTH,
            (self.contentsRect().width() - gap * (len(slots) - 1)) / len(slots),
        )
        return slots, width, gap

    def _block_rect(self, index: int) -> QRectF:
        _, width, gap = self._geometry()
        return QRectF(index * (width + gap), 5, width, self.height() - 10)

    def _index_at(self, x: float, y: float) -> int:
        slots, width, gap = self._geometry()
        if y < 3 or y > self.height() - 3:
            return -1
        index = int(x / (width + gap))
        if index < 0 or index >= len(slots):
            return -1
        return index if self._block_rect(index).contains(x, y) else -1

    def _state_for(self, index: int, record: HistoryRecord | None) -> str:
        if record is not None:
            return record.status.value
        if not self.endpoint.enabled:
            return "paused"
        if not self.records and index == self._calculate_visible_count() - 1:
            return "pending"
        return "no_data"

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(self.rect())
        palette = colors(self)
        slots, _, _ = self._geometry()
        newest_record = max(
            (index for index, record in enumerate(slots) if record is not None),
            default=-1,
        )
        for index, record in enumerate(slots):
            rect = self._block_rect(index)
            state = self._state_for(index, record)
            self._paint_block(painter, rect, state, palette, muted=not self.endpoint.enabled)
            if index == newest_record:
                painter.setPen(QPen(QColor(palette["border_strong"]), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
            if self.hasFocus() and index == self._focus_index:
                painter.setPen(QPen(QColor(palette["focus"]), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(-1, -2, 1, 2), 4, 4)

    def _paint_block(
        self,
        painter: QPainter,
        rect: QRectF,
        state: str,
        palette: dict[str, str],
        *,
        muted: bool,
    ) -> None:
        path = QPainterPath()
        path.addRoundedRect(rect, 3, 3)
        alpha = 105 if muted else 255
        if state == "up":
            fill, outline, style = palette["up_surface"], palette["up"], Qt.SolidLine
        elif state == "down":
            fill, outline, style = palette["down"], palette["down"], Qt.SolidLine
        elif state == "degraded":
            fill, outline, style = palette["degraded_surface"], palette["degraded"], Qt.SolidLine
        elif state == "pending":
            fill, outline, style = palette["primary_soft"], palette["primary"], Qt.DotLine
        elif state == "paused":
            fill, outline, style = palette["surface_sunken"], palette["disabled"], Qt.SolidLine
        else:
            fill, outline, style = palette["surface_alt"], palette["border_strong"], Qt.DashLine
        fill_color = QColor(fill)
        outline_color = QColor(outline)
        if state == "up":
            # Healthy history should read as a calm field instead of a wall of
            # high-emphasis green, especially in the dark theme.
            fill_color.setAlpha(165 if not muted else 95)
            outline_color.setAlpha(105 if not muted else 72)
        else:
            fill_color.setAlpha(alpha)
            outline_color.setAlpha(max(125, alpha))
        painter.setPen(QPen(outline_color, 1, style))
        painter.setBrush(fill_color)
        painter.drawPath(path)
        painter.save()
        painter.setClipPath(path)
        if state == "down":
            marker = QColor(palette["surface"])
            marker.setAlpha(185 if not muted else 110)
            painter.setPen(QPen(marker, 1.4))
            painter.drawLine(rect.left() + 2, rect.bottom() - 3, rect.right() - 2, rect.top() + 3)
        elif state == "degraded":
            painter.setPen(QPen(outline_color, 2))
            painter.drawLine(rect.left() + 2, rect.top() + 3, rect.right() - 2, rect.top() + 3)
        elif state == "pending":
            painter.setPen(Qt.NoPen)
            painter.setBrush(outline_color)
            painter.drawEllipse(rect.center(), 2.0, 2.0)
        elif state == "paused":
            painter.setPen(QPen(outline_color, 1.4))
            center = rect.center().x()
            painter.drawLine(center - 2, rect.top() + 6, center - 2, rect.bottom() - 6)
            painter.drawLine(center + 2, rect.top() + 6, center + 2, rect.bottom() - 6)
        painter.restore()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.position().x(), event.position().y())
        if index != self._hover_index:
            self._hover_index = index
            if index >= 0:
                self._show_details(index, event.globalPosition().toPoint())
            else:
                QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_index = -1
        QToolTip.hideText()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            index = self._index_at(event.position().x(), event.position().y())
            if index >= 0:
                self._focus_index = index
                self.setFocus(Qt.MouseFocusReason)
                self._activate(index)
                self.update()
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event) -> None:
        self._focus_index = max(0, self._calculate_visible_count() - 1)
        self._show_focused_details()
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        QToolTip.hideText()
        self.update()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        count = self._calculate_visible_count()
        if event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End):
            if event.key() == Qt.Key_Left:
                self._focus_index = max(0, self._focus_index - 1)
            elif event.key() == Qt.Key_Right:
                self._focus_index = min(count - 1, self._focus_index + 1)
            elif event.key() == Qt.Key_Home:
                self._focus_index = 0
            else:
                self._focus_index = count - 1
            self._show_focused_details()
            self.update()
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._activate(self._focus_index)
            event.accept()
            return
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.focusNextPrevChild(event.key() == Qt.Key_Down)
            event.accept()
            return
        super().keyPressEvent(event)

    def _activate(self, index: int) -> None:
        slots = self._slots()
        if 0 <= index < len(slots) and slots[index] is not None:
            self.record_activated.emit(slots[index].id)

    def _show_focused_details(self) -> None:
        if self._focus_index < 0:
            return
        rect = self._block_rect(self._focus_index)
        self._show_details(
            self._focus_index, self.mapToGlobal(rect.bottomLeft().toPoint())
        )

    def _show_details(self, index: int, global_position) -> None:
        html, plain = self._details(index)
        self.setAccessibleDescription(plain)
        QToolTip.showText(
            global_position,
            html,
            self,
            self._block_rect(index).toAlignedRect(),
            10_000,
        )

    def _update_accessible_description(self) -> None:
        if self._focus_index >= 0:
            _, plain = self._details(self._focus_index)
            self.setAccessibleDescription(plain)

    def _details(self, index: int) -> tuple[str, str]:
        slots = self._slots()
        record = slots[index] if 0 <= index < len(slots) else None
        state = self._state_for(index, record)
        if record is None:
            label = {
                "paused": "Paused",
                "pending": "Pending first check",
                "no_data": "No data",
            }.get(state, "No data")
            plain = f"{self.endpoint.name}. {label}. {self.endpoint.target}."
            html = (
                "<div style='max-width:380px'>"
                f"<b>{escape(self.endpoint.name)}</b><br>"
                f"{escape(label)}<br>"
                f"<span>{escape(self.endpoint.endpoint_type.value.upper())} · "
                f"{escape(self.endpoint.target)}</span></div>"
            )
            return html, plain
        status = "No data" if record.status == Status.UNKNOWN else record.status.value.title()
        response = f"{record.response_ms:.0f} ms"
        reason = record.message.strip()
        if len(reason) > 260:
            reason = reason[:257].rstrip() + "…"
        plain_parts = [
            self.endpoint.name,
            format_time(record.checked_at),
            status,
            response,
        ]
        if reason and record.status != Status.UP:
            plain_parts.append(reason)
        plain_parts.append(f"{self.endpoint.endpoint_type.value} {self.endpoint.target}")
        lines = [
            f"<b>{escape(self.endpoint.name)}</b>",
            escape(format_time(record.checked_at)),
            f"<b>{escape(status)}</b> · {escape(response)}",
        ]
        if reason and record.status != Status.UP:
            lines.append(escape(reason))
        lines.append(
            f"{escape(self.endpoint.endpoint_type.value.upper())} · {escape(self.endpoint.target)}"
        )
        return (
            "<div style='max-width:380px'>" + "<br>".join(lines) + "</div>",
            ". ".join(plain_parts),
        )


class MatrixRow(QFrame):
    endpoint_selected = Signal(str)
    visible_count_changed = Signal(int)

    def __init__(
        self,
        endpoint: Endpoint,
        records: list[HistoryRecord],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.endpoint = endpoint
        self.setProperty("matrixRow", True)
        self.setProperty("endpointId", endpoint.id)
        self.setFixedHeight(64)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(12)
        self.identity = MatrixIdentity(endpoint)
        self.identity.clicked.connect(
            lambda: self.endpoint_selected.emit(self.endpoint.id)
        )
        self.timeline = MatrixTimeline(endpoint, records)
        self.timeline.record_activated.connect(
            lambda _record_id: self.endpoint_selected.emit(self.endpoint.id)
        )
        self.timeline.visible_count_changed.connect(self.visible_count_changed)
        self.current = QLabel()
        self.current.setProperty("matrixCurrent", True)
        self.current.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.current.setFixedWidth(CURRENT_WIDTH)
        layout.addWidget(self.identity)
        layout.addWidget(self.timeline, 1)
        layout.addWidget(self.current)
        self.update_data(endpoint, records)

    def update_data(self, endpoint: Endpoint, records: list[HistoryRecord]) -> None:
        self.endpoint = endpoint
        self.timeline.endpoint = endpoint
        self.timeline.set_records(records)
        latest = records[0] if records else None
        if not endpoint.enabled:
            state, text = "paused", "Ⅱ  Paused"
        elif latest is None or latest.status == Status.UNKNOWN:
            state, text = "unknown", "○  No data"
        elif latest.status == Status.DOWN:
            state, text = "down", "!  Down"
        elif latest.status == Status.DEGRADED:
            state, text = "degraded", "▲  Degraded"
        else:
            state, text = "up", "●  Up"
        self.current.setText(text)
        self.current.setProperty("matrixState", state)
        self.current.setAccessibleName(f"Current state: {text.replace('Ⅱ', '').strip()}")
        self.current.setToolTip(
            f"Latest result · {format_time(latest.checked_at)}" if latest else text.strip()
        )
        self.current.style().unpolish(self.current)
        self.current.style().polish(self.current)
