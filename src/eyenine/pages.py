from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDateTime, QStandardPaths, Qt, Signal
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
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .alerts import SecretStore
from .database import Database
from .exporter import export_history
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

    def __init__(self, database: Database, parent=None):
        super().__init__(parent)
        self.database = database
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll, _, self.content_layout = page_shell()
        root.addWidget(scroll)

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
        self.search.textChanged.connect(self.refresh)
        tools.addWidget(section)
        tools.addStretch()
        tools.addWidget(self.search)
        self.content_layout.addLayout(tools)

        self.cards_widget = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_widget)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(12)
        self.content_layout.addWidget(self.cards_widget)
        self.content_layout.addStretch()

    def refresh(self) -> None:
        clear_layout(self.cards_layout)
        endpoints = self.database.list_endpoints()
        latest = self.database.latest_statuses()
        search = self.search.text().strip().casefold()
        visible = [item for item in endpoints if not search or search in item.name.casefold() or search in item.target.casefold()]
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
            self.cards_layout.addWidget(empty)
            return
        for endpoint in visible:
            self.cards_layout.addWidget(self._endpoint_card(endpoint, latest.get(endpoint.id)))

    def refresh_endpoint(self, endpoint_id: str) -> None:
        """Refresh one live card so a completed check does not rebuild the page."""
        endpoint = self.database.get_endpoint(endpoint_id)
        if not endpoint:
            return
        endpoints = self.database.list_endpoints()
        latest = self.database.latest_statuses()
        self._update_summary(endpoints, latest)
        for index in range(self.cards_layout.count()):
            old_card = self.cards_layout.itemAt(index).widget()
            if old_card and old_card.property("endpointId") == endpoint_id:
                new_card = self._endpoint_card(endpoint, latest.get(endpoint_id))
                self.cards_layout.replaceWidget(old_card, new_card)
                old_card.deleteLater()
                return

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
        if latest:
            latency = QLabel(f"{latest.response_ms:.0f} ms")
            latency.setProperty("muted", True)
            latency.setProperty("technical", True)
            top.addWidget(latency)
        top.addWidget(badge)
        layout.addLayout(top)
        history = self.database.history(endpoint.id, limit=44)
        layout.addWidget(StatusBars(history))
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
        card.clicked.connect(lambda endpoint_id=endpoint.id: self.endpoint_selected.emit(endpoint_id))
        return card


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
        edit = QPushButton("Edit")
        edit.clicked.connect(lambda: self.edit_requested.emit(endpoint.id))
        duplicate = QPushButton("Duplicate")
        duplicate.clicked.connect(lambda: self.duplicate_requested.emit(endpoint.id))
        check = QPushButton("↻  Check now")
        check.setProperty("primary", True)
        check.clicked.connect(lambda: self.check_requested.emit(endpoint.id))
        top.addWidget(edit)
        top.addWidget(duplicate)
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
        heading_row.addWidget(StatusBadge(latest.status if latest else Status.UNKNOWN))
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
        self.layout.addLayout(stats)

        health = QFrame()
        health.setProperty("card", True)
        health_layout = QVBoxLayout(health)
        health_layout.setContentsMargins(18, 16, 18, 16)
        health_title = QLabel("Recent health")
        health_title.setProperty("subheading", True)
        health_layout.addWidget(health_title)
        health_layout.addWidget(StatusBars(records[:80]))
        self.layout.addWidget(health)

        trend = QFrame()
        trend.setProperty("card", True)
        trend_layout = QVBoxLayout(trend)
        trend_layout.setContentsMargins(18, 16, 18, 16)
        trend_title = QLabel("Response time trend")
        trend_title.setProperty("subheading", True)
        trend_layout.addWidget(trend_title)
        trend_layout.addWidget(LatencyChart(records[:120]))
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
        for row, record in enumerate(records[:100]):
            table.setItem(row, 0, QTableWidgetItem(format_time(record.checked_at)))
            status_item = QTableWidgetItem(record.status.value.upper())
            status_item.setForeground(QColor(colors(self).get(record.status.value, colors(self)["unknown"])))
            table.setItem(row, 1, status_item)
            table.setItem(row, 2, QTableWidgetItem(f"{record.response_ms:.1f} ms"))
            table.setItem(row, 3, QTableWidgetItem(record.message))
        table.setMinimumHeight(min(460, 80 + max(1, min(10, len(records))) * 34))
        history_layout.addWidget(table)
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


