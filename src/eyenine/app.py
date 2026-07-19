from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QLockFile, QObject, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import QAbstractButton, QApplication, QMessageBox

from .alerts import SecretStore
from .brand import app_icon, load_brand_fonts
from .database import Database
from .main_window import MainWindow
from .styles import capture_system_theme


class InteractiveCursorFilter(QObject):
    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Polish and isinstance(watched, QAbstractButton):
            watched.setCursor(Qt.PointingHandCursor)
        return super().eventFilter(watched, event)


def install_interactive_cursors(app: QApplication) -> None:
    cursor_filter = InteractiveCursorFilter(app)
    app.installEventFilter(cursor_filter)
    app._eyenine_cursor_filter = cursor_filter


def application_data_dir() -> Path:
    override = os.getenv("EYENINE_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("EyeNine")
    app.setOrganizationName("EyeNine")
    app.setApplicationDisplayName("EyeNine")
    app.setQuitOnLastWindowClosed(False)
    capture_system_theme(app)
    load_brand_fonts(app)
    app.setWindowIcon(app_icon())
    install_interactive_cursors(app)

    data_dir = application_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data_dir / "eyenine.lock"))
    lock.setStaleLockTime(30_000)
    if not lock.tryLock(100):
        if not lock.removeStaleLockFile() or not lock.tryLock(100):
            QMessageBox.information(None, "EyeNine is already open", "Only one EyeNine instance can monitor this database at a time.")
            return 0

    try:
        database = Database(data_dir / "eyenine.sqlite3")
        secrets = SecretStore(data_dir / "secrets.json")
        window = MainWindow(database, secrets)
        previous_handlers: dict[signal.Signals, object] = {}

        def request_shutdown(_signum, _frame) -> None:
            window.quit_application()

        for interrupt in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[interrupt] = signal.getsignal(interrupt)
            signal.signal(interrupt, request_shutdown)
        # Python dispatches signal handlers between bytecode instructions. This
        # heartbeat keeps the Qt event loop from delaying Ctrl+C while idle.
        signal_heartbeat = QTimer(app)
        signal_heartbeat.timeout.connect(lambda: None)
        signal_heartbeat.start(100)
        window.show()
        try:
            return app.exec()
        finally:
            for interrupt, handler in previous_handlers.items():
                signal.signal(interrupt, handler)
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
