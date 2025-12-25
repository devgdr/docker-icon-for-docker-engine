#!/home/mehdi/test/docker-tray/venv/bin/python3
"""
Docker KDE System Tray Application
A lightweight Docker management tray icon for KDE Plasma.

Uses threading for non-blocking Docker operations.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
)


# =============================================================================
# Constants
# =============================================================================

APP_NAME = "Docker Tray"
SCRIPT_DIR = Path(__file__).parent
ICON_PATH = SCRIPT_DIR / "icons" / "docker.png"

# Timing
REFRESH_INTERVAL_MS = 15000  # 15 seconds
LOG_FOLLOW_INTERVAL_MS = 2000
DOCKER_TIMEOUT_SHORT = 3
DOCKER_TIMEOUT_LONG = 30
DOCKER_TIMEOUT_ACTION = 60


class Colors:
    """UI Color constants."""
    BACKGROUND = "#1e1e2e"
    FOREGROUND = "#cdd6f4"
    SURFACE = "#313244"
    BORDER = "#45475a"
    GREEN = "#22c55e"
    ORANGE = "#f59e0b"
    RED = "#ef4444"
    DOCKER_BLUE = "#2496ED"


class Status(Enum):
    """Docker status states."""
    RUNNING = "running"
    IDLE = "idle"
    STOPPED = "stopped"


# =============================================================================
# Styles
# =============================================================================

MENU_STYLE = f"""
QMenu {{
    background-color: {Colors.BACKGROUND};
    color: {Colors.FOREGROUND};
    border: 1px solid {Colors.BORDER};
    padding: 5px;
    border-radius: 6px;
}}
QMenu::item {{
    padding: 8px 20px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {Colors.SURFACE};
}}
QMenu::separator {{
    height: 1px;
    background-color: {Colors.BORDER};
    margin: 5px 10px;
}}
"""

LOG_DIALOG_STYLE = f"""
QDialog {{
    background-color: {Colors.BACKGROUND};
}}
QTextEdit {{
    background-color: {Colors.BACKGROUND};
    color: {Colors.FOREGROUND};
    font-family: 'JetBrains Mono', 'Fira Code', 'Consolas', monospace;
    font-size: 11px;
    padding: 10px;
    border: none;
    border-radius: 6px;
}}
QPushButton {{
    background-color: {Colors.SURFACE};
    color: {Colors.FOREGROUND};
    border: 1px solid {Colors.BORDER};
    padding: 8px 16px;
    border-radius: 4px;
}}
QPushButton:hover {{
    background-color: {Colors.BORDER};
}}
QPushButton:checked {{
    background-color: {Colors.GREEN};
    color: #000000;
}}
"""


# =============================================================================
# Utilities
# =============================================================================

def notify(title: str, message: str, icon: str = "docker") -> None:
    """Send a desktop notification (non-blocking)."""
    def _send():
        try:
            subprocess.run(
                ["notify-send", "-a", APP_NAME, "-i", icon, title, message],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()


def run_docker_sync(*args: str, timeout: int = DOCKER_TIMEOUT_SHORT) -> subprocess.CompletedProcess | None:
    """Run a docker command synchronously."""
    try:
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


@dataclass
class Container:
    """Represents a Docker container."""
    name: str
    image: str
    state: str
    status: str
    
    @classmethod
    def from_json(cls, data: dict) -> Container:
        return cls(
            name=data.get("Names", "unknown"),
            image=data.get("Image", "unknown"),
            state=data.get("State", "unknown"),
            status=data.get("Status", ""),
        )
    
    @property
    def is_running(self) -> bool:
        return self.state == "running"
    
    @property
    def display_name(self) -> str:
        return self.name[:22] + "..." if len(self.name) > 22 else self.name


# =============================================================================
# Signal Bridge (for thread-safe UI updates)
# =============================================================================

class SignalBridge(QObject):
    """Bridge for thread-safe signal emission."""
    status_updated = pyqtSignal()
    action_completed = pyqtSignal(str, str)  # action, result message


# =============================================================================
# Dialogs
# =============================================================================

class LogDialog(QDialog):
    """Dialog to display container logs."""
    
    def __init__(self, container_name: str, parent=None):
        super().__init__(parent)
        self.container_name = container_name
        self._setup_ui()
        self._setup_timer()
        self._load_logs_async()
    
    def _setup_ui(self) -> None:
        self.setWindowTitle(f"Logs: {self.container_name}")
        self.setMinimumSize(750, 550)
        self.setStyleSheet(LOG_DIALOG_STYLE)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setPlainText("Loading logs...")
        layout.addWidget(self.log_text)
        
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(8)
        
        self.refresh_btn = QPushButton("🔄 Refresh")
        self.refresh_btn.clicked.connect(self._load_logs_async)
        btn_layout.addWidget(self.refresh_btn)
        
        self.follow_btn = QPushButton("📡 Follow")
        self.follow_btn.setCheckable(True)
        self.follow_btn.clicked.connect(self._toggle_follow)
        btn_layout.addWidget(self.follow_btn)
        
        btn_layout.addStretch()
        
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        btn_layout.addWidget(close_btn)
        
        layout.addLayout(btn_layout)
    
    def _setup_timer(self) -> None:
        self.follow_timer = QTimer()
        self.follow_timer.timeout.connect(self._load_logs_async)
    
    def _load_logs_async(self) -> None:
        """Load logs in background thread."""
        def _load():
            result = run_docker_sync("logs", "--tail", "300", self.container_name, timeout=10)
            if result:
                logs = result.stdout + result.stderr
                # Use QTimer to update UI from main thread
                QTimer.singleShot(0, lambda: self._update_logs(logs or "No logs available."))
            else:
                QTimer.singleShot(0, lambda: self._update_logs("Failed to load logs."))
        
        threading.Thread(target=_load, daemon=True).start()
    
    def _update_logs(self, text: str) -> None:
        """Update log text (called from main thread)."""
        self.log_text.setPlainText(text)
        scrollbar = self.log_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
    
    def _toggle_follow(self) -> None:
        if self.follow_btn.isChecked():
            self.follow_timer.start(LOG_FOLLOW_INTERVAL_MS)
        else:
            self.follow_timer.stop()
    
    def closeEvent(self, event) -> None:
        self.follow_timer.stop()
        super().closeEvent(event)


# =============================================================================
# Main Tray Application
# =============================================================================

class DockerTray(QSystemTrayIcon):
    """Docker system tray application with async operations."""
    
    TERMINALS = [
        ["konsole", "-e"],
        ["gnome-terminal", "--"],
        ["kitty", "-e"],
        ["alacritty", "-e"],
        ["xterm", "-e"],
    ]
    
    def __init__(self):
        super().__init__()
        
        self.docker_running: bool = False
        self.containers: list[Container] = []
        self._dialogs: list[QDialog] = []
        self._menu_built = False
        
        # Signal bridge for thread-safe updates
        self._signals = SignalBridge()
        self._signals.status_updated.connect(self._on_status_updated)
        self._signals.action_completed.connect(self._on_action_completed)
        
        # Set a placeholder icon immediately
        self._set_placeholder_icon()
        
        # Setup menu (will be built on first show)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._on_menu_about_to_show)
        self.setContextMenu(self.menu)
        
        # Fetch initial status async
        self._fetch_status_async()
        
        # Periodic refresh timer
        self._timer = QTimer()
        self._timer.timeout.connect(self._fetch_status_async)
        self._timer.start(REFRESH_INTERVAL_MS)
        
        # Click handler
        self.activated.connect(self._on_activated)
        
        self.show()
        notify(APP_NAME, "Docker tray started! 🐳")
    
    def _set_placeholder_icon(self) -> None:
        """Set a placeholder icon while loading."""
        self.setIcon(self._create_icon(Status.STOPPED))
        self.setToolTip("Docker Tray - Loading...")
    
    # -------------------------------------------------------------------------
    # Async Status Fetching
    # -------------------------------------------------------------------------
    
    def _fetch_status_async(self) -> None:
        """Fetch Docker status in background thread."""
        def _fetch():
            try:
                result = run_docker_sync("info", timeout=DOCKER_TIMEOUT_SHORT)
                docker_running = result is not None and result.returncode == 0
                
                containers = []
                if docker_running:
                    result = run_docker_sync("ps", "-a", "--format", "{{json .}}", timeout=5)
                    if result and result.stdout:
                        for line in result.stdout.strip().split("\n"):
                            if line:
                                try:
                                    containers.append(Container.from_json(json.loads(line)))
                                except json.JSONDecodeError:
                                    pass
                
                # Store results and signal UI update
                self.docker_running = docker_running
                self.containers = containers
                self._signals.status_updated.emit()
                
            except Exception:
                self.docker_running = False
                self.containers = []
                self._signals.status_updated.emit()
        
        threading.Thread(target=_fetch, daemon=True).start()
    
    def _on_status_updated(self) -> None:
        """Handle status update signal (runs in main thread)."""
        self._update_icon()
    
    # -------------------------------------------------------------------------
    # Icon Management
    # -------------------------------------------------------------------------
    
    def _get_status(self) -> Status:
        if not self.docker_running:
            return Status.STOPPED
        running_count = sum(1 for c in self.containers if c.is_running)
        return Status.RUNNING if running_count > 0 else Status.IDLE
    
    def _get_status_color(self, status: Status) -> QColor:
        return {
            Status.RUNNING: QColor(Colors.GREEN),
            Status.IDLE: QColor(Colors.ORANGE),
            Status.STOPPED: QColor(Colors.RED),
        }[status]
    
    def _create_icon(self, status: Status) -> QIcon:
        size = 64
        indicator_size = 14
        
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        if ICON_PATH.exists():
            base = QPixmap(str(ICON_PATH))
            base = base.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            x = (size - base.width()) // 2
            y = (size - base.height()) // 2
            painter.drawPixmap(x, y, base)
        else:
            color = Colors.DOCKER_BLUE if status != Status.STOPPED else Colors.RED
            painter.setBrush(QColor(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(8, 8, 48, 48, 8, 8)
        
        # Status indicator
        painter.setBrush(self._get_status_color(status))
        painter.setPen(QColor("#000000"))
        painter.drawEllipse(size - indicator_size - 2, size - indicator_size - 2, indicator_size, indicator_size)
        
        painter.end()
        return QIcon(pixmap)
    
    def _update_icon(self) -> None:
        status = self._get_status()
        self.setIcon(self._create_icon(status))
        
        if not self.docker_running:
            self.setToolTip("Docker: Not Running ❌")
        else:
            running = sum(1 for c in self.containers if c.is_running)
            stopped = len(self.containers) - running
            self.setToolTip(f"Docker Engine\n🟢 Running: {running}\n⚪ Stopped: {stopped}")
    
    # -------------------------------------------------------------------------
    # Menu Building
    # -------------------------------------------------------------------------
    
    def _on_menu_about_to_show(self) -> None:
        """Build menu when it's about to show."""
        self._build_menu()
    
    def _build_menu(self) -> None:
        self.menu.clear()
        self.menu.setStyleSheet(MENU_STYLE)
        
        # Header
        header = self.menu.addAction("🐳 Docker Tray")
        header.setEnabled(False)
        self.menu.addSeparator()
        
        if not self.docker_running:
            self._build_docker_stopped_menu()
        else:
            self._build_containers_menu()
            self._build_actions_menu()
        
        self._build_footer_menu()
    
    def _build_docker_stopped_menu(self) -> None:
        err = self.menu.addAction("⚠️ Docker not running")
        err.setEnabled(False)
        start = self.menu.addAction("🚀 Start Docker Service")
        start.triggered.connect(self._start_docker_service)
    
    def _build_containers_menu(self) -> None:
        running = [c for c in self.containers if c.is_running]
        stopped = [c for c in self.containers if not c.is_running]
        
        if running:
            hdr = self.menu.addAction(f"🟢 Running ({len(running)})")
            hdr.setEnabled(False)
            for c in running:
                self._add_container_submenu(c)
        
        if stopped:
            if running:
                self.menu.addSeparator()
            hdr = self.menu.addAction(f"⚪ Stopped ({len(stopped)})")
            hdr.setEnabled(False)
            for c in stopped:
                self._add_container_submenu(c)
        
        if not self.containers:
            empty = self.menu.addAction("📦 No containers")
            empty.setEnabled(False)
    
    def _add_container_submenu(self, container: Container) -> None:
        submenu = QMenu(f"  📦 {container.display_name}", self.menu)
        submenu.setStyleSheet(MENU_STYLE)
        
        info = submenu.addAction(f"Image: {container.image[:30]}")
        info.setEnabled(False)
        submenu.addSeparator()
        
        if container.is_running:
            submenu.addAction("⏹️ Stop").triggered.connect(
                lambda _, n=container.name: self._docker_action_async("stop", n))
            submenu.addAction("🔄 Restart").triggered.connect(
                lambda _, n=container.name: self._docker_action_async("restart", n))
            submenu.addAction("💻 Shell").triggered.connect(
                lambda _, n=container.name: self._exec_shell(n))
        else:
            submenu.addAction("▶️ Start").triggered.connect(
                lambda _, n=container.name: self._docker_action_async("start", n))
            submenu.addAction("🗑️ Remove").triggered.connect(
                lambda _, n=container.name: self._docker_action_async("rm", n))
        
        submenu.addAction("📋 Logs").triggered.connect(
            lambda _, n=container.name: self._show_logs(n))
        
        self.menu.addMenu(submenu)
    
    def _build_actions_menu(self) -> None:
        self.menu.addSeparator()
        prune = self.menu.addAction("🧹 Prune Unused")
        prune.triggered.connect(self._prune_async)
        stop_all = self.menu.addAction("⏹️ Stop All")
        stop_all.triggered.connect(self._stop_all_async)
    
    def _build_footer_menu(self) -> None:
        self.menu.addSeparator()
        refresh = self.menu.addAction("🔄 Refresh")
        refresh.triggered.connect(self._manual_refresh)
        terminal = self.menu.addAction("💻 Terminal")
        terminal.triggered.connect(self._open_terminal)
        self.menu.addSeparator()
        quit_act = self.menu.addAction("❌ Quit")
        quit_act.triggered.connect(QApplication.quit)
    
    # -------------------------------------------------------------------------
    # Async Docker Actions
    # -------------------------------------------------------------------------
    
    def _docker_action_async(self, action: str, container: str) -> None:
        """Run docker action in background."""
        def _run():
            result = run_docker_sync(action, container, timeout=DOCKER_TIMEOUT_ACTION)
            if result and result.returncode == 0:
                self._signals.action_completed.emit(action, f"✅ {action.title()} '{container}' OK")
            else:
                error = result.stderr[:60] if result else "Timeout"
                self._signals.action_completed.emit(action, f"❌ {action} failed: {error}")
            self._fetch_status_async()
        
        threading.Thread(target=_run, daemon=True).start()
        notify("Docker", f"⏳ {action.title()}ing {container}...")
    
    def _on_action_completed(self, action: str, message: str) -> None:
        """Handle action completion (main thread)."""
        notify("Docker", message)
    
    def _stop_all_async(self) -> None:
        """Stop all containers async."""
        def _run():
            running = [c for c in self.containers if c.is_running]
            for c in running:
                run_docker_sync("stop", c.name, timeout=DOCKER_TIMEOUT_LONG)
            self._signals.action_completed.emit("stop", f"⏹️ Stopped {len(running)} containers")
            self._fetch_status_async()
        
        threading.Thread(target=_run, daemon=True).start()
        notify("Docker", "⏳ Stopping all containers...")
    
    def _prune_async(self) -> None:
        """Prune system async."""
        def _run():
            result = run_docker_sync("system", "prune", "-f", timeout=DOCKER_TIMEOUT_ACTION)
            if result and result.returncode == 0:
                self._signals.action_completed.emit("prune", "🧹 Pruned unused resources")
            else:
                self._signals.action_completed.emit("prune", "❌ Prune failed")
            self._fetch_status_async()
        
        threading.Thread(target=_run, daemon=True).start()
        notify("Docker", "⏳ Pruning...")
    
    # -------------------------------------------------------------------------
    # Other Actions
    # -------------------------------------------------------------------------
    
    def _show_logs(self, container_name: str) -> None:
        dialog = LogDialog(container_name)
        self._dialogs.append(dialog)
        dialog.show()
    
    def _exec_shell(self, name: str) -> None:
        for term in self.TERMINALS:
            try:
                subprocess.Popen([*term, "docker", "exec", "-it", name, "/bin/sh"])
                return
            except FileNotFoundError:
                continue
        notify("Error", "No terminal emulator found")
    
    def _open_terminal(self) -> None:
        for term in self.TERMINALS:
            try:
                subprocess.Popen([term[0]])
                return
            except FileNotFoundError:
                continue
    
    def _start_docker_service(self) -> None:
        try:
            subprocess.Popen(["pkexec", "systemctl", "start", "docker"])
            notify("Docker", "🚀 Starting Docker service...")
            QTimer.singleShot(3000, self._fetch_status_async)
        except FileNotFoundError:
            notify("Error", "pkexec not found")
    
    def _manual_refresh(self) -> None:
        self._fetch_status_async()
        notify(APP_NAME, "🔄 Refreshing...")
    
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self._manual_refresh()


# =============================================================================
# Entry Point
# =============================================================================

def main() -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("Error: System tray not available!", file=sys.stderr)
        sys.exit(1)
    
    tray = DockerTray()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
