from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import (
    QDateTime,
    QEasingCurve,
    QEvent,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .alerts import SecretStore, validate_smtp_connection
from .database import Database
from .exporter import export_history
from .matrix import MatrixGridCard, MatrixRow, SlideViewContainer, ViewSwitcher
from .models import Endpoint, HistoryRecord, Status
from .widgets import (
    ClickableCard,
    ElidedLabel,
    LatencyChart,
    StatCard,
    StatusBadge,
    StatusBars,
    clear_layout,
    colors,
    format_time,
    format_short_time,
)


def page_shell() -> tuple[QScrollArea, QWidget, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    content.setMinimumWidth(0)
    content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    layout = QVBoxLayout(content)
    layout.setContentsMargins(32, 28, 32, 36)
    layout.setSpacing(20)
    scroll.setWidget(content)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return scroll, content, layout


class ScrollSafeComboBox(QComboBox):
    """Let a surrounding scroll area own the wheel instead of changing values."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:
        event.ignore()


class ExportRangeDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose export range")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        note = _muted("Choose which checks to include in the exported file.")
        layout.addWidget(note)
        form = QFormLayout()
        self.preset = QComboBox()
        self.preset.addItem("Last 24 hours", "1d")
        self.preset.addItem("Last 7 days", "7d")
        self.preset.addItem("Last 30 days", "30d")
        self.preset.addItem("Last 90 days", "90d")
        self.preset.addItem("All history", "all")
        self.preset.addItem("Custom range", "custom")
        self.start = QDateTimeEdit()
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("MMM d, yyyy  h:mm AP")
        self.end = QDateTimeEdit()
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("MMM d, yyyy  h:mm AP")
        form.addRow("Range", self.preset)
        form.addRow("From", self.start)
        form.addRow("Through", self.end)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        buttons.button(QDialogButtonBox.Save).setText("Continue")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.preset.currentIndexChanged.connect(self._sync_range)
        self.start.dateTimeChanged.connect(self._range_edited)
        self.end.dateTimeChanged.connect(self._range_edited)
        self._updating_range = False
        self.preset.setCurrentIndex(self.preset.findData("30d"))
        self._sync_range()

    def _sync_range(self) -> None:
        selection = self.preset.currentData()
        if selection not in ("all", "custom"):
            days = int(str(selection).removesuffix("d"))
            now = QDateTime.currentDateTime()
            self._updating_range = True
            try:
                self.end.setDateTime(now)
                self.start.setDateTime(now.addDays(-days))
            finally:
                self._updating_range = False

    def _range_edited(self) -> None:
        if self._updating_range or self.preset.currentData() == "custom":
            return
        self.preset.setCurrentIndex(self.preset.findData("custom"))

    def accept(self) -> None:
        if self.preset.currentData() != "all" and self.start.dateTime() > self.end.dateTime():
            QMessageBox.warning(self, "Invalid export range", "The start of the range must be before its end.")
            return
        super().accept()

    def selected_range(self) -> tuple[str | None, str | None]:
        if self.preset.currentData() == "all":
            return None, None
        since = datetime.fromtimestamp(self.start.dateTime().toSecsSinceEpoch(), UTC).isoformat(timespec="milliseconds")
        until = datetime.fromtimestamp(self.end.dateTime().toSecsSinceEpoch(), UTC).isoformat(timespec="milliseconds")
        return since, until


def request_export_range(parent: QWidget) -> tuple[str | None, str | None] | None:
    dialog = ExportRangeDialog(parent)
    if dialog.exec() != QDialog.Accepted:
        return None
    return dialog.selected_range()


def export_default_path(
    subject: str, extension: str, since: str | None, until: str | None
) -> str:
    documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
    directory = Path(documents) if documents else Path.home() / "Documents"
    slug = re.sub(r"[^a-z0-9]+", "-", subject.casefold()).strip("-") or "endpoint"
    if since is None and until is None:
        date_range = "all-history"
    else:
        start = datetime.fromisoformat(since).date().isoformat() if since else "beginning"
        end = datetime.fromisoformat(until).date().isoformat() if until else "present"
        date_range = f"{start}-to-{end}"
    return str(directory / f"eyenine-{slug}-{date_range}.{extension}")


class DashboardPage(QWidget):
    endpoint_selected = Signal(str)
    add_requested = Signal()
    VIEW_TRANSITION_MS = 240

    def __init__(self, database: Database, parent=None):
        super().__init__(parent)
        self.database = database
        saved_view = self.database.get_setting("dashboard_view", "standard")
        self._view_mode = "matrix" if saved_view == "matrix" else "standard"
        self._pending_view_mode: str | None = None
        self._matrix_rows: dict[str, MatrixRow] = {}
        self._incoming_matrix_rows: dict[str, MatrixRow] = {}
        self._refresh_after_transition = False
        self._locked_scroll_value = 0
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.scroll, _, self.content_layout = page_shell()
        self.scroll.viewport().installEventFilter(self)
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._enforce_locked_scroll
        )
        root.addWidget(self.scroll)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("Endpoint overview")
        title.setProperty("heading", True)
        subtitle = QLabel("Keep every endpoint in sight.")
        subtitle.setProperty("muted", True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        self.add_button = QPushButton("+  Add endpoint")
        self.add_button.setProperty("primary", True)
        self.add_button.clicked.connect(self.add_requested)
        header.addLayout(titles)
        header.addStretch()
        header.addWidget(self.add_button)
        self.content_layout.addLayout(header)

        self.stats = QHBoxLayout()
        self.total_stat = StatCard("Endpoints")
        self.up_stat = StatCard("Operational")
        self.incident_stat = StatCard("Needs attention")
        self.sla_stat = StatCard("Average 24h SLA")
        for card in (self.total_stat, self.up_stat, self.incident_stat, self.sla_stat):
            self.stats.addWidget(card)
        self.content_layout.addLayout(self.stats)

        tools = QHBoxLayout()
        section = QLabel("Your endpoints")
        section.setProperty("subheading", True)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search endpoints…")
        self.search.setMaximumWidth(280)
        saved_search = self.database.get_setting("dashboard_search", "")
        self.search.setText(saved_search if isinstance(saved_search, str) else "")
        self.search.textChanged.connect(self._search_changed)
        self.view_switcher = ViewSwitcher(self._view_mode)
        self.view_switcher.mode_changed.connect(self._set_view)
        tools.addWidget(section)
        tools.addStretch()
        tools.addWidget(self.view_switcher)
        tools.addWidget(self.search)
        self.content_layout.addLayout(tools)

        self.cards_widget = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_widget)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(12)
        self.results_container = SlideViewContainer()
        self.results_container.set_active(self.cards_widget)
        self.results_container.transition_finished.connect(
            self._finish_view_transition
        )
        self.content_layout.addWidget(self.results_container)
        self.content_layout.addStretch()

    def refresh(self) -> None:
        if self._pending_view_mode is not None:
            self._refresh_after_transition = True
            return
        self._matrix_rows = self._populate_results(
            self.cards_layout, self._view_mode
        )
        self.results_container.sync_height()
        # QStackedWidget can expose this page and rebuild it in the same event
        # turn. Re-measure once Qt has completed that layout pass so the clipped
        # result viewport cannot retain its hidden-page height.
        QTimer.singleShot(0, self.results_container.sync_height)

    def _populate_results(
        self, layout: QVBoxLayout, mode: str
    ) -> dict[str, MatrixRow]:
        clear_layout(layout)
        matrix_rows: dict[str, MatrixRow] = {}
        endpoints = self.database.list_endpoints()
        latest = self.database.latest_statuses()
        search = self.search.text().strip().casefold()
        visible = [item for item in endpoints if self._matches_search(item, search)]
        self._update_summary(endpoints, latest)
        if not visible:
            empty = QFrame()
            empty.setProperty("card", True)
            empty_layout = QVBoxLayout(empty)
            empty_layout.setContentsMargins(24, 44, 24, 44)
            heading = QLabel("No endpoints found" if endpoints else "Start with your first endpoint")
            heading.setAlignment(Qt.AlignCenter)
            heading.setProperty("subheading", True)
            note = QLabel("Try a different search." if endpoints else "Add a URL, device, or service for a clear line of sight into its health.")
            note.setProperty("muted", True)
            note.setAlignment(Qt.AlignCenter)
            empty_layout.addWidget(heading)
            empty_layout.addWidget(note)
            layout.addWidget(empty)
            return matrix_rows
        if mode == "matrix":
            layout.setSpacing(12)
            histories = self.database.history_by_endpoint(
                [endpoint.id for endpoint in visible], limit_per_endpoint=44
            )
            grid = MatrixGridCard(visible, histories)
            grid.endpoint_selected.connect(self.endpoint_selected)
            matrix_rows = grid.rows
            layout.addWidget(grid)
            return matrix_rows
        layout.setSpacing(12)
        for endpoint in visible:
            layout.addWidget(
                self._endpoint_card(endpoint, latest.get(endpoint.id))
            )
        return matrix_rows

    def refresh_endpoint(self, endpoint_id: str) -> None:
        """Refresh one live card so a completed check does not rebuild the page."""
        endpoint = self.database.get_endpoint(endpoint_id)
        if not endpoint:
            return
        endpoints = self.database.list_endpoints()
        latest = self.database.latest_statuses()
        self._update_summary(endpoints, latest)
        matrix_row = self._matrix_rows.get(endpoint_id)
        if matrix_row:
            matrix_row.update_data(
                endpoint, self.database.history(endpoint.id, limit=44)
            )
            return
        for index in range(self.cards_layout.count()):
            item = self.cards_layout.itemAt(index).widget()
            if item and item.property("endpointId") == endpoint_id:
                self._update_endpoint_card(
                    item, endpoint, latest.get(endpoint_id)
                )
                return

    def _search_changed(self, text: str) -> None:
        self.database.set_setting("dashboard_search", text)
        self.refresh()

    def _set_view(self, mode: str) -> None:
        normalized = "matrix" if mode == "matrix" else "standard"
        if normalized == self._view_mode and self._pending_view_mode is None:
            self.view_switcher.set_mode(normalized)
            return
        if self._pending_view_mode is not None:
            self.view_switcher.animate_to(
                self._pending_view_mode,
                duration=self.VIEW_TRANSITION_MS,
                easing=QEasingCurve.InOutCubic,
            )
            return
        self._pending_view_mode = normalized
        incoming = QWidget()
        incoming_layout = QVBoxLayout(incoming)
        incoming_layout.setContentsMargins(0, 0, 0, 0)
        incoming_layout.setSpacing(12)
        self._incoming_matrix_rows = self._populate_results(
            incoming_layout, normalized
        )
        self.view_switcher.animate_to(
            normalized,
            duration=self.VIEW_TRANSITION_MS,
            easing=QEasingCurve.InOutCubic,
        )
        self.view_switcher.setEnabled(False)
        self.database.set_setting("dashboard_view", normalized)
        self._lock_scroll()
        self.results_container.slide_to(
            incoming,
            direction=1 if normalized == "matrix" else -1,
            duration=self.VIEW_TRANSITION_MS,
            easing=QEasingCurve.InOutCubic,
        )

    def _finish_view_transition(self) -> None:
        if self._pending_view_mode is None:
            return
        self._view_mode = self._pending_view_mode
        active = self.results_container.active_widget
        if active and isinstance(active.layout(), QVBoxLayout):
            self.cards_widget = active
            self.cards_layout = active.layout()
        self._matrix_rows = self._incoming_matrix_rows
        self._incoming_matrix_rows = {}
        self._pending_view_mode = None
        self.view_switcher.setEnabled(True)
        self._unlock_scroll()
        if self._refresh_after_transition:
            self._refresh_after_transition = False
            self.refresh()

    def _lock_scroll(self) -> None:
        vertical = self.scroll.verticalScrollBar()
        horizontal = self.scroll.horizontalScrollBar()
        self._locked_scroll_value = vertical.value()
        vertical.setEnabled(False)
        horizontal.setEnabled(False)

    def _unlock_scroll(self) -> None:
        vertical = self.scroll.verticalScrollBar()
        horizontal = self.scroll.horizontalScrollBar()
        vertical.setEnabled(True)
        horizontal.setEnabled(True)
        vertical.setValue(min(self._locked_scroll_value, vertical.maximum()))

    def _enforce_locked_scroll(self, value: int) -> None:
        if self._pending_view_mode is None or value == self._locked_scroll_value:
            return
        vertical = self.scroll.verticalScrollBar()
        vertical.setValue(min(self._locked_scroll_value, vertical.maximum()))

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.scroll.viewport()
            and self._pending_view_mode is not None
            and event.type() == QEvent.Wheel
        ):
            event.accept()
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _matches_search(endpoint: Endpoint, search: str) -> bool:
        if not search:
            return True
        values = (
            endpoint.name,
            endpoint.target,
            endpoint.endpoint_type.value,
            endpoint.endpoint_type.name,
        )
        return any(search in value.casefold() for value in values)

    def _update_summary(
        self, endpoints: list[Endpoint], latest: dict[str, HistoryRecord]
    ) -> None:
        statuses = [latest[item.id].status if item.id in latest else Status.UNKNOWN for item in endpoints]
        operational = sum(status in (Status.UP, Status.DEGRADED) for status in statuses)
        incidents = sum(status == Status.DOWN for status in statuses)
        sla_values = [self.database.sla(item.id, days=1)[0] for item in endpoints]
        sla_values = [value for value in sla_values if value is not None]
        self.total_stat.value_label.setText(str(len(endpoints)))
        self.total_stat.note_label.setText(f"{sum(item.enabled for item in endpoints)} actively monitored")
        self.up_stat.value_label.setText(str(operational))
        self.up_stat.note_label.setText("Up or within latency threshold")
        self.incident_stat.value_label.setText(str(incidents))
        self.incident_stat.note_label.setText("Open endpoint incidents")
        self.sla_stat.value_label.setText(f"{sum(sla_values)/len(sla_values):.3f}%" if sla_values else "—")
        self.sla_stat.note_label.setText("Across endpoints with data")

    def _endpoint_card(self, endpoint: Endpoint, latest: HistoryRecord | None) -> ClickableCard:
        card = ClickableCard()
        card.setProperty("endpointId", endpoint.id)
        card.setMinimumHeight(134)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        top = QHBoxLayout()
        name_box = QVBoxLayout()
        name = ElidedLabel(endpoint.name)
        name.setStyleSheet("font-size: 16px; font-weight: 680;")
        target = ElidedLabel(endpoint.target)
        target.setProperty("muted", True)
        target.setProperty("technical", True)
        target.setTextInteractionFlags(Qt.TextSelectableByMouse)
        name_box.addWidget(name)
        name_box.addWidget(target)
        status = latest.status if latest else Status.UNKNOWN
        badge = StatusBadge(status)
        top.addLayout(name_box, 1)
        latency = QLabel(f"{latest.response_ms:.0f} ms" if latest else "")
        latency.setProperty("muted", True)
        latency.setProperty("technical", True)
        top.addWidget(latency)
        top.addWidget(badge)
        layout.addLayout(top)
        history = self.database.history(endpoint.id, limit=44)
        status_bars = StatusBars(history)
        layout.addWidget(status_bars)
        bottom = QHBoxLayout()
        sla, count = self.database.sla(endpoint.id, days=1)
        sla_text = f"24h SLA  {sla:.3f}%" if sla is not None else "24h SLA  —"
        sla_label = QLabel(sla_text)
        sla_label.setProperty("muted", True)
        sla_label.setProperty("technical", True)
        checked = QLabel(f"Last check  {format_time(latest.checked_at) if latest else 'Never'}")
        checked.setProperty("muted", True)
        checked.setProperty("technical", True)
        bottom.addWidget(sla_label)
        bottom.addStretch()
        bottom.addWidget(checked)
        layout.addLayout(bottom)
        card.status_badge = badge
        card.latency_label = latency
        card.status_bars = status_bars
        card.sla_label = sla_label
        card.checked_label = checked
        card.clicked.connect(lambda endpoint_id=endpoint.id: self.endpoint_selected.emit(endpoint_id))
        return card

    def _update_endpoint_card(
        self, card: ClickableCard, endpoint: Endpoint, latest: HistoryRecord | None
    ) -> None:
        card.status_badge.set_status(latest.status if latest else Status.UNKNOWN)
        card.latency_label.setText(f"{latest.response_ms:.0f} ms" if latest else "")
        card.status_bars.set_records(self.database.history(endpoint.id, limit=44))
        sla, _ = self.database.sla(endpoint.id, days=1)
        card.sla_label.setText(f"24h SLA  {sla:.3f}%" if sla is not None else "24h SLA  —")
        card.checked_label.setText(
            f"Last check  {format_time(latest.checked_at) if latest else 'Never'}"
        )


class EndpointDetailPage(QWidget):
    back_requested = Signal()
    check_requested = Signal(str)
    edit_requested = Signal(str)
    duplicate_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, database: Database, parent=None):
        super().__init__(parent)
        self.database = database
        self.endpoint_id: str | None = None
        self.status_badge: StatusBadge | None = None
        self.stat_cards: tuple[StatCard, ...] = ()
        self.health_bars: StatusBars | None = None
        self.latency_chart: LatencyChart | None = None
        self.history_table: QTableWidget | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll, _, self.layout = page_shell()
        root.addWidget(scroll)

    def load(self, endpoint_id: str) -> None:
        self.endpoint_id = endpoint_id
        self.refresh()

    def refresh(self) -> None:
        clear_layout(self.layout)
        endpoint = self.database.get_endpoint(self.endpoint_id or "")
        if not endpoint:
            self.back_requested.emit()
            return
        records = self.database.history(endpoint.id, limit=500)
        latest = records[0] if records else None
        top = QHBoxLayout()
        back = QPushButton("←  Dashboard")
        back.clicked.connect(self.back_requested)
        top.addWidget(back)
        top.addStretch()
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: self.duplicate_requested.emit(endpoint.id))
        edit = QPushButton("Edit")
        edit.clicked.connect(lambda: self.edit_requested.emit(endpoint.id))
        check = QPushButton("↻  Check now")
        check.setProperty("primary", True)
        check.clicked.connect(lambda: self.check_requested.emit(endpoint.id))
        top.addWidget(copy)
        top.addWidget(edit)
        top.addWidget(check)
        self.layout.addLayout(top)

        heading_row = QHBoxLayout()
        heading = QVBoxLayout()
        title = ElidedLabel(endpoint.name)
        title.setProperty("heading", True)
        target = ElidedLabel(endpoint.target)
        target.setProperty("muted", True)
        target.setProperty("technical", True)
        target.setTextInteractionFlags(Qt.TextSelectableByMouse)
        heading.addWidget(title)
        heading.addWidget(target)
        heading_row.addLayout(heading, 1)
        self.status_badge = StatusBadge(latest.status if latest else Status.UNKNOWN)
        heading_row.addWidget(self.status_badge)
        self.layout.addLayout(heading_row)

        stats = QHBoxLayout()
        sla1, checks1 = self.database.sla(endpoint.id, days=1)
        sla30, checks30 = self.database.sla(endpoint.id, days=30)
        average = sum(item.response_ms for item in records) / len(records) if records else None
        cards = (
            StatCard("24 hour SLA", f"{sla1:.4f}%" if sla1 is not None else "—", f"{checks1} checks"),
            StatCard("30 day SLA", f"{sla30:.4f}%" if sla30 is not None else "—", f"{checks30} checks"),
            StatCard("Average latency", f"{average:.0f} ms" if average is not None else "—", "Last 500 checks"),
            StatCard("Last checked", format_short_time(latest.checked_at) if latest else "Never", latest.message if latest else "Waiting for first check"),
        )
        for card in cards:
            stats.addWidget(card)
        self.stat_cards = cards
        self.layout.addLayout(stats)

        health = QFrame()
        health.setProperty("card", True)
        health_layout = QVBoxLayout(health)
        health_layout.setContentsMargins(18, 16, 18, 16)
        health_title = QLabel("Recent health")
        health_title.setProperty("subheading", True)
        health_layout.addWidget(health_title)
        self.health_bars = StatusBars(records[:80])
        health_layout.addWidget(self.health_bars)
        self.layout.addWidget(health)

        trend = QFrame()
        trend.setProperty("card", True)
        trend_layout = QVBoxLayout(trend)
        trend_layout.setContentsMargins(18, 16, 18, 16)
        trend_title = QLabel("Response time trend")
        trend_title.setProperty("subheading", True)
        trend_layout.addWidget(trend_title)
        self.latency_chart = LatencyChart(records[:120])
        trend_layout.addWidget(self.latency_chart)
        self.layout.addWidget(trend)

        strategy_card = QFrame()
        strategy_card.setProperty("card", True)
        strategy_layout = QVBoxLayout(strategy_card)
        strategy_layout.setContentsMargins(18, 16, 18, 16)
        strategy_title = QLabel("Monitoring configuration")
        strategy_title.setProperty("subheading", True)
        strategy_layout.addWidget(strategy_title)
        policy = {"all": "Every strategy must pass", "any": "At least one strategy must pass", "threshold": f"{endpoint.success_threshold} strategies must pass"}[endpoint.success_policy]
        strategy_layout.addWidget(_muted(f"{policy} · every {endpoint.interval_seconds}s · {endpoint.timeout_seconds:g}s timeout"))
        for strategy in endpoint.strategies:
            row = QHBoxLayout()
            name = QLabel(strategy.kind.value.upper())
            name.setStyleSheet("font-weight: 680;")
            description = QLabel(_strategy_description(strategy.kind.value, strategy.settings))
            description.setProperty("muted", True)
            row.addWidget(name)
            row.addStretch()
            row.addWidget(description)
            strategy_layout.addLayout(row)
        self.layout.addWidget(strategy_card)

        history_card = QFrame()
        history_card.setProperty("card", True)
        history_layout = QVBoxLayout(history_card)
        history_layout.setContentsMargins(0, 0, 0, 0)
        history_header = QHBoxLayout()
        history_header.setContentsMargins(18, 16, 18, 8)
        history_title = QLabel("Recent checks")
        history_title.setProperty("subheading", True)
        export_csv = QPushButton("Export CSV")
        export_json = QPushButton("Export JSON")
        export_csv.clicked.connect(lambda: self._export(endpoint, "csv"))
        export_json.clicked.connect(lambda: self._export(endpoint, "json"))
        history_header.addWidget(history_title)
        history_header.addStretch()
        history_header.addWidget(export_csv)
        history_header.addWidget(export_json)
        history_layout.addLayout(history_header)
        table = QTableWidget(min(100, len(records)), 4)
        table.setHorizontalHeaderLabels(["Time", "Status", "Response", "Result"])
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self._fill_history_table(table, records)
        table.setMinimumHeight(min(460, 80 + max(1, min(10, len(records))) * 34))
        history_layout.addWidget(table)
        self.history_table = table
        self.layout.addWidget(history_card)

        danger = QFrame()
        danger.setProperty("card", True)
        danger_layout = QHBoxLayout(danger)
        danger_layout.setContentsMargins(18, 16, 18, 16)
        danger_text = QVBoxLayout()
        danger_title = QLabel("Delete endpoint")
        danger_title.setStyleSheet("font-weight: 680;")
        danger_text.addWidget(danger_title)
        danger_text.addWidget(_muted("Permanently removes this endpoint and all of its historical checks."))
        delete = QPushButton("Delete endpoint")
        delete.setProperty("danger", True)
        delete.clicked.connect(lambda: self.delete_requested.emit(endpoint.id))
        danger_layout.addLayout(danger_text)
        danger_layout.addStretch()
        danger_layout.addWidget(delete)
        self.layout.addWidget(danger)
        self.layout.addStretch()

    def refresh_live(self) -> None:
        """Update check-driven content in place so charts can transition smoothly."""
        endpoint = self.database.get_endpoint(self.endpoint_id or "")
        if not endpoint or not self.status_badge or not self.stat_cards:
            return
        records = self.database.history(endpoint.id, limit=500)
        latest = records[0] if records else None
        self.status_badge.set_status(latest.status if latest else Status.UNKNOWN)
        sla1, checks1 = self.database.sla(endpoint.id, days=1)
        sla30, checks30 = self.database.sla(endpoint.id, days=30)
        average = sum(item.response_ms for item in records) / len(records) if records else None
        values = (
            (f"{sla1:.4f}%" if sla1 is not None else "—", f"{checks1} checks"),
            (f"{sla30:.4f}%" if sla30 is not None else "—", f"{checks30} checks"),
            (f"{average:.0f} ms" if average is not None else "—", "Last 500 checks"),
            (
                format_short_time(latest.checked_at) if latest else "Never",
                latest.message if latest else "Waiting for first check",
            ),
        )
        for card, (value, note) in zip(self.stat_cards, values):
            card.value_label.setText(value)
            card.note_label.setText(note)
        if self.health_bars:
            self.health_bars.set_records(records[:80])
        if self.latency_chart:
            self.latency_chart.set_records(records[:120])
        if self.history_table:
            self.history_table.setUpdatesEnabled(False)
            try:
                self._fill_history_table(self.history_table, records)
                self.history_table.setMinimumHeight(
                    min(460, 80 + max(1, min(10, len(records))) * 34)
                )
            finally:
                self.history_table.setUpdatesEnabled(True)
                self.history_table.update()

    def _fill_history_table(
        self, table: QTableWidget, records: list[HistoryRecord]
    ) -> None:
        table.setRowCount(min(100, len(records)))
        palette = colors(self)
        for row, record in enumerate(records[:100]):
            table.setItem(row, 0, QTableWidgetItem(format_time(record.checked_at)))
            status_item = QTableWidgetItem(record.status.value.upper())
            status_item.setForeground(QColor(palette.get(record.status.value, palette["unknown"])))
            table.setItem(row, 1, status_item)
            table.setItem(row, 2, QTableWidgetItem(f"{record.response_ms:.1f} ms"))
            table.setItem(row, 3, QTableWidgetItem(record.message))

    def _export(self, endpoint: Endpoint, extension: str) -> None:
        selected_range = request_export_range(self)
        if selected_range is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export endpoint history",
            export_default_path(endpoint.name, extension, *selected_range),
            "CSV files (*.csv)" if extension == "csv" else "JSON files (*.json)",
        )
        if filename:
            since, until = selected_range
            count = export_history(
                self.database, filename, endpoint_id=endpoint.id, since=since, until=until
            )
            QMessageBox.information(self, "Export complete", f"Exported {count:,} checks.")


class SMTPTestThread(QThread):
    completed = Signal(bool, str)

    def __init__(self, config: dict, password: str, parent=None):
        super().__init__(parent)
        self.config = config
        self.password = password

    def run(self) -> None:
        self.completed.emit(*validate_smtp_connection(self.config, self.password))


class SMTPConfigDialog(QDialog):
    def __init__(
        self,
        config: dict | None = None,
        saved_password: str = "",
        parent=None,
    ):
        super().__init__(parent)
        config = config or {}
        editing = bool(config.get("host"))
        self.setWindowTitle("Edit SMTP configuration" if editing else "Add SMTP configuration")
        self.setMinimumWidth(560)
        self.test_succeeded = False
        self.verification_detail = ""
        self.resolved_password = saved_password
        self._saved_password = saved_password
        self._worker: SMTPTestThread | None = None
        layout = QVBoxLayout(self)
        note = _muted(
            "EyeNine will connect to the server and authenticate before saving. "
            "The test does not send an email."
        )
        layout.addWidget(note)
        form = QFormLayout()
        self.host = QLineEdit(str(config.get("host", "")))
        self.host.setPlaceholderText("smtp.example.com")
        self.port = QSpinBox()
        self.port.setRange(1, 65_535)
        self.port.setValue(int(config.get("port", 587)))
        self.port.setMaximumWidth(160)
        self.security = ScrollSafeComboBox()
        self.security.addItem("STARTTLS", "starttls")
        self.security.addItem("SSL/TLS", "ssl")
        self.security.addItem("None", "none")
        self.security.setCurrentIndex(
            max(0, self.security.findData(config.get("security", "starttls")))
        )
        self.security.setMaximumWidth(220)
        self.username = QLineEdit(str(config.get("username", "")))
        self.username.setPlaceholderText("Optional")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText(
            "Leave blank to keep the saved password" if saved_password else "Optional"
        )
        self.email_from = QLineEdit(str(config.get("from", "")))
        self.email_from.setPlaceholderText("EyeNine <alerts@yourdomain.com>")
        self.email_to = QLineEdit(str(config.get("to", "")))
        self.email_to.setPlaceholderText("you@example.com, oncall@example.com")
        form.addRow("SMTP server", self.host)
        form.addRow("Port", self.port)
        form.addRow("Security", self.security)
        form.addRow("Username", self.username)
        form.addRow("Password", self.password)
        form.addRow("From", self.email_from)
        form.addRow("Recipients", self.email_to)
        layout.addLayout(form)
        self.test_status = QLabel("")
        self.test_status.setWordWrap(True)
        self.test_status.setProperty("muted", True)
        layout.addWidget(self.test_status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        self.test_button = self.buttons.button(QDialogButtonBox.Ok)
        self.test_button.setText("Test and save")
        self.test_button.setProperty("primary", True)
        self.buttons.accepted.connect(self._start_test)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _start_test(self) -> None:
        if not self.host.text().strip():
            QMessageBox.warning(self, "SMTP server required", "Enter an SMTP server hostname.")
            return
        if not self.email_from.text().strip() or not self.email_to.text().strip():
            QMessageBox.warning(
                self, "Email addresses required", "Enter a sender and at least one recipient."
            )
            return
        password = self.password.text() or self._saved_password
        if self.username.text().strip() and not password:
            QMessageBox.warning(
                self, "Password required", "Enter the password for the SMTP username."
            )
            return
        self.test_button.setEnabled(False)
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(False)
        self.test_status.setStyleSheet("")
        self.test_status.setText("Testing SMTP connection…")
        self._worker = SMTPTestThread(self.configuration(), password, self)
        self._worker.completed.connect(self._test_completed)
        self._worker.start()

    def _test_completed(self, success: bool, detail: str) -> None:
        self.test_status.setText(detail)
        if success:
            if self._worker:
                self._worker.wait()
            self.test_succeeded = True
            self.verification_detail = detail
            self.resolved_password = self.password.text() or self._saved_password
            super().accept()
            return
        self.test_status.setStyleSheet(f"color: {colors(self)['down']};")
        self.test_button.setEnabled(True)
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(True)

    def reject(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        super().reject()

    def configuration(self) -> dict:
        return {
            "host": self.host.text().strip(),
            "port": self.port.value(),
            "security": self.security.currentData(),
            "username": self.username.text().strip(),
            "from": self.email_from.text().strip(),
            "to": self.email_to.text().strip(),
        }


class SettingsPage(QWidget):
    theme_changed = Signal(str)

    def __init__(self, database: Database, secrets: SecretStore, parent=None):
        super().__init__(parent)
        self.database = database
        self.secrets = secrets
        self._loading = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll, _, layout = page_shell()
        root.addWidget(scroll)
        title = QLabel("Settings")
        title.setProperty("heading", True)
        subtitle = QLabel("Vigilance without visual noise — tune appearance, storage, alerts, and exports.")
        subtitle.setProperty("muted", True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        appearance = QGroupBox("Appearance")
        appearance_form = QFormLayout(appearance)
        self.theme = ScrollSafeComboBox()
        self.theme.setMaximumWidth(520)
        self.theme.addItem("Follow system", "system")
        self.theme.addItem("Light", "light")
        self.theme.addItem("Dark", "dark")
        appearance_form.addRow("Color mode", self.theme)
        layout.addWidget(appearance)

        storage = QGroupBox("History and cleanup")
        storage_form = QFormLayout(storage)
        self.cleanup_enabled = QCheckBox("Automatically remove old checks")
        self.retention = ScrollSafeComboBox()
        for days in (30, 60, 90, 180, 365, 730, 1825, 3650):
            self.retention.addItem(f"{days:,} days", days)
        self.retention.addItem("Forever", "unlimited")
        self.retention.setCurrentIndex(self.retention.findData(90))
        self.retention.setMaximumWidth(260)
        self.cleanup_now = QPushButton("Clean up now")
        self.cleanup_now.setMaximumWidth(180)
        self.cleanup_now.clicked.connect(self._cleanup)
        storage_form.addRow(self.cleanup_enabled)
        storage_form.addRow("Keep history for", self.retention)
        storage_form.addRow("", self.cleanup_now)
        layout.addWidget(storage)

        email = QGroupBox("Email alerts · SMTP")
        email_layout = QVBoxLayout(email)
        self.account_summary = QLabel()
        self.account_summary.setWordWrap(True)
        self.account_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.account_summary.setProperty("muted", True)
        account_buttons = QHBoxLayout()
        self.account_action = QPushButton("Add SMTP configuration")
        self.account_action.setMaximumWidth(220)
        self.account_action.clicked.connect(self._account_action_requested)
        self.remove_account = QPushButton("Remove configuration")
        self.remove_account.setProperty("danger", True)
        self.remove_account.setMaximumWidth(220)
        self.remove_account.clicked.connect(self._remove_smtp_config)
        account_buttons.addWidget(self.account_action)
        account_buttons.addWidget(self.remove_account)
        account_buttons.addStretch()
        email_layout.addWidget(self.account_summary)
        email_layout.addLayout(account_buttons)
        layout.addWidget(email)

        data = QGroupBox("Export all data")
        data_layout = QHBoxLayout(data)
        note = _muted("Download every historical check in a portable format.")
        note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        csv_button = QPushButton("Export CSV")
        json_button = QPushButton("Export JSON")
        csv_button.clicked.connect(lambda: self._export("csv"))
        json_button.clicked.connect(lambda: self._export("json"))
        data_layout.addWidget(note, 1)
        data_layout.addWidget(csv_button)
        data_layout.addWidget(json_button)
        layout.addWidget(data)

        layout.addStretch()
        self.load()
        self.theme.currentIndexChanged.connect(self._theme_selection_changed)
        self.cleanup_enabled.toggled.connect(self._storage_changed)
        self.retention.currentIndexChanged.connect(self._retention_selection_changed)
        self._sync_cleanup_controls()

    def _theme_selection_changed(self) -> None:
        if self._loading:
            return
        preference = self.theme.currentData()
        if preference not in ("system", "light", "dark"):
            return
        self.database.set_setting("theme", preference)
        self.theme_changed.emit(preference)

    def load(self) -> None:
        self._loading = True
        try:
            preference = self.database.get_setting("theme", "system")
            self.theme.setCurrentIndex(max(0, self.theme.findData(preference)))
            cleanup = self.database.get_setting("cleanup", {"enabled": True, "days": 90})
            self.cleanup_enabled.setChecked(bool(cleanup.get("enabled", True)))
            days = cleanup.get("days", 90)
            self._set_retention_days(int(days) if days else None)
            self._sync_cleanup_controls()
            self._refresh_smtp_config()
        finally:
            self._loading = False

    def _retention_selection_changed(self) -> None:
        self._sync_cleanup_controls()
        self._storage_changed()

    def _storage_changed(self) -> None:
        if self._loading:
            return
        self.database.set_setting(
            "cleanup",
            {"enabled": self.cleanup_enabled.isChecked(), "days": self._retention_days()},
        )

    def _account_action_requested(self) -> None:
        config = self.database.get_setting("smtp", {})
        dialog = SMTPConfigDialog(
            config,
            self.secrets.get("smtp_password"),
            self,
        )
        if dialog.exec() != QDialog.Accepted or not dialog.test_succeeded:
            return
        saved = dialog.configuration()
        saved.update(
            {
                "connection_verified": True,
                "verified_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "verification": dialog.verification_detail,
            }
        )
        if saved["username"]:
            self.secrets.set("smtp_password", dialog.resolved_password)
        else:
            self.secrets.delete("smtp_password")
        self.database.set_setting("smtp", saved)
        self.database.set_setting("email", {})
        self.secrets.delete("resend_api_key")
        self._refresh_smtp_config()

    def _remove_smtp_config(self) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Remove SMTP configuration?")
        dialog.setText("EyeNine will remove the saved SMTP settings and password.")
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Cancel)
        dialog.button(QMessageBox.Yes).setText("Remove configuration")
        dialog.button(QMessageBox.Yes).setProperty("danger", True)
        if dialog.exec() != QMessageBox.Yes:
            return
        self.secrets.delete("smtp_password")
        self.database.set_setting("smtp", {})
        self._refresh_smtp_config()

    def _refresh_smtp_config(self) -> None:
        config = self.database.get_setting("smtp", {})
        if self._smtp_connected(config):
            verification = config.get("verification", "Connection verified")
            username = config.get("username") or "No authentication"
            self.account_summary.setText(
                f"{verification}\n"
                f"Server: {config['host']}:{config['port']} · "
                f"{self._security_text(config.get('security', 'starttls'))}\n"
                f"Username: {username}\nFrom: {config['from']}\nRecipients: {config['to']}"
            )
            self.account_action.setText("Edit configuration")
            self.remove_account.show()
        else:
            self.account_summary.setText("No SMTP configuration saved.")
            self.account_action.setText("Add SMTP configuration")
            self.remove_account.hide()
        self.account_action.style().unpolish(self.account_action)
        self.account_action.style().polish(self.account_action)

    def _smtp_connected(self, config: dict | None = None) -> bool:
        config = config if config is not None else self.database.get_setting("smtp", {})
        return bool(
            config.get("connection_verified")
            and config.get("host")
            and config.get("port")
            and config.get("from")
            and config.get("to")
            and (not config.get("username") or self.secrets.get("smtp_password"))
        )

    @staticmethod
    def _security_text(value: str) -> str:
        return {"starttls": "STARTTLS", "ssl": "SSL/TLS", "none": "No encryption"}.get(
            value, value
        )

    def _cleanup(self) -> None:
        retention_days = self._retention_days()
        if retention_days is None:
            QMessageBox.information(self, "Forever retention", "Choose a retention period before cleaning up history.")
            return
        removed = self.database.cleanup_history(retention_days)
        QMessageBox.information(self, "Cleanup complete", f"Removed {removed:,} old checks.")

    def _sync_cleanup_controls(self) -> None:
        forever = self._retention_days() is None
        if forever:
            self.cleanup_enabled.setChecked(False)
        self.cleanup_enabled.setEnabled(not forever)
        self.cleanup_now.setEnabled(not forever)
        self.cleanup_now.setToolTip("Choose a retention period to clean up history." if forever else "")

    def _retention_days(self) -> int | None:
        value = self.retention.currentData()
        return None if value == "unlimited" else int(value)

    def _set_retention_days(self, days: int | None) -> None:
        value = "unlimited" if days is None else days
        index = self.retention.findData(value)
        if index < 0 and days is not None:
            self.retention.insertItem(0, f"{days:,} days", days)
            index = 0
        self.retention.setCurrentIndex(max(0, index))

    def _export(self, extension: str) -> None:
        selected_range = request_export_range(self)
        if selected_range is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export all history",
            export_default_path("all", extension, *selected_range),
            "CSV files (*.csv)" if extension == "csv" else "JSON files (*.json)",
        )
        if filename:
            since, until = selected_range
            count = export_history(self.database, filename, since=since, until=until)
            QMessageBox.information(self, "Export complete", f"Exported {count:,} checks.")


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", True)
    label.setWordWrap(True)
    return label


def _strategy_description(kind: str, settings: dict) -> str:
    if kind == "http":
        ranges = settings.get("expected_codes", [[200, 399]])
        codes = ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in ranges)
        return f"{settings.get('method', 'GET')} · accepts {codes}"
    if kind == "tcp":
        return f"Port {settings.get('port', 443)}"
    if kind == "dns":
        expected = settings.get("expected_address")
        return f"Must include {expected}" if expected else "Any resolved address"
    return "One echo request"
