from __future__ import annotations

import os
import sys
from collections import deque
from datetime import UTC, datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .alerts import AlertCoordinator, ResendAlerter, SecretStore
from .brand import app_icon, logo_pixmap, tray_icon
from .database import Database
from .models import CheckResult, Endpoint, Status
from .monitor import Scheduler
from .pages import DashboardPage, EndpointDetailPage, SettingsPage
from .styles import apply_theme
from .wizard import EndpointWizard


class ResultBridge(QObject):
    result = Signal(object)


def _cosmic_desktop() -> bool:
    desktop = ":".join(
        value for value in (
            os.getenv("XDG_CURRENT_DESKTOP", ""),
            os.getenv("XDG_SESSION_DESKTOP", ""),
        ) if value
    )
    return "cosmic" in desktop.casefold()


def _dbus_call(
    service: str, path: str, interface: str, method: str, arguments: list | None = None,
    timeout_ms: int = 1000,
):
    try:
        from PySide6.QtDBus import QDBus, QDBusConnection, QDBusMessage

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return None
        message = QDBusMessage.createMethodCall(service, path, interface, method)
        if arguments:
            message.setArguments(arguments)
        reply = bus.call(message, QDBus.CallMode.Block, timeout_ms)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            return None
        return reply.arguments()
    except (ImportError, RuntimeError, TypeError):
        return None


def _dbus_name_has_owner(name: str) -> bool | None:
    result = _dbus_call(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        [name],
    )
    return bool(result[0]) if result else None


def _activate_cosmic_tray_watcher() -> None:
    # COSMIC's status-area watcher is intentionally D-Bus activated by clients.
    # Registering this connection both starts it and keeps it alive for EyeNine.
    _dbus_call(
        "com.system76.CosmicStatusNotifierWatcher",
        "/CosmicStatusNotifierWatcher",
        "com.system76.CosmicStatusNotifierWatcher",
        "RegisterApplet",
        timeout_ms=1500,
    )


def system_tray_available(*, activate_cosmic: bool = True) -> bool:
    if sys.platform == "linux" and _cosmic_desktop() and activate_cosmic:
        _activate_cosmic_tray_watcher()
    if sys.platform == "linux" and (os.getenv("WAYLAND_DISPLAY") or _cosmic_desktop()):
        watcher = _dbus_name_has_owner("org.kde.StatusNotifierWatcher")
        return bool(watcher)
    return QSystemTrayIcon.isSystemTrayAvailable()


class NativeNotifier(QObject):
    endpoint_clicked = Signal(str)

    def __init__(self, tray: QSystemTrayIcon, parent=None):
        super().__init__(parent)
        self.tray = tray
        self.queue: deque[tuple[str, str, str, bool]] = deque()
        self.current_endpoint: str | None = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._next)
        self.tray.messageClicked.connect(self._clicked)

    def notify(self, endpoint: Endpoint, result: CheckResult, recovered: bool) -> None:
        if recovered:
            title = f"{endpoint.name} recovered"
            body = f"Operational again · {result.response_ms:.0f} ms"
        else:
            title = f"{endpoint.name} is down"
            failed = next((item.message for item in result.strategies if not item.success), result.message)
            body = failed
        self.queue.append((endpoint.id, title, body, recovered))
        if self.current_endpoint is None:
            self._next()

    def _next(self) -> None:
        self.current_endpoint = None
        if not self.queue or not self.tray.isVisible():
            return
        endpoint_id, title, body, recovered = self.queue.popleft()
        self.current_endpoint = endpoint_id
        icon = QSystemTrayIcon.Information if recovered else QSystemTrayIcon.Critical
        self.tray.showMessage(title, body, icon, 10_000)
        self.timer.start(12_000)

    def _clicked(self) -> None:
        if self.current_endpoint:
            endpoint_id = self.current_endpoint
            self.timer.stop()
            self.current_endpoint = None
            self.endpoint_clicked.emit(endpoint_id)
            QTimer.singleShot(250, self._next)


