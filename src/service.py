"""Cross-platform user autostart service generator (Windows, macOS, Linux)."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from src.config import BASE_DIR

SERVICE_NAME = "orp-gateway"
MACOS_LABEL = "com.orp-gateway.gateway"
LEGACY_MACOS_LABEL = "com.orp-gateway.gateway"
CVSTHRA_MACOS_LABEL = "com.cvsthra.gateway"


def stop_conflicting_services(
    *,
    platform_name: str | None = None,
    home_dir: Path | None = None,
    runner: Any = subprocess.run,
) -> list[str]:
    """Prevent duplicate Gateway services by unloading conflicting legacy launchd/systemd units."""
    plat = platform_name or sys.platform
    stopped: list[str] = []
    if plat == "darwin":
        agents_dir = (home_dir or Path.home()) / "Library" / "LaunchAgents"
        for label in (LEGACY_MACOS_LABEL, CVSTHRA_MACOS_LABEL):
            plist = agents_dir / f"{label}.plist"
            if plist.exists():
                runner(["launchctl", "unload", "-w", str(plist)], check=False)
                stopped.append(label)
    return stopped


def render_linux_systemd_unit(python_exe: Path, workdir: Path) -> str:
    """Render a systemd --user unit file running orp-gateway serve on 127.0.0.1."""
    return (
        "[Unit]\n"
        "Description=ORP Gateway Local AI Gateway (127.0.0.1:4000)\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={workdir.as_posix()}\n"
        f"ExecStart={python_exe.as_posix()} -m src.cli serve --host 127.0.0.1 --port 4000\n"
        "Restart=on-failure\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def render_macos_launchd_plist(python_exe: Path, workdir: Path, log_dir: Path) -> bytes:
    """Render a macOS LaunchAgent plist running orp-gateway serve on 127.0.0.1."""
    payload = {
        "Label": MACOS_LABEL,
        "ProgramArguments": [
            python_exe.as_posix(),
            "-m",
            "src.cli",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "4000",
        ],
        "WorkingDirectory": workdir.as_posix(),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": (log_dir / "service-stdout.log").as_posix(),
        "StandardErrorPath": (log_dir / "service-stderr.log").as_posix(),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def render_windows_task_xml(python_exe: Path, workdir: Path) -> str:
    """Render a Windows Task Scheduler XML definition for user logon."""
    cmd = escape(str(python_exe))
    args = escape("-m src.cli serve --host 127.0.0.1 --port 4000")
    wd = escape(str(workdir))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Triggers>\n"
        "    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>\n"
        "  </Triggers>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{cmd}</Command>\n"
        f"      <Arguments>{args}</Arguments>\n"
        f"      <WorkingDirectory>{wd}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def target_service_path(platform_name: str | None = None, home_dir: Path | None = None) -> Path:
    """Return the OS-appropriate user service definition path."""
    plat = platform_name or sys.platform
    home = home_dir or Path.home()
    if plat.startswith("win"):
        local_app = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        return local_app / "orp-gateway" / "orp-gateway-task.xml"
    if plat == "darwin":
        return home / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"
    return home / ".config" / "systemd" / "user" / f"{SERVICE_NAME}.service"


def install_service(
    *,
    dry_run: bool = False,
    platform_name: str | None = None,
    workdir: Path | None = None,
    python_exe: Path | None = None,
    home_dir: Path | None = None,
) -> tuple[Path, str]:
    """Generate (and optionally register) the OS-native autostart service."""
    plat = platform_name or sys.platform
    wd = workdir or BASE_DIR
    py = python_exe or Path(sys.executable)
    dest = target_service_path(plat, home_dir=home_dir)

    if plat.startswith("win"):
        content_text = render_windows_task_xml(py, wd)
        if not dry_run:
            stop_conflicting_services(platform_name=plat, home_dir=home_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content_text, encoding="utf-16")
            subprocess.run(
                ["schtasks", "/Create", "/TN", "ORPGateway", "/XML", str(dest), "/F"],
                check=True,
            )
        return dest, content_text

    if plat == "darwin":
        log_dir = (home_dir or Path.home()) / "Library" / "Logs" / "orp-gateway"
        content_bytes = render_macos_launchd_plist(py, wd, log_dir)
        if not dry_run:
            stop_conflicting_services(platform_name=plat, home_dir=home_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            log_dir.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content_bytes)
            subprocess.run(["launchctl", "load", "-w", str(dest)], check=True)
        return dest, content_bytes.decode("utf-8")

    content_text = render_linux_systemd_unit(py, wd)
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content_text, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", f"{SERVICE_NAME}.service"], check=True
        )
    return dest, content_text


def uninstall_service(
    *,
    platform_name: str | None = None,
    home_dir: Path | None = None,
) -> Path:
    """Unregister and remove the OS-native autostart service definition."""
    plat = platform_name or sys.platform
    dest = target_service_path(plat, home_dir=home_dir)
    if plat.startswith("win"):
        subprocess.run(["schtasks", "/Delete", "/TN", "ORPGateway", "/F"], check=False)
    elif plat == "darwin" and dest.exists():
        subprocess.run(["launchctl", "unload", "-w", str(dest)], check=False)
    elif dest.exists():
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", f"{SERVICE_NAME}.service"], check=False
        )
    if dest.exists():
        dest.unlink()
    return dest
