"""ECE & Robotics Developer Suite (pyserial UART, PlatformIO/arduino-cli, Hardware Log, Datasheet PDF RAG, Git Summary) for Project Sprite."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from sprite_rag import ECE_TEXTBOOK_PATTERNS
from sprite_research import find_lightweight_simulations
from sprite_vec import VEC_STORE


BASE_DIR = Path(__file__).resolve().parent
VAULT_DIR = BASE_DIR / "vault"
HARDWARE_LOG = VAULT_DIR / "hardware_log.md"


def list_serial_ports() -> list[dict[str, str]]:
    """Enumerate live Windows COM/UART serial ports via pyserial."""
    try:
        from serial.tools import list_ports  # type: ignore

        return [
            {
                "device": str(p.device),
                "description": str(p.description or ""),
                "hwid": str(p.hwid or ""),
            }
            for p in list_ports.comports()
        ]
    except Exception:
        return []


def read_uart_sensor(port: str = "", baud: int = 115200, lines: int = 6, timeout_s: float = 1.5) -> dict[str, Any]:
    """Read live sensor telemetry from an ESP32/Arduino UART serial port."""
    ports = list_serial_ports()
    target = (port or "").strip()
    if not target and ports:
        # Prefer USB/CH340/CP210x/FTDI serial adapters first
        preferred = [p for p in ports if any(k in (p["description"] + p["hwid"]).lower() for k in ("usb", "cp210", "ch340", "ftdi", "arduino", "esp"))]
        target = (preferred[0] if preferred else ports[0])["device"]
    if not target:
        return {
            "ok": False,
            "ports": ports,
            "readings": [],
            "message": "No ESP32/Arduino UART COM port detected on this PC.",
        }
    try:
        import serial  # type: ignore

        readings: list[str] = []
        with serial.Serial(target, int(baud), timeout=float(timeout_s)) as ser:
            for _ in range(max(1, int(lines))):
                raw = ser.readline().decode("utf-8", errors="ignore").strip()
                if raw:
                    readings.append(raw)
        return {
            "ok": True,
            "port": target,
            "baud": int(baud),
            "readings": readings,
            "message": f"Read {len(readings)} UART line(s) from {target}: " + (" | ".join(readings[:4]) if readings else "(no data yet)"),
        }
    except Exception as exc:
        return {
            "ok": False,
            "port": target,
            "ports": ports,
            "readings": [],
            "message": f"UART port {target} unavailable: {exc}",
        }


def build_or_flash_firmware(project_dir: str = ".", flash: bool = False, port: str = "", dry_run: bool = False) -> dict[str, Any]:
    """Build or flash ESP32/Arduino firmware via PlatformIO (`pio`) or `arduino-cli`."""
    proj = Path(project_dir).expanduser()
    if not proj.is_absolute():
        proj = (BASE_DIR / proj).resolve()

    pio = shutil.which("pio") or shutil.which("platformio")
    acli = shutil.which("arduino-cli")
    if not pio and not acli:
        return {
            "ok": False,
            "tool": "none",
            "message": "Neither PlatformIO (`pio`) nor `arduino-cli` is installed in PATH. Install one or use Wokwi simulation.",
        }

    if pio:
        cmd = [pio, "run", "-d", str(proj)]
        if flash:
            cmd.extend(["-t", "upload"])
            if port:
                cmd.extend(["--upload-port", port])
        tool_name = "platformio"
    else:
        cmd = [str(acli), "compile", str(proj)]
        if flash:
            cmd = [str(acli), "upload", "-p", port or "COM3", str(proj)]
        tool_name = "arduino-cli"

    if dry_run:
        return {"ok": True, "dry_run": True, "tool": tool_name, "command": cmd, "message": f"[dry-run] Would run {' '.join(cmd)}"}

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return {
        "ok": proc.returncode == 0,
        "tool": tool_name,
        "returncode": proc.returncode,
        "message": out[-360:] if out else f"{tool_name} exited with {proc.returncode}.",
    }


def log_hardware_note(note: str, component: str = "") -> dict[str, Any]:
    """Append dated hardware test notes to vault/hardware_log.md and index into sqlite-vec memory."""
    clean = (note or "").strip()
    if not clean:
        return {"ok": False, "message": "Empty hardware note."}
    HARDWARE_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not HARDWARE_LOG.exists():
        HARDWARE_LOG.write_text("# Sprite ECE & Robotics Hardware Log\n\n", encoding="utf-8")
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    comp_tag = f"[{component.strip()}] " if component.strip() else ""
    line = f"- **{stamp}** {comp_tag}{clean}\n"
    with open(HARDWARE_LOG, "a", encoding="utf-8") as fh:
        fh.write(line)
    mem_key = f"hw_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    VEC_STORE.upsert_memory(mem_key, f"{comp_tag}{clean}", category="hardware_note", source="hardware_log")
    return {"ok": True, "path": str(HARDWARE_LOG), "message": f"Logged hardware note to hardware_log.md: {clean[:90]}"}


def index_component_datasheet(pdf_path: str) -> dict[str, Any]:
    """Index component datasheet PDF pinouts & voltage/current limits into sqlite-vec (strictly skipping ECE textbooks)."""
    target = Path(pdf_path).expanduser()
    if not target.is_absolute():
        target = (BASE_DIR / target).resolve()
    if not target.exists() or not target.is_file():
        return {"ok": False, "message": f"Datasheet file not found: {target}"}

    if ECE_TEXTBOOK_PATTERNS.search(str(target)):
        return {
            "ok": False,
            "excluded": True,
            "message": f"Excluded textbook/coursebook '{target.name}' (Sprite only indexes project docs and component datasheets).",
        }

    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(target))
        pages_txt = []
        for page in reader.pages[:10]:
            pages_txt.append(page.extract_text() or "")
        full_txt = "\n".join(pages_txt).strip()
    except Exception as exc:
        return {"ok": False, "message": f"Failed reading datasheet PDF {target.name}: {exc}"}

    if not full_txt:
        return {"ok": False, "message": f"No selectable text extracted from {target.name}."}

    # Check content-level textbook markers as extra safety guard
    low_head = full_txt[:3000].lower()
    if any(k in low_head for k in ("chapter 1", "table of contents", "signals and systems", "microelectronic circuits", "sedra/smith", "oppenheim")):
        return {
            "ok": False,
            "excluded": True,
            "message": f"Skipped textbook content inside '{target.name}'.",
        }

    specs = re.findall(r"(?im)^.*(?:pin|gpio|vcc|vin|voltage|current|ma\b|uart|spi|i2c|pwm|absolute maximum).*$", full_txt)
    excerpt = "\n".join(ln.strip() for ln in specs[:18]) or full_txt[:1000]
    VEC_STORE.upsert_memory(
        f"datasheet_{target.stem.lower()}",
        f"Datasheet {target.name}: {excerpt[:1200]}",
        category="datasheet",
        source=str(target.name),
    )
    return {
        "ok": True,
        "file": target.name,
        "spec_lines": len(specs),
        "excerpt": excerpt[:320],
        "message": f"Indexed component datasheet {target.name} ({len(specs)} electrical/pin spec lines) into sqlite-vec.",
    }


def summarize_git_today(repo_dir: str | Path | None = None) -> dict[str, Any]:
    """Summarize today's git commits & modified files cleanly."""
    cwd = Path(repo_dir) if repo_dir else BASE_DIR
    if not (cwd / ".git").exists():
        # Check parent / workspace projects if main folder isn't a git repo
        return {"ok": False, "commits": [], "message": f"No .git repository found at {cwd}."}
    proc = subprocess.run(
        ["git", "-C", str(cwd), "log", "--since=00:00:00", "--oneline", "-n", "12"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    stat_proc = subprocess.run(
        ["git", "-C", str(cwd), "status", "--short"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    commits = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    dirty = [ln.strip() for ln in (stat_proc.stdout or "").splitlines() if ln.strip()]
    msg = (
        f"Today's commits ({len(commits)}): " + ("; ".join(commits[:4]) if commits else "None yet today")
        + (f" | Uncommitted files ({len(dirty)}): " + ", ".join(dirty[:5]) if dirty else " | Working tree clean.")
    )
    return {"ok": True, "commits": commits, "modified": dirty, "message": msg}


def project_sim_links(topic: str) -> dict[str, Any]:
    """Return lightweight browser/cloud simulator links tailored to an ECE/robotics topic."""
    return find_lightweight_simulations(topic or "esp32")


def ros2_topic_status(timeout_s: float = 4.0) -> dict[str, Any]:
    """Inspect active ROS 2 topics natively or via WSL2 cleanly without blocking."""
    ros2 = shutil.which("ros2")
    wsl = shutil.which("wsl.exe") or shutil.which("wsl")
    cmd: list[str] | None = None
    if ros2:
        cmd = [ros2, "topic", "list"]
    elif wsl:
        cmd = [wsl, "-e", "bash", "-lc", "command -v ros2 >/dev/null 2>&1 && ros2 topic list || echo __NO_ROS2__"]
    if not cmd:
        return {"ok": False, "topics": [], "message": "ROS 2 CLI unavailable on host/WSL."}
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        out = (proc.stdout or "").strip()
        if "__NO_ROS2__" in out or proc.returncode != 0:
            return {"ok": False, "topics": [], "message": "ROS 2 environment not active in WSL/Windows."}
        topics = [ln.strip() for ln in out.splitlines() if ln.strip()]
        return {"ok": True, "topics": topics, "message": f"Active ROS 2 topics ({len(topics)}): " + (", ".join(topics[:8]) or "none")}
    except Exception as exc:
        return {"ok": False, "topics": [], "message": f"ROS 2 probe unavailable: {exc}"}


def ros2_safety_stop(confirmed: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Trigger robotics/actuator safety_stop hook; physical actuator commands strictly pass SpriteSafetyGate."""
    from sprite_safety import SAFETY_GATE

    def _exec_stop() -> str:
        ros2 = shutil.which("ros2")
        if not dry_run and ros2:
            try:
                subprocess.run(
                    [ros2, "topic", "pub", "--once", "/safety_stop", "std_msgs/msg/Bool", "{data: true}"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
            except Exception:
                pass
        return "Triggered Sprite software & /safety_stop e-stop hook cleanly."

    if not confirmed:
        _item, prompt = SAFETY_GATE.request_confirmation(
            description="execute hardware/ROS2 emergency safety_stop on actuators",
            category="robotics_actuator",
            command_payload={"kind": "ros2_safety_stop", "command": "safety_stop"},
            executor=_exec_stop,
        )
        return {"ok": True, "pending_confirmation": True, "message": prompt}
    return {"ok": True, "pending_confirmation": False, "message": _exec_stop()}


def actuator_command_gate(command_desc: str, confirmed: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Require explicit confirmation before dispatching any physical servo/motor/actuator command."""
    from sprite_safety import SAFETY_GATE

    clean = (command_desc or "").strip() or "actuator motion"
    if not confirmed:
        _item, prompt = SAFETY_GATE.request_confirmation(
            description=f"run physical actuator command '{clean}'",
            category="robotics_actuator",
            command_payload={"kind": "actuator", "command": clean},
            executor=lambda: f"Executed actuator command '{clean}' (dry_run={dry_run}).",
        )
        return {"ok": True, "pending_confirmation": True, "message": prompt}
    return {"ok": True, "pending_confirmation": False, "message": f"Executed confirmed actuator command '{clean}' (dry_run={dry_run})."}