class MainWindow(QMainWindow):
    def __init__(self, database: Database, secrets: SecretStore, parent=None):
        super().__init__(parent)
        self.database = database
        self.secrets = secrets
        self.setWindowTitle("EyeNine")
        self.setMinimumSize(980, 700)
        self.resize(1180, 820)
        self._quitting = False
        self._hidden_notice_shown = False

        self.icon = app_icon()
        self.setWindowIcon(self.icon)
        self._tray_available = system_tray_available()
        self.tray = self._create_tray()
        self.tray_retry_timer = QTimer(self)
        self.tray_retry_timer.timeout.connect(self._refresh_tray_availability)
        self.tray_retry_timer.start(5000)
        self.notifier = NativeNotifier(self.tray, self)
        self.notifier.endpoint_clicked.connect(self.show_endpoint)
        self.email_alerter = ResendAlerter(database, secrets)
        self.alerts = AlertCoordinator(database, self.notifier.notify, self.email_alerter)

        self.bridge = ResultBridge(self)
        self.scheduler = Scheduler(database, self.bridge.result.emit)
        self.bridge.result.connect(self._check_completed)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.scheduler.poll)
        self.poll_timer.start(1000)

        self._build_ui()
        self._apply_saved_theme()
        self._run_scheduled_cleanup()
        self.dashboard.refresh()
        QTimer.singleShot(500, self.scheduler.poll)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.setCentralWidget(root)

        header = QFrame()
        header.setObjectName("AppHeader")
        header.setFixedHeight(70)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 10, 24, 10)
        self.brand_logo = QLabel()
        self.brand_logo.setFixedSize(120, 38)
        self.brand_logo.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.dashboard_nav = QPushButton("Dashboard")
        self.dashboard_nav.setProperty("nav", True)
        self.dashboard_nav.setCheckable(True)
        self.dashboard_nav.setChecked(True)
        self.dashboard_nav.clicked.connect(self.show_dashboard)
        self.settings_nav = QPushButton("Settings")
        self.settings_nav.setProperty("nav", True)
        self.settings_nav.setCheckable(True)
        self.settings_nav.clicked.connect(self.show_settings)
        header_layout.addWidget(self.brand_logo)
        header_layout.addSpacing(16)
        header_layout.addWidget(self.dashboard_nav)
        header_layout.addWidget(self.settings_nav)
        header_layout.addStretch()
        self.global_status = QLabel("Monitoring active")
        self.global_status.setProperty("muted", True)
        header_layout.addWidget(self.global_status)
        root_layout.addWidget(header)

        self.stack = QStackedWidget()
        self.dashboard = DashboardPage(self.database)
        self.detail = EndpointDetailPage(self.database)
        self.settings = SettingsPage(self.database, self.secrets)
        self.stack.addWidget(self.dashboard)
        self.stack.addWidget(self.detail)
        self.stack.addWidget(self.settings)
        root_layout.addWidget(self.stack)

        self.dashboard.endpoint_selected.connect(self.show_endpoint)
        self.dashboard.add_requested.connect(self.add_endpoint)
        self.detail.back_requested.connect(self.show_dashboard)
        self.detail.check_requested.connect(self.check_now)
        self.detail.edit_requested.connect(self.edit_endpoint)
        self.detail.delete_requested.connect(self.delete_endpoint)
        self.settings.theme_changed.connect(self._set_theme)

    def _create_tray(self) -> QSystemTrayIcon:
        tray = QSystemTrayIcon(tray_icon(False), self)
        tray.setToolTip("EyeNine — Keep every endpoint in sight.")
        menu = QMenu(self)
        open_action = QAction("Open EyeNine", self)
        open_action.triggered.connect(self.open_window)
        check_action = QAction("Check all now", self)
        check_action.triggered.connect(self.scheduler_check_all_later)
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.quit_application)
        menu.addAction(open_action)
        menu.addAction(check_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        if self._tray_available:
            tray.show()
        return tray

    def _refresh_tray_availability(self) -> None:
        available = system_tray_available(activate_cosmic=False)
        if available == self._tray_available:
            return
        self._tray_available = available
        if available:
            self.tray.show()
        else:
            self.tray.hide()

    @Slot(object)
    def _check_completed(self, result: CheckResult) -> None:
        endpoint = self.database.get_endpoint(result.endpoint_id)
        if not endpoint:
            return
        self.scheduler.persist_result(result)
        self.alerts.handle(endpoint, result)
        self.global_status.setText(f"Last check · {endpoint.name} · {result.status.value}")
        if self.stack.currentWidget() is self.dashboard:
            self._refresh_without_flicker(
                self.dashboard, lambda: self.dashboard.refresh_endpoint(result.endpoint_id)
            )
        if self.detail.endpoint_id == result.endpoint_id and self.stack.currentWidget() is self.detail:
            self._refresh_without_flicker(self.detail, self.detail.refresh)

    @staticmethod
    def _refresh_without_flicker(widget: QWidget, refresh) -> None:
        widget.setUpdatesEnabled(False)
        try:
            refresh()
        finally:
            widget.setUpdatesEnabled(True)
            widget.update()

    def show_dashboard(self) -> None:
        self.stack.setCurrentWidget(self.dashboard)
        self.dashboard_nav.setChecked(True)
        self.settings_nav.setChecked(False)
        self.dashboard.refresh()

    def show_settings(self) -> None:
        self.settings.load()
        self.stack.setCurrentWidget(self.settings)
        self.dashboard_nav.setChecked(False)
        self.settings_nav.setChecked(True)

    def show_endpoint(self, endpoint_id: str) -> None:
        if not self.database.get_endpoint(endpoint_id):
            return
        self.detail.load(endpoint_id)
        self.stack.setCurrentWidget(self.detail)
        self.dashboard_nav.setChecked(True)
        self.settings_nav.setChecked(False)
        self.open_window()

    def add_endpoint(self) -> None:
        wizard = EndpointWizard(parent=self)
        if wizard.exec():
            endpoint = wizard.result_endpoint
            self.database.save_endpoint(endpoint)
            self.dashboard.refresh()
            self.show_endpoint(endpoint.id)
            self.check_now(endpoint.id)

    def edit_endpoint(self, endpoint_id: str) -> None:
        endpoint = self.database.get_endpoint(endpoint_id)
        if not endpoint:
            return
        wizard = EndpointWizard(endpoint, self)
        if wizard.exec():
            self.database.save_endpoint(wizard.result_endpoint)
            self.detail.refresh()
            self.dashboard.refresh()

    def delete_endpoint(self, endpoint_id: str) -> None:
        endpoint = self.database.get_endpoint(endpoint_id)
        if not endpoint:
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Delete endpoint?")
        dialog.setIcon(QMessageBox.Warning)
        dialog.setText(f"Delete “{endpoint.name}” and all of its historical data?")
        dialog.setInformativeText("This action cannot be undone.")
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Cancel)
        dialog.button(QMessageBox.Yes).setText("Delete endpoint")
        dialog.button(QMessageBox.Yes).setProperty("danger", True)
        if dialog.exec() == QMessageBox.Yes:
            self.database.delete_endpoint(endpoint_id)
            self.show_dashboard()

    def check_now(self, endpoint_id: str) -> None:
        endpoint = self.database.get_endpoint(endpoint_id)
        if not endpoint:
            return
        started = self.scheduler.check_now(endpoint)
        self.global_status.setText(f"Checking {endpoint.name}…" if started else f"{endpoint.name} is already being checked")

    def scheduler_check_all_later(self) -> None:
        QTimer.singleShot(0, self.scheduler.check_all)

    def _set_theme(self, preference: str) -> None:
        colors = apply_theme(QApplication.instance(), preference)
        QApplication.instance().setProperty("eyenineColors", colors)
        self.setProperty("eyenineColors", colors)
        self._update_brand_assets(bool(colors.get("is_dark")))
        self.dashboard.refresh()
        if self.stack.currentWidget() is self.detail:
            self.detail.refresh()

    def _apply_saved_theme(self) -> None:
        self._set_theme(self.database.get_setting("theme", "system"))
        try:
            QApplication.instance().styleHints().colorSchemeChanged.connect(self._system_color_scheme_changed)
        except Exception:
            pass

    def _system_color_scheme_changed(self, scheme) -> None:
        app = QApplication.instance()
        if scheme == Qt.ColorScheme.Dark:
            app.setProperty("eyenineSystemDark", True)
        elif scheme == Qt.ColorScheme.Light:
            app.setProperty("eyenineSystemDark", False)
        if self.database.get_setting("theme", "system") == "system":
            self._set_theme("system")

    def _update_brand_assets(self, dark: bool) -> None:
        pixmap = logo_pixmap(dark)
        self.brand_logo.setPixmap(pixmap.scaledToHeight(32, Qt.SmoothTransformation))
        self.tray.setIcon(tray_icon(dark))

    def _run_scheduled_cleanup(self) -> None:
        cleanup = self.database.get_setting("cleanup", {"enabled": True, "days": 90})
        days = cleanup.get("days", 90)
        if not cleanup.get("enabled", True) or not days:
            return
        last = self.database.get_setting("last_cleanup", "")
        today = datetime.now(UTC).date().isoformat()
        if last != today:
            self.database.cleanup_history(int(days))
            self.database.set_setting("last_cleanup", today)

    def open_window(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.open_window()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting and self._tray_available and self.tray.isVisible():
            event.ignore()
            self.hide()
            if not self._hidden_notice_shown:
                self._hidden_notice_shown = True
                self.tray.showMessage(
                    "EyeNine is still monitoring",
                    "Checks continue in the system tray. Choose Quit from the tray menu to stop.",
                    QSystemTrayIcon.Information,
                    5000,
                )
            return
        if not self._quitting:
            self.quit_application()
            event.accept()
            return
        event.accept()

    def quit_application(self) -> None:
        if self._quitting:
            QApplication.quit()
            return
        self._quitting = True
        self.poll_timer.stop()
        self.tray_retry_timer.stop()
        self.scheduler.shutdown()
        self.email_alerter.shutdown()
        self.tray.hide()
        QApplication.quit()
