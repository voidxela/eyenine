"""Qualify the standalone Linux bundle using a fresh, synthetic profile.

Run with the project test interpreter and no real services. Under an isolated
Xvfb display, --desktop additionally drives the packaged application's UI.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton, QScrollArea

from eyenine.alerts import SecretStore
from eyenine.app import capture_system_theme, load_brand_fonts
from eyenine.database import Database
from eyenine.main_window import MainWindow
from eyenine.models import Endpoint, EndpointType, StrategyConfig, StrategyKind
from eyenine.pages import ExportRangeDialog


class HealthHandler(BaseHTTPRequestHandler):
    healthy = True

    def do_GET(self):
        self.send_response(200 if self.healthy else 503)
        self.end_headers()
        self.wfile.write(b"healthy" if self.healthy else b"failed")

    def log_message(self, *args):
        pass


def wait_for(predicate, description, seconds=20):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError(f"Timed out: {description}")


def xdo(*args, capture=False):
    return subprocess.run(
        ["xdotool", *map(str, args)], check=True, text=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def window_named(title):
    def find():
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", f"^{title}$"],
            text=True, capture_output=True,
        )
        return result.stdout.strip().splitlines()[-1] if result.returncode == 0 and result.stdout.strip() else None

    return wait_for(find, f"visible window {title}")


def screenshot(window, path):
    if shutil.which("import"):
        subprocess.run(["import", "-window", str(window), str(path)], check=False)


def click(window, point):
    xdo("mousemove", "--window", window, *point, "click", 1)


def assert_exports(paths, db, endpoint):
    checks = json.loads(paths[1].read_text())["checks"]
    with paths[0].open() as handle:
        rows = list(csv.DictReader(handle))
    ids = {record.id for record in db.history(endpoint.id)}
    assert ids and {int(row["id"]) for row in rows} == {row["id"] for row in checks} == ids
    assert {row["endpoint_name"] for row in checks} == {endpoint.name}
    assert json.loads(paths[1].read_text())["schema_version"] == 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", type=Path)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args()
    root = args.profile.resolve()
    executable = args.executable.resolve()
    root.mkdir(parents=True, exist_ok=False)
    home = root / "home"
    (home / "Documents").mkdir(parents=True)
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700)
    data = root / "data"
    # The bundle must not use the source checkout or the build interpreter.
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8",
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_RUNTIME_DIR": str(runtime), "EYENINE_DATA_DIR": str(data),
        "QT_QPA_PLATFORM": "xcb" if args.desktop else "offscreen",
        "QT_SCALE_FACTOR": "1",
    }
    if args.desktop:
        assert os.environ.get("DISPLAY"), "Use xvfb-run with an isolated display"
        env["DISPLAY"] = os.environ["DISPLAY"]
        if os.environ.get("XAUTHORITY"):
            env["XAUTHORITY"] = os.environ["XAUTHORITY"]

    procs = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def launch():
        log = (root / f"launch-{len(procs) + 1}.log").open("w")
        proc = subprocess.Popen([str(executable)], cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT)
        procs.append((proc, log))

        def ready():
            if proc.poll() is not None:
                log.flush()
                raise AssertionError(f"Package exited early ({proc.returncode}): {Path(log.name).read_text()}")
            return (data / "eyenine.sqlite3").exists() and (data / "eyenine.lock").exists()

        wait_for(ready, "profile initialized")
        if args.desktop:
            window_named("EyeNine")
        time.sleep(1)
        assert proc.poll() is None
        return proc

    def stop(proc):
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0, "Package did not exit cleanly"
        assert not (data / "eyenine.lock").exists(), "Profile lock remained after exit"

    try:
        proc = launch()
        stop(proc)
        db = Database(data / "eyenine.sqlite3")
        assert db.list_endpoints() == []
        endpoint = Endpoint(
            "Synthetic loopback qualification", EndpointType.URL,
            f"http://127.0.0.1:{server.server_port}/health",
            [StrategyConfig(StrategyKind.HTTP, settings={
                "method": "GET", "expected_codes": [[200, 299]], "expected_text": "healthy", "verify_tls": False,
            })],
            interval_seconds=1, notifications_enabled=False, email_enabled=False,
        )
        db.save_endpoint(endpoint)
        proc = launch()
        first = wait_for(lambda: next((r for r in db.history(endpoint.id) if r.status.value == "up"), None), "HTTP 200")
        assert first.detail["strategies"][0]["detail"]["status_code"] == 200
        HealthHandler.healthy = False
        down = wait_for(lambda: next((r for r in db.history(endpoint.id) if r.status.value == "down"), None), "HTTP 503")
        assert down.detail["strategies"][0]["detail"]["status_code"] == 503
        stop(proc)
        saved = {r.id for r in db.history(endpoint.id)}
        HealthHandler.healthy = True
        proc = launch()
        wait_for(lambda: next((r for r in db.history(endpoint.id) if r.id not in saved and r.status.value == "up"), None), "recovery after restart")
        stop(proc)
        assert saved.issubset({r.id for r in db.history(endpoint.id)})
        assert db.get_endpoint(endpoint.id).name == endpoint.name
        print("PASS: package launch, loopback up/down, restart, recovery, durable history", flush=True)
        # Freeze the test database while checking export. No real endpoints.
        endpoint = db.get_endpoint(endpoint.id)
        endpoint.enabled = False
        db.save_endpoint(endpoint)
        os.environ.update(env)
        app = QApplication([])
        app.setApplicationName("EyeNine")
        app.setOrganizationName("EyeNine")
        app.setQuitOnLastWindowClosed(False)
        capture_system_theme(app)
        load_brand_fonts(app)
        win = MainWindow(db, SecretStore(data / "secrets.json"))
        win.poll_timer.stop()
        win.show()
        app.processEvents()

        if args.desktop:
            # Use actual source layout on the same Xvfb display, not hardcoded
            # screen positions. Hide reference window before driving the bundle.
            def center(widget):
                pt = widget.mapTo(win, widget.rect().center())
                return pt.x(), pt.y()

            settings = center(win.settings_nav)
            dashboard = center(win.dashboard_nav)
            win.show_settings()
            app.processEvents()
            scroll = win.settings.findChild(QScrollArea)
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            app.processEvents()
            scroll_point = center(scroll.viewport())
            export_points = {
                b.text(): center(b) for b in win.settings.findChildren(QPushButton)
                if b.text() in ("Export CSV", "Export JSON")
            }
            range_dialog = ExportRangeDialog(win)
            range_dialog.show()
            app.processEvents()
            continue_button = next(b for b in range_dialog.findChildren(QPushButton) if b.text() == "Continue")
            point = continue_button.mapTo(range_dialog, continue_button.rect().center())
            continue_point = point.x(), point.y()
            range_dialog.hide()
            win.hide()
            app.processEvents()
            win.quit_application()
            proc = launch()
            window = window_named("EyeNine")
            xdo("windowfocus", window)
            screenshot(window, root / "packaged-dashboard.png")
            click(window, settings)
            time.sleep(0.5)
            xdo("mousemove", "--window", window, *scroll_point, "click", "--repeat", 16, 5)
            time.sleep(0.5)
            screenshot(window, root / "packaged-settings.png")
            paths = []
            for extension in ("csv", "json"):
                click(window, export_points[f"Export {extension.upper()}"])
                dialog = window_named("Choose export range")
                xdo("windowfocus", dialog)
                click(dialog, continue_point)
                save = window_named("Export all history")
                screenshot(save, root / f"packaged-export-{extension}.png")
                xdo("windowfocus", save, "key", "Return")
                done = window_named("Export complete")
                xdo("windowfocus", done, "key", "Return")
                candidates = list((home / "Documents").glob(f"*.{extension}"))
                assert len(candidates) == 1, f"Expected one exported {extension}"
                paths.append(candidates[0])
            assert_exports(paths, db, endpoint)
            click(window, dashboard)
            time.sleep(0.5)
            screenshot(window, root / "packaged-dashboard-return.png")
            stop(proc)
            print("PASS: packaged desktop navigation and actual CSV/JSON export", flush=True)
        else:
            win.show_endpoint(endpoint.id)
            app.processEvents()
            paths = [root / "checks.csv", root / "checks.json"]
            for path in paths:
                with (
                    patch("eyenine.pages.request_export_range", return_value=(None, None)),
                    patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")),
                    patch.object(QMessageBox, "information"),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    win.detail._export(endpoint, path.suffix[1:])
                    assert not warning.called
            assert_exports(paths, db, endpoint)
            win.quit_application()
            print("PASS: source Qt export callbacks used package-generated history", flush=True)
    finally:
        for proc, log in procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            log.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
