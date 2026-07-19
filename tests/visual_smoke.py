"""Render EyeNine's major screens for visual QA.

Run headlessly with:
    QT_QPA_PLATFORM=offscreen PYTHONPATH=src python tests/visual_smoke.py
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QPoint,
    QPointF,
    QStandardPaths,
    Qt,
    QTimer,
)
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QWizard,
    QWidget,
)

from eyenine.alerts import SecretStore
from eyenine.app import install_interactive_cursors
from eyenine.brand import load_brand_fonts
from eyenine.database import Database
from eyenine.main_window import MainWindow
from eyenine.models import CheckResult, Endpoint, EndpointType, Status, StrategyConfig, StrategyKind
from eyenine.pages import ExportRangeDialog, SMTPConfigDialog, export_default_path
from eyenine.styles import _cosmic_system_dark, apply_theme, capture_system_theme
from eyenine.widgets import ElidedLabel
from eyenine.wizard import EndpointWizard


OUTPUT = Path(os.environ.get("EYENINE_VISUAL_OUTPUT", Path(__file__).resolve().parent.parent / "visual-qa"))


def seed(database: Database) -> list[Endpoint]:
    endpoints = [
        Endpoint(
            "Production customer-facing API with a deliberately long endpoint name",
            EndpointType.URL,
            "https://api.production.example.com/v2/health/readiness?include=database,cache,queue",
            [
                StrategyConfig(StrategyKind.HTTP, settings={"expected_codes": [[200, 299]], "expected_text": "healthy"}),
                StrategyConfig(StrategyKind.DNS),
                StrategyConfig(StrategyKind.TCP, settings={"port": 443}),
            ],
            enabled=False,
            interval_seconds=60,
            success_policy="all",
            latency_warning_ms=900,
        ),
        Endpoint(
            "Living room media server",
            EndpointType.HOST,
            "192.168.100.248",
            [StrategyConfig(StrategyKind.ICMP), StrategyConfig(StrategyKind.TCP, settings={"port": 32400})],
            enabled=False,
            interval_seconds=30,
            success_policy="any",
        ),
        Endpoint(
            "Backup NAS",
            EndpointType.HOST,
            "nas-backup.internal.example.net",
            [StrategyConfig(StrategyKind.DNS), StrategyConfig(StrategyKind.ICMP)],
            enabled=False,
            interval_seconds=300,
        ),
        Endpoint(
            "Public website",
            EndpointType.URL,
            "https://www.example.com/",
            [StrategyConfig(StrategyKind.HTTP)],
            enabled=False,
            interval_seconds=120,
        ),
        Endpoint(
            "Office router",
            EndpointType.HOST,
            "10.50.0.1",
            [StrategyConfig(StrategyKind.ICMP)],
            enabled=False,
            interval_seconds=30,
        ),
    ]
    now = datetime.now(UTC)
    patterns = [Status.UP, Status.UP, Status.UP, Status.DEGRADED, Status.UP, Status.DOWN, Status.UP]
    for endpoint_index, endpoint in enumerate(endpoints):
        database.save_endpoint(endpoint)
        for index in range(60):
            checked = (now - timedelta(minutes=(59 - index) * 5)).isoformat(timespec="milliseconds")
            status = patterns[(index + endpoint_index) % len(patterns)]
            response = 42 + endpoint_index * 31 + (index % 9) * 17
            message = (
                "2/3 checks passed; expected response content was not found in the first megabyte of the returned document"
                if status == Status.DOWN
                else "All configured strategies completed successfully"
            )
            database.add_result(CheckResult(endpoint.id, checked, status, response, message, []), checked)
    return endpoints


def capture(app: QApplication, widget: QWidget, name: str, size: tuple[int, int]) -> list[str]:
    widget.resize(*size)
    widget.show()
    for _ in range(4):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    pixmap = widget.grab()
    path = OUTPUT / f"{name}-{size[0]}x{size[1]}.png"
    pixmap.save(str(path))
    issues = find_clipped_text(widget)
    print(f"{path.name}: {pixmap.width()}x{pixmap.height()}, {len(issues)} possible clipping issue(s)")
    for issue in issues:
        print(f"  - {issue}")
    return issues


def find_clipped_text(root: QWidget) -> list[str]:
    issues: list[str] = []
    for widget in root.findChildren(QWidget):
        if not isinstance(widget, (QLabel, QPushButton)):
            continue
        if isinstance(widget, ElidedLabel):
            continue
        if not widget.isVisible() or widget.width() <= 0 or widget.height() <= 0:
            continue
        text = widget.text().replace("&", "").replace("\n", " ").strip()
        if not text or isinstance(widget, QLabel) and widget.wordWrap():
            continue
        available = widget.contentsRect().width()
        if isinstance(widget, QPushButton):
            available -= 22
        required = widget.fontMetrics().horizontalAdvance(text)
        if required > available + 2:
            issues.append(
                f"{widget.__class__.__name__} {text[:80]!r}: needs {required}px, has {available}px"
            )
    return issues


def capture_combo_popup(app: QApplication, combo: QComboBox, name: str) -> None:
    combo.showPopup()
    app.processEvents()
    popup = combo.view().window()
    pixmap = popup.grab()
    path = OUTPUT / f"{name}.png"
    pixmap.save(str(path))
    print(f"{path.name}: {pixmap.width()}x{pixmap.height()} dropdown popup")
    combo.hidePopup()
    app.processEvents()


def scroll_visible_page_to_bottom(app: QApplication, root: QWidget) -> None:
    for scroll in root.findChildren(QScrollArea):
        if scroll.isVisible():
            app.processEvents()
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            app.processEvents()


def scroll_visible_page_to_top(app: QApplication, root: QWidget) -> None:
    for scroll in root.findChildren(QScrollArea):
        if scroll.isVisible():
            app.processEvents()
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().minimum())
            app.processEvents()


def advance_events(milliseconds: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def assert_dashboard_results_visible(window: MainWindow) -> None:
    container = window.dashboard.results_container
    active = container.active_widget
    layout = active.layout() if active else None
    if not active or not layout or not layout.count():
        raise AssertionError("Dashboard navigation must retain populated results")
    layout.activate()
    required_height = max(1, layout.sizeHint().height())
    if container.height() < required_height or active.height() < required_height:
        raise AssertionError(
            "Dashboard navigation must restore the complete results geometry "
            f"({container.height()=}, {active.height()=}, {required_height=})"
        )


def capture_wizard(app: QApplication, dark: bool = False) -> list[str]:
    issues: list[str] = []
    wizard = EndpointWizard()
    wizard.basics.name.setText("Production customer-facing API with a deliberately long endpoint name")
    wizard.basics.target.setText("https://api.production.example.com/v2/health/readiness")
    wizard.resize(720, 600)
    wizard.show()
    for page_index, page_name in enumerate(("basics", "strategies", "schedule", "alerts", "review")):
        while wizard.currentId() < page_index:
            wizard.next()
            app.processEvents()
        issues.extend(capture(app, wizard, f"wizard-{page_name}{'-dark' if dark else ''}", (720, 600)))
    wizard.close()
    return issues


def capture_edit_wizard(app: QApplication, endpoint: Endpoint, dark: bool = False) -> list[str]:
    wizard = EndpointWizard(endpoint)
    wizard.resize(720, 600)
    wizard.show()
    app.processEvents()
    if not wizard.button(QWizard.NextButton).isEnabled():
        raise AssertionError("A populated endpoint must be immediately editable")
    issues = capture(app, wizard, f"wizard-edit-basics{'-dark' if dark else ''}", (720, 600))
    wizard.close()
    return issues


def main() -> int:
    OUTPUT.mkdir(exist_ok=True)
    app = QApplication([])
    app.setApplicationName("EyeNine Visual QA")
    capture_system_theme(app)
    load_brand_fonts(app)
    install_interactive_cursors(app)
    all_issues: list[str] = []
    with TemporaryDirectory() as directory:
        database = Database(Path(directory) / "visual.sqlite3")
        endpoints = seed(database)
        colors = apply_theme(app, "light")
        app.setProperty("eyenineColors", colors)
        window = MainWindow(database, SecretStore(Path(directory) / "secrets.json"))
        window.setProperty("eyenineColors", colors)
        if window.dashboard.add_button.cursor().shape() != Qt.PointingHandCursor:
            raise AssertionError("Push buttons must use the pointing-hand cursor")
        if not QSystemTrayIcon.isSystemTrayAvailable() and window.tray.isVisible():
            raise AssertionError("EyeNine must not register a tray icon without a tray host")

        window.show_dashboard()
        all_issues.extend(capture(app, window, "dashboard-light", (980, 700)))
        all_issues.extend(capture(app, window, "dashboard-light", (1180, 820)))

        window.dashboard.search.setText("url")
        transition_samples: list[tuple[int, int, int, float]] = []
        transition_sampler = QTimer()
        transition_sampler.setInterval(8)

        def sample_transition() -> None:
            container = window.dashboard.results_container
            outgoing = container.active_widget
            incoming = container.incoming_widget
            transition_samples.append(
                (
                    outgoing.layout().count() if outgoing and outgoing.layout() else 0,
                    incoming.layout().count() if incoming and incoming.layout() else 0,
                    window.dashboard.scroll.verticalScrollBar().value(),
                    window.dashboard.view_switcher.get_indicator_position(),
                )
            )

        window.dashboard.view_switcher.matrix_button.click()
        transition_sampler.timeout.connect(sample_transition)
        transition_sampler.start()
        container = window.dashboard.results_container
        scroll_bar = window.dashboard.scroll.verticalScrollBar()
        locked_scroll = scroll_bar.value()
        if not container.is_animating:
            raise AssertionError("Switching views must start the slide transition")
        if scroll_bar.isEnabled():
            raise AssertionError("Dashboard scrolling must lock during a view transition")
        if database.get_setting("dashboard_view") != "matrix":
            raise AssertionError("The selected dashboard view must persist")
        if database.get_setting("dashboard_search") != "url" or window.dashboard.search.text() != "url":
            raise AssertionError("Switching views must preserve and persist the search query")
        wheel = QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        )
        if not QApplication.sendEvent(window.dashboard.scroll.viewport(), wheel):
            raise AssertionError("The locked dashboard must consume wheel events")
        if scroll_bar.value() != locked_scroll:
            raise AssertionError("Wheel input must not move the dashboard during a transition")
        advance_events(110)
        filtered_matrix_rows = list(window.dashboard._incoming_matrix_rows.values())
        if len(filtered_matrix_rows) != 2:
            raise AssertionError("Matrix search must include the endpoint type")
        incoming = container.incoming_widget
        outgoing = container.active_widget
        if not incoming or not outgoing or not 0 < incoming.x() < container.width():
            raise AssertionError("Both complete views must remain visible during the slide")
        slide_progress = 1.0 - incoming.x() / container.width()
        selector_progress = window.dashboard.view_switcher.get_indicator_position()
        if abs(slide_progress - selector_progress) > 0.08:
            raise AssertionError("The view selector must slide in sync with the content")
        if abs(outgoing.x() + round(slide_progress * container.width())) > 2:
            raise AssertionError(
                "Incoming and outgoing views must share one slide offset "
                f"({outgoing.x()=}, {incoming.x()=}, {container.width()=})"
            )
        all_issues.extend(
            capture(app, window, "matrix-transition-midpoint-light", (1180, 820))
        )
        advance_events(160)
        transition_sampler.stop()
        if (
            any(outgoing_count == incoming_count == 0 for outgoing_count, incoming_count, _, _ in transition_samples)
            or window.dashboard._pending_view_mode is not None
            or container.is_animating
        ):
            raise AssertionError("View transitions must retain content and finish without flicker")
        if not scroll_bar.isEnabled() or scroll_bar.value() != locked_scroll:
            raise AssertionError("The transition must restore scrolling at its original position")
        if window.dashboard.view_switcher.get_indicator_position() != 1.0:
            raise AssertionError("The selector must finish directly over the matrix icon")
        if window.dashboard.view_switcher.standard_button.text() or window.dashboard.view_switcher.matrix_button.text():
            raise AssertionError("View switching must use the custom list and matrix icons")
        window.dashboard.search.clear()
        app.processEvents()
        matrix_rows = list(window.dashboard._matrix_rows.values())
        if len(matrix_rows) != len(endpoints):
            raise AssertionError("Matrix view must display one aligned row per endpoint")
        grid = window.dashboard.cards_layout.itemAt(0).widget()
        if not grid.property("card") or not grid.property("matrixGrid"):
            raise AssertionError("Matrix rows must be contained by a standard card")
        first_matrix_row = next(
            row for row in matrix_rows if row.property("endpointId") == endpoints[0].id
        )
        latest_record = database.history(endpoints[0].id, limit=1)[0]
        if first_matrix_row.status_bars.records[-1].id != latest_record.id:
            raise AssertionError("The newest matrix check must appear at the right edge")
        if (
            first_matrix_row.height() - first_matrix_row.status_bars.BLOCK_HEIGHT
            != first_matrix_row.status_bars.BLOCK_GAP
        ):
            raise AssertionError("Matrix block spacing must be equal vertically and horizontally")
        labels = [label.text() for label in grid.findChildren(QLabel)]
        if any(
            text in labels
            for text in ("ENDPOINT", "RECENT CHECKS", endpoints[0].target, "Paused")
        ):
            raise AssertionError("Matrix rows must omit headers, URLs, icons, and status text")
        if not first_matrix_row.accessibleName():
            raise AssertionError("Each complete matrix row needs an accessible name")
        first_matrix_row.setFocus()
        app.processEvents()
        if endpoints[0].target not in first_matrix_row.accessibleDescription():
            raise AssertionError("Keyboard focus must expose the full endpoint details")
        down_row = next(
            row
            for row in matrix_rows
            if row.records and row.records[0].status == Status.DOWN
        )
        if "expected response" not in down_row.accessibleDescription():
            raise AssertionError("Row details must expose the latest failure reason")
        first_matrix_row.clearFocus()
        app.processEvents()
        all_issues.extend(capture(app, window, "matrix-light", (980, 700)))
        all_issues.extend(capture(app, window, "matrix-light", (1180, 820)))

        matrix_before = {row.property("endpointId"): row for row in matrix_rows}
        matrix_checked = (datetime.now(UTC) + timedelta(seconds=1)).isoformat(timespec="milliseconds")
        database.add_result(
            CheckResult(endpoints[0].id, matrix_checked, Status.DOWN, 88, "HTTP: connection refused", []),
            matrix_checked,
        )
        window.dashboard.refresh_endpoint(endpoints[0].id)
        matrix_after = window.dashboard._matrix_rows
        if matrix_before[endpoints[0].id] is not matrix_after[endpoints[0].id]:
            raise AssertionError("A live check must update its matrix row in place")
        if matrix_before[endpoints[1].id] is not matrix_after[endpoints[1].id]:
            raise AssertionError("A live check must not rebuild unrelated matrix rows")
        if matrix_after[endpoints[0].id].status_bars.records[-1].status != Status.DOWN:
            raise AssertionError("A live matrix update must append the newest result")
        window.dashboard.view_switcher.standard_button.click()
        advance_events(300)

        window.show_endpoint(endpoints[0].id)
        visible_buttons = {
            button.text(): button for button in window.detail.findChildren(QPushButton)
            if button.isVisible()
        }
        if visible_buttons["Copy"].x() >= visible_buttons["Edit"].x():
            raise AssertionError("Copy must be positioned on the other side of Edit")
        all_issues.extend(capture(app, window, "endpoint-light", (980, 700)))
        all_issues.extend(capture(app, window, "endpoint-light", (1180, 820)))
        scroll_visible_page_to_bottom(app, window)
        all_issues.extend(capture(app, window, "endpoint-light-bottom", (980, 700)))

        window.show_settings()
        if window.settings.theme.maximumWidth() > 520:
            raise AssertionError("Settings form controls must retain their maximum width")
        if any(button.text() == "Save settings" for button in window.settings.findChildren(QPushButton)):
            raise AssertionError("Settings must autosave without a main Save settings button")
        if window.settings.account_action.text() != "Add SMTP configuration":
            raise AssertionError("Unconfigured email must offer SMTP configuration")
        if (
            window.settings.theme.focusPolicy() != Qt.StrongFocus
            or window.settings.retention.focusPolicy() != Qt.StrongFocus
        ):
            raise AssertionError("Scrollable settings controls must not accept wheel focus")
        original_theme = window.settings.theme.currentIndex()
        original_retention = window.settings.retention.currentIndex()
        window.settings.theme.clearFocus()
        window.settings.retention.clearFocus()
        wheel = QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        )
        QApplication.sendEvent(window.settings.theme, wheel)
        QApplication.sendEvent(window.settings.retention, wheel)
        if (
            window.settings.theme.currentIndex() != original_theme
            or window.settings.retention.currentIndex() != original_retention
            or window.settings.theme.hasFocus()
            or window.settings.retention.hasFocus()
        ):
            raise AssertionError("Settings controls must not consume page-scrolling wheel events")
        all_issues.extend(capture(app, window, "settings-light", (980, 700)))
        forever_index = window.settings.retention.findData("unlimited")
        if forever_index < 0:
            raise AssertionError("Forever retention must be a discoverable dropdown option")
        capture_combo_popup(app, window.settings.retention, "settings-retention-options-light")
        window.settings.retention.setCurrentIndex(forever_index)
        if (
            window.settings.retention.currentText() != "Forever"
            or window.settings.cleanup_now.isEnabled()
            or window.settings.cleanup_enabled.isChecked()
        ):
            raise AssertionError("Forever retention must be selectable and disable manual cleanup")
        cleanup = database.get_setting("cleanup")
        if cleanup != {"enabled": False, "days": None}:
            raise AssertionError("Retention updates must save automatically")
        all_issues.extend(capture(app, window, "settings-forever-light", (980, 700)))
        window.settings.retention.setCurrentIndex(window.settings.retention.findData(90))
        window.settings.cleanup_enabled.setChecked(True)
        if database.get_setting("cleanup") != {"enabled": True, "days": 90}:
            raise AssertionError("Cleanup enablement must save automatically")

        def accept_smtp(dialog):
            dialog.host.setText("smtp.example.com")
            dialog.port.setValue(587)
            dialog.security.setCurrentIndex(dialog.security.findData("starttls"))
            dialog.username.setText("alerts@example.com")
            dialog.password.setText("visual-secret")
            dialog.email_from.setText("EyeNine <alerts@example.com>")
            dialog.email_to.setText("oncall@example.com")
            dialog.test_succeeded = True
            dialog.resolved_password = "visual-secret"
            dialog.verification_detail = "Authenticated · STARTTLS"
            return QDialog.Accepted

        with patch.object(SMTPConfigDialog, "exec", return_value=QDialog.Accepted):
            window.settings.account_action.click()
        if database.get_setting("smtp", {}).get("connection_verified"):
            raise AssertionError("SMTP settings must not save before the connection test succeeds")
        with patch.object(SMTPConfigDialog, "exec", new=accept_smtp):
            window.settings.account_action.click()
        saved_smtp = database.get_setting("smtp")
        if (
            not saved_smtp.get("connection_verified")
            or window.settings.account_action.text() != "Edit configuration"
            or not window.settings.remove_account.isVisible()
        ):
            raise AssertionError("Tested SMTP settings must be saved with edit and remove actions")
        if "smtp.example.com:587" not in window.settings.account_summary.text():
            raise AssertionError("Configured SMTP details must be visible")

        def edit_smtp(dialog):
            if dialog.host.text() != "smtp.example.com" or dialog.email_to.text() != "oncall@example.com":
                raise AssertionError("Editing SMTP must prefill the configured values")
            if dialog.password.text() or dialog._saved_password != "visual-secret":
                raise AssertionError("Editing SMTP must retain the saved password without revealing it")
            dialog.host.setText("smtp-edited.example.com")
            dialog.test_succeeded = True
            dialog.resolved_password = dialog._saved_password
            dialog.verification_detail = "Authenticated · STARTTLS"
            return QDialog.Accepted

        with patch.object(SMTPConfigDialog, "exec", new=edit_smtp):
            window.settings.account_action.click()
        if database.get_setting("smtp")["host"] != "smtp-edited.example.com":
            raise AssertionError("Edited SMTP values must replace the saved configuration")
        smtp_dialog = SMTPConfigDialog(
            database.get_setting("smtp"), window.secrets.get("smtp_password"), window
        )
        all_issues.extend(capture(app, smtp_dialog, "smtp-config-light", (620, 560)))
        smtp_dialog.close()
        scroll_visible_page_to_bottom(app, window)
        all_issues.extend(capture(app, window, "settings-light-bottom", (980, 700)))

        export_range = ExportRangeDialog(window)
        if not export_range.start.isEnabled() or not export_range.end.isEnabled():
            raise AssertionError("Export date fields must remain editable for preset ranges")
        export_range.start.setDateTime(export_range.start.dateTime().addDays(1))
        if export_range.preset.currentData() != "custom":
            raise AssertionError("Editing a preset date must switch the range to Custom")
        documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        default_export = Path(export_default_path(
            endpoints[0].name, "csv", *export_range.selected_range()
        ))
        if documents and default_export.parent != Path(documents):
            raise AssertionError("Exports must default to the user's Documents folder")
        if "production-customer-facing-api" not in default_export.name or "-to-" not in default_export.name:
            raise AssertionError("Export filenames must include the endpoint and date range")
        all_issues.extend(capture(app, export_range, "export-range-light", (520, 300)))
        export_range.close()

        before_ids = {item.id for item in database.list_endpoints()}

        def accept_copy(wizard):
            if wizard.basics.name.text() != f"{endpoints[0].name} copy":
                raise AssertionError("Copy wizard must append the copy suffix")
            if wizard.basics.target.text() != endpoints[0].target:
                raise AssertionError("Copy wizard must prefill the endpoint settings")
            wizard.result_endpoint = wizard.build_endpoint()
            return QDialog.Accepted

        with (
            patch.object(EndpointWizard, "exec", new=accept_copy),
            patch.object(window, "check_now"),
        ):
            window.duplicate_endpoint(endpoints[0].id)
        created = [item for item in database.list_endpoints() if item.id not in before_ids]
        if len(created) != 1 or created[0].name != f"{endpoints[0].name} copy":
            raise AssertionError("Copy must create one independent endpoint")

        email_wizard = EndpointWizard(email_configured=False)
        with patch.object(QMessageBox, "warning") as warning:
            email_wizard.alerts.email.setChecked(True)
            if warning.call_count != 1:
                raise AssertionError("Enabling email without an account must display a warning")
        if email_wizard.alerts.email.text() != "Send email":
            raise AssertionError("The wizard email option must use the concise label")
        email_wizard.close()

        window.show_dashboard()
        app.processEvents()
        assert_dashboard_results_visible(window)
        cards_before = {
            window.dashboard.cards_layout.itemAt(index).widget().property("endpointId"):
            window.dashboard.cards_layout.itemAt(index).widget()
            for index in range(window.dashboard.cards_layout.count())
        }
        window.dashboard.refresh_endpoint(endpoints[0].id)
        cards_after = {
            window.dashboard.cards_layout.itemAt(index).widget().property("endpointId"):
            window.dashboard.cards_layout.itemAt(index).widget()
            for index in range(window.dashboard.cards_layout.count())
        }
        if cards_before[endpoints[1].id] is not cards_after[endpoints[1].id]:
            raise AssertionError("A check update must not rebuild unrelated dashboard cards")
        if cards_before[endpoints[0].id] is not cards_after[endpoints[0].id]:
            raise AssertionError("A check update must update its dashboard card in place")

        original_header = window.global_status.text()
        first_result = CheckResult(
            endpoints[0].id, datetime.now(UTC).isoformat(), Status.UP, 50, "first", []
        )
        final_result = CheckResult(
            endpoints[1].id, datetime.now(UTC).isoformat(), Status.DOWN, 50, "final", []
        )
        with (
            patch.object(window.scheduler, "persist_result"),
            patch.object(window.alerts, "handle"),
            patch.object(window.dashboard, "refresh_endpoint"),
        ):
            window._check_completed(first_result)
            window._check_completed(final_result)
        if window.global_status.text() != original_header:
            raise AssertionError("Rapid last-check updates must be debounced")
        fade_loop = QEventLoop()
        if window.global_status._fade_out.duration() != 400:
            raise AssertionError("The last-check fade must use the longer duration")
        QTimer.singleShot(1200, fade_loop.quit)
        fade_loop.exec()
        if endpoints[1].name not in window.global_status.text():
            raise AssertionError("The debounced header must fade to the latest check")

        new_checked = (datetime.now(UTC) + timedelta(seconds=1)).isoformat(timespec="milliseconds")
        database.add_result(
            CheckResult(endpoints[0].id, new_checked, Status.UP, 73, "HTTP 200", []),
            new_checked,
        )
        window.dashboard.refresh_endpoint(endpoints[0].id)
        if cards_after[endpoints[0].id].status_bars.transition >= 1:
            raise AssertionError("New health blocks must start a slide transition")

        window.show_endpoint(endpoints[0].id)
        later_checked = (datetime.now(UTC) + timedelta(seconds=2)).isoformat(timespec="milliseconds")
        database.add_result(
            CheckResult(endpoints[0].id, later_checked, Status.UP, 91, "HTTP 200", []),
            later_checked,
        )
        window.detail.refresh_live()
        if window.detail.health_bars.transition >= 1 or window.detail.latency_chart.transition >= 1:
            raise AssertionError("Health blocks and latency trend must animate together")
        window.detail.health_bars._animation.stop()
        window.detail.latency_chart._animation.stop()
        window.detail.health_bars.set_transition(0.45)
        window.detail.latency_chart.set_transition(0.45)
        scroll_visible_page_to_top(app, window)
        all_issues.extend(capture(app, window, "endpoint-slide-midpoint-light", (1180, 820)))

        cosmic_config = Path(directory) / "cosmic" / "com.system76.CosmicTheme.Mode" / "v1"
        cosmic_config.mkdir(parents=True)
        (cosmic_config / "is_dark").write_text("true", encoding="utf-8")
        previous_desktop = os.environ.get("XDG_CURRENT_DESKTOP")
        previous_config = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CURRENT_DESKTOP"] = "COSMIC"
        os.environ["XDG_CONFIG_HOME"] = directory
        try:
            if _cosmic_system_dark() is not True:
                raise AssertionError("COSMIC's configured dark mode must be detected")
        finally:
            if previous_desktop is None:
                os.environ.pop("XDG_CURRENT_DESKTOP", None)
            else:
                os.environ["XDG_CURRENT_DESKTOP"] = previous_desktop
            if previous_config is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = previous_config

        all_issues.extend(capture_wizard(app))
        all_issues.extend(capture_edit_wizard(app, endpoints[0]))

        window.show_settings()
        window.settings.theme.setCurrentIndex(window.settings.theme.findData("dark"))
        app.processEvents()
        if not app.property("eyenineColors").get("is_dark"):
            raise AssertionError("Selecting Dark must apply the dark theme immediately")
        scroll_visible_page_to_top(app, window)
        all_issues.extend(capture(app, window, "settings-dark", (980, 700)))
        capture_combo_popup(app, window.settings.retention, "settings-retention-options-dark")
        scroll_visible_page_to_bottom(app, window)
        all_issues.extend(capture(app, window, "settings-dark-bottom", (980, 700)))
        smtp_dialog = SMTPConfigDialog(
            database.get_setting("smtp"), window.secrets.get("smtp_password"), window
        )
        all_issues.extend(capture(app, smtp_dialog, "smtp-config-dark", (620, 560)))
        smtp_dialog.close()
        export_range = ExportRangeDialog(window)
        all_issues.extend(capture(app, export_range, "export-range-dark", (520, 300)))
        export_range.close()
        window.show_dashboard()
        all_issues.extend(capture(app, window, "dashboard-dark", (1180, 820)))
        window.dashboard.view_switcher.matrix_button.click()
        advance_events(110)
        all_issues.extend(
            capture(app, window, "matrix-transition-midpoint-dark", (1180, 820))
        )
        advance_events(160)
        all_issues.extend(capture(app, window, "matrix-dark", (980, 700)))
        all_issues.extend(capture(app, window, "matrix-dark", (1180, 820)))
        window.show_settings()
        app.processEvents()
        window.show_dashboard()
        app.processEvents()
        assert_dashboard_results_visible(window)
        all_issues.extend(
            capture(app, window, "matrix-settings-return-dark", (1180, 820))
        )
        window.dashboard.view_switcher.standard_button.click()
        advance_events(300)
        window.show_endpoint(endpoints[0].id)
        all_issues.extend(capture(app, window, "endpoint-dark", (1180, 820)))
        scroll_visible_page_to_bottom(app, window)
        all_issues.extend(capture(app, window, "endpoint-dark-bottom", (1180, 820)))
        all_issues.extend(capture_wizard(app, dark=True))
        all_issues.extend(capture_edit_wizard(app, endpoints[0], dark=True))

        window.quit_application()
    print(f"TOTAL POSSIBLE CLIPPING ISSUES: {len(all_issues)}")
    return 1 if all_issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