class SettingsPage(QWidget):
    theme_changed = Signal(str)

    def __init__(self, database: Database, secrets: SecretStore, parent=None):
        super().__init__(parent)
        self.database = database
        self.secrets = secrets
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
        self.retention.addItem("Unlimited", "unlimited")
        self.retention.setCurrentIndex(self.retention.findData(90))
        self.retention.setMaximumWidth(260)
        self.cleanup_now = QPushButton("Clean up now")
        self.cleanup_now.setMaximumWidth(180)
        self.cleanup_now.clicked.connect(self._cleanup)
        storage_form.addRow(self.cleanup_enabled)
        storage_form.addRow("Keep history for", self.retention)
        storage_form.addRow("", self.cleanup_now)
        layout.addWidget(storage)

        email = QGroupBox("Email alerts · Resend")
        email_form = QFormLayout(email)
        self.email_from = QLineEdit()
        self.email_from.setMaximumWidth(520)
        self.email_from.setPlaceholderText("EyeNine <alerts@yourdomain.com>")
        self.email_to = QLineEdit()
        self.email_to.setMaximumWidth(520)
        self.email_to.setPlaceholderText("you@example.com, oncall@example.com")
        self.api_key = QLineEdit()
        self.api_key.setMaximumWidth(520)
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("Leave blank to keep the current key")
        email_note = QLabel("Resend requires a verified sender. The API key is stored in your OS credential vault when available.")
        email_note.setWordWrap(True)
        email_note.setProperty("muted", True)
        resend_link = QLabel('Resend is a hosted email delivery service. <a href="https://resend.com">Learn about Resend</a>.')
        resend_link.setOpenExternalLinks(True)
        resend_link.setWordWrap(True)
        resend_link.setProperty("muted", True)
        email_form.addRow("From", self.email_from)
        email_form.addRow("Recipients", self.email_to)
        email_form.addRow("API key", self.api_key)
        email_form.addRow(email_note)
        email_form.addRow(resend_link)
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

        footer = QHBoxLayout()
        footer.addStretch()
        save = QPushButton("Save settings")
        save.setProperty("primary", True)
        save.clicked.connect(self.save)
        footer.addWidget(save)
        layout.addLayout(footer)
        layout.addStretch()
        self.load()
        self.theme.currentIndexChanged.connect(self._theme_selection_changed)
        self.retention.currentIndexChanged.connect(self._sync_cleanup_controls)
        self._sync_cleanup_controls()

    def _theme_selection_changed(self) -> None:
        preference = self.theme.currentData()
        if preference not in ("system", "light", "dark"):
            return
        self.database.set_setting("theme", preference)
        self.theme_changed.emit(preference)

    def load(self) -> None:
        preference = self.database.get_setting("theme", "system")
        self.theme.setCurrentIndex(max(0, self.theme.findData(preference)))
        cleanup = self.database.get_setting("cleanup", {"enabled": True, "days": 90})
        self.cleanup_enabled.setChecked(bool(cleanup.get("enabled", True)))
        days = cleanup.get("days", 90)
        self._set_retention_days(int(days) if days else None)
        email = self.database.get_setting("email", {})
        self.email_from.setText(email.get("from", ""))
        self.email_to.setText(email.get("to", ""))

    def save(self) -> None:
        preference = self.theme.currentData()
        retention_days = self._retention_days()
        self.database.set_setting("theme", preference)
        self.database.set_setting(
            "cleanup", {"enabled": self.cleanup_enabled.isChecked(), "days": retention_days}
        )
        self.database.set_setting("email", {"from": self.email_from.text().strip(), "to": self.email_to.text().strip()})
        if self.api_key.text():
            self.secrets.set("resend_api_key", self.api_key.text())
            self.api_key.clear()
        self.theme_changed.emit(preference)
        QMessageBox.information(self, "Settings saved", "Your EyeNine settings have been updated.")

    def _cleanup(self) -> None:
        retention_days = self._retention_days()
        if retention_days is None:
            QMessageBox.information(self, "Unlimited retention", "Choose a retention period before cleaning up history.")
            return
        removed = self.database.cleanup_history(retention_days)
        QMessageBox.information(self, "Cleanup complete", f"Removed {removed:,} old checks.")

    def _sync_cleanup_controls(self) -> None:
        unlimited = self._retention_days() is None
        if unlimited:
            self.cleanup_enabled.setChecked(False)
        self.cleanup_enabled.setEnabled(not unlimited)
        self.cleanup_now.setEnabled(not unlimited)
        self.cleanup_now.setToolTip("Choose a retention period to clean up history." if unlimited else "")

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
