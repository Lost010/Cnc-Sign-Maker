#!/usr/bin/env python3
"""
Plasma Sheet Finder  v3
=======================
A GUI tool for GRBL-style CNC plasma tables (GRBL, grblHAL, FluidNC).

Tabs
----
1. Sheet         Finds the sheet's edges by touch-probing: width, length,
                 true lower-left corner, skew angle. Set work zero there,
                 or trace the outline ("Frame") to check it.
2. Torch height  Pierce height, cut height, pierce delay, switch offset,
                 safe Z. Cut-chart presets. Touch off Z0, measure thickness.
3. Height map    Probes a grid over the sheet to measure warp.
4. G-code        Adds IHS, pierce/cut heights, warp compensation and skew
                 rotation to a cut file.
5. Run           Built-in G-code sender: run the cut file from this program
                 (no other program needed). Pause, resume, stop, feed
                 override, dry run, live tool-path preview.
6. Connection    COM port / network / simulator, port sharing, take turns,
                 updates.

Sharing the table with another program (no extra drivers)
---------------------------------------------------------
Windows lets only one program open a COM port. This program can:
  * Run the job itself (Run tab) - nothing else needs the port.
  * Share its connection on a TCP port so a second program that can talk
    to GRBL over the network (telnet / TCP) connects through it.
  * Take turns: "Release port" frees the COM port for your other program,
    and "keep trying" grabs it again as soon as it is free.
  * Network mode: FluidNC / grblHAL boards with WiFi or Ethernet accept a
    network connection while USB is used by something else.

The plasma is only fired by G-code you run from the Run tab (M3).
Probing, framing, homing and height mapping never fire it.

Requirements: Python 3.8+ with tkinter. pyserial installs itself the first
time if missing. Start it with "Plasma Sheet Finder.pyw" or
"Start Plasma Sheet Finder.vbs" (no console window).
Add --console to see the console for debugging.
"""

__version__ = "3.1.0"

import json
import math
import os
import queue
import random
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections import deque
from dataclasses import dataclass, asdict

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

APP_NAME = "Plasma Sheet Finder"
GITHUB_REPO = "Lost010/Cnc-Sign-Maker"
GITHUB_BRANCH = "main"
GITHUB_FILE = "Plasma%20Sheet%20Finder/plasma_sheet_finder.py"
RELEASE_TAG_PREFIX = "plasma-v"
FROZEN = getattr(sys, "frozen", False)
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0          # CREATE_NO_WINDOW

APP_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                       "PlasmaSheetFinder")
os.makedirs(APP_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(APP_DIR, "settings.json")
OLD_CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".plasma_sheet_finder.json")
LOG_PATH = os.path.join(APP_DIR, "log.txt")


def file_log(msg):
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------------
# Hide the console window (Windows)
# --------------------------------------------------------------------------
def hide_console():
    """Hide the black cmd window when it belongs to this program only
    (double-click / py launcher). A window you opened yourself stays."""
    if not IS_WIN or "--console" in sys.argv:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        pids = (wintypes.DWORD * 16)()
        n = k32.GetConsoleProcessList(pids, 16)
        shells = ("cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "wt.exe")
        for i in range(min(n, 16)):
            h = k32.OpenProcess(0x1000, False, pids[i])   # QUERY_LIMITED_INFORMATION
            if not h:
                continue
            buf = ctypes.create_unicode_buffer(520)
            size = wintypes.DWORD(520)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if os.path.basename(buf.value).lower() in shells:
                    k32.CloseHandle(h)
                    return                                  # user's own shell: keep it
            k32.CloseHandle(h)
        ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


# --------------------------------------------------------------------------
# pyserial (installs itself if missing)
# --------------------------------------------------------------------------
try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None


def ensure_pyserial(log=print):
    """Import pyserial, installing it for this user if needed."""
    global serial
    if serial is not None:
        return True
    if FROZEN:
        return False
    log("pyserial is missing – installing it (one time)…")
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        py = py[:-len("pythonw.exe")] + "python.exe"
    try:
        r = subprocess.run([py, "-m", "pip", "install", "--user", "--quiet",
                            "--disable-pip-version-check", "pyserial"],
                           creationflags=NO_WINDOW, capture_output=True, timeout=300)
        if r.returncode != 0:
            r = subprocess.run([py, "-m", "pip", "install", "--quiet", "pyserial"],
                               creationflags=NO_WINDOW, capture_output=True, timeout=300)
        import site
        import importlib
        try:
            up = site.getusersitepackages()
            if up not in sys.path:
                sys.path.append(up)
        except Exception:
            pass
        importlib.invalidate_caches()
        import serial as _s
        import serial.tools.list_ports  # noqa: F401
        serial = _s
        log("pyserial installed.")
        return True
    except Exception as e:
        log(f"Could not install pyserial: {e}. Run:  py -m pip install pyserial")
        return False


LIKELY_CNC = ("ch340", "ch341", "arduino", "ftdi", "cp210", "usb serial", "usb-serial",
              "silicon labs", "esp32", "stm", "cncplasma", "plasma", "grbl", "fluidnc", "usb")


def list_serial_ports():
    """[(device, description)] sorted, likely CNC controllers first."""
    if serial is None:
        return []
    out = []
    for p in serial.tools.list_ports.comports():
        desc = (p.description or "").strip()
        if desc.endswith(f"({p.device})"):
            desc = desc[: -len(p.device) - 2].strip()
        if desc in ("n/a", p.device):
            desc = ""
        out.append((p.device, desc))

    def key(item):
        dev, desc = item
        likely = any(w in desc.lower() for w in LIKELY_CNC)
        num = int(re.sub(r"\D", "", dev) or 0)
        return (0 if likely else 1, num, dev)
    return sorted(out, key=key)


def port_label(dev, desc):
    return f"{dev} — {desc}" if desc else dev


def port_from_label(label):
    return label.split("—")[0].strip()


def parse_ver(s):
    nums = [int(n) for n in re.findall(r"\d+", s or "")[:3]]
    return tuple(nums + [0] * (3 - len(nums)))



# ==========================================================================
# Settings
# ==========================================================================
@dataclass
class ProbeSettings:
    step: float = 25.0            # mm between coarse probe points
    tolerance: float = 0.5        # mm, binary-search stop size
    probe_depth: float = 15.0     # mm max distance to probe down
    probe_feed: float = 600.0     # mm/min probing speed
    travel_feed: float = 4000.0   # mm/min XY moves
    edge_drop: float = 0.5        # mm: a touch this much lower than the sheet = slat, not sheet
    max_travel_x: float = 3100.0  # mm table size
    max_travel_y: float = 1600.0
    measure_skew: bool = True
    skew_offset: float = 300.0    # mm between the two skew probes


@dataclass
class TorchSettings:
    material: str = "Mild steel"
    thickness: float = 3.0        # mm
    amps: float = 45.0
    cut_height: float = 1.5       # mm torch-to-work while cutting
    pierce_height: float = 3.8    # mm torch-to-work while piercing
    pierce_delay: float = 0.2     # s
    cut_feed: float = 4000.0      # mm/min
    kerf: float = 1.5             # mm (info for your CAM)
    arc_voltage: float = 125.0    # V (info for an external THC)
    switch_offset: float = 0.0    # mm floating-head travel before the switch trips (0 for ohmic)
    safe_z: float = 10.0          # mm travel height above the sheet
    plunge_feed: float = 1000.0   # mm/min pierce -> cut height move
    ihs_depth: float = 40.0       # mm max IHS probe distance
    ihs_feed: float = 800.0       # mm/min IHS probe speed


# Generic starting values for a ~45 A air plasma. NOT a substitute for your
# machine's cut chart: replace them with the numbers from your torch manual.
CUT_CHART_COLUMNS = ["material", "thickness", "amps", "cut_height", "pierce_height",
                     "pierce_delay", "cut_feed", "kerf", "arc_voltage"]
DEFAULT_CUT_CHART = [
    ["Mild steel", 1.0, 30, 1.5, 3.8, 0.0, 7000, 1.0, 115],
    ["Mild steel", 1.5, 45, 1.5, 3.8, 0.1, 6000, 1.4, 120],
    ["Mild steel", 3.0, 45, 1.5, 3.8, 0.2, 4000, 1.5, 125],
    ["Mild steel", 6.0, 45, 1.5, 3.8, 0.5, 1800, 1.7, 130],
    ["Mild steel", 10.0, 45, 1.5, 4.5, 0.8, 900, 1.9, 136],
    ["Mild steel", 12.0, 45, 1.5, 4.5, 1.0, 650, 2.0, 140],
    ["Stainless", 1.5, 45, 1.5, 3.8, 0.1, 5500, 1.4, 118],
    ["Stainless", 3.0, 45, 1.5, 3.8, 0.3, 3200, 1.5, 124],
    ["Stainless", 6.0, 45, 1.5, 3.8, 0.6, 1400, 1.7, 132],
    ["Aluminium", 1.5, 45, 1.5, 3.8, 0.1, 7000, 1.6, 125],
    ["Aluminium", 3.0, 45, 1.5, 3.8, 0.2, 4800, 1.7, 130],
    ["Aluminium", 6.0, 45, 1.5, 3.8, 0.5, 2000, 1.9, 138],
]


class StopRequested(Exception):
    pass


# ==========================================================================
# Controllers
# ==========================================================================

# ==========================================================================
# Connection layer: transports -> Hub -> (this program, sender, TCP clients)
# ==========================================================================
# --------------------------------------------------------------------------
# Controller profiles (driver components)
# --------------------------------------------------------------------------
# A profile describes how to talk to one family of controller. GRBL, grblHAL
# and FluidNC all speak the same text dialect, so they share one driver and
# differ only in defaults. "Custom" is fully editable on the Connection tab,
# so a controller that speaks a GRBL-like text protocol with different tokens
# or baud can be added without touching the code.
DEFAULT_CUSTOM_PROFILE = {
    "name": "Custom", "baud": 115200, "status_char": "?", "reset_byte": 24,
    "ok_token": "ok", "error_prefix": "error", "line_end": "\n",
    "init_lines": ["$X"], "supports_probe": True, "welcome_contains": "for help]",
}
PROFILES = {
    "grbl":    {**DEFAULT_CUSTOM_PROFILE, "name": "GRBL (Arduino / Uno / Nano)"},
    "grblhal": {**DEFAULT_CUSTOM_PROFILE, "name": "grblHAL", "baud": 115200},
    "fluidnc": {**DEFAULT_CUSTOM_PROFILE, "name": "FluidNC (ESP32)", "baud": 115200},
    "custom":  dict(DEFAULT_CUSTOM_PROFILE),
}
PROFILE_LABELS = [("grbl", "GRBL (Arduino)"), ("grblhal", "grblHAL"),
                  ("fluidnc", "FluidNC"), ("custom", "Custom / other…")]


def get_profile(key, custom=None):
    if key == "custom" and custom:
        p = dict(DEFAULT_CUSTOM_PROFILE)
        p.update(custom)
        return p
    return dict(PROFILES.get(key, PROFILES["grbl"]))


class PortBusyError(Exception):
    def __init__(self, port):
        super().__init__(
            f"{port} is in use by another program (probably your plasma software). "
            "Close/disconnect it there, or use 'Keep trying' to take turns, "
            "or run the job from the Run tab here.")
        self.port = port


class SerialTransport:
    def __init__(self, port, baud, reset=False):
        if not ensure_pyserial():
            raise RuntimeError("pyserial is not available. Run:  py -m pip install pyserial")
        s = serial.Serial()
        s.port, s.baudrate = port, int(baud)
        s.timeout, s.write_timeout = 0.05, 3
        if not reset:          # don't reset the Arduino/controller on open
            s.dtr = False
            s.rts = False
        try:
            s.open()
        except Exception as e:
            msg = str(e)
            low = msg.lower()
            if ("permissionerror" in low or "access is denied" in low or "busy" in low
                    or "errno 16" in low or "in use" in low):
                raise PortBusyError(port) from e
            if "filenotfound" in low or "cannot find" in low or "no such file" in low:
                raise RuntimeError(f"{port} was not found. Check the USB cable, then press "
                                   "Refresh. (Device Manager > Ports shows the COM number.)") from e
            raise RuntimeError(f"Could not open {port}: {msg}") from e
        self.s = s
        self.name = port
        if reset:
            time.sleep(2.0)

    def read(self):
        return self.s.read(self.s.in_waiting or 1)

    def write(self, b):
        self.s.write(b)

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


_TELNET_RE = re.compile(rb"\xff[\xfb-\xfe].|\xff[\xf0-\xfa]", re.S)


class TcpTransport:
    """FluidNC / grblHAL over WiFi or Ethernet (telnet, usually port 23)."""

    def __init__(self, host, port):
        try:
            self.sock = socket.create_connection((host, int(port)), timeout=5)
        except OSError as e:
            raise RuntimeError(f"Could not reach {host}:{port} ({e}). Check the IP address "
                               "and that the controller is on the same network.") from e
        self.sock.settimeout(0.05)
        self.name = f"{host}:{port}"

    def read(self):
        try:
            d = self.sock.recv(4096)
        except socket.timeout:
            return b""
        if not d:
            raise ConnectionError("Controller closed the connection")
        return _TELNET_RE.sub(b"", d)

    def write(self, b):
        self.sock.sendall(b)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


REALTIME_BYTES = set(b"?!~\x18")


class Hub:
    """Owns the controller link. Several 'owners' (this program, the built-in
    sender, TCP clients) can send lines; every ok/error is routed back to the
    owner of the line it answers (GRBL answers in order)."""

    def __init__(self, transport, log=print, profile=None):
        self.t = transport
        self.log = log
        self.profile = profile or dict(DEFAULT_CUSTOM_PROFILE)
        self.ok_token = self.profile.get("ok_token", "ok")
        self.error_prefix = self.profile.get("error_prefix", "error")
        self.status_char = (self.profile.get("status_char", "?") or "?").encode()
        self.pending = deque()
        self.plock = threading.Lock()
        self.wlock = threading.Lock()
        self.cmd_lock = threading.Lock()
        self.owners = {}                 # owner id -> callback(line)
        self.events = []                 # callbacks for ALARM / RESET / LOST
        self.taps = []                   # callbacks for EVERY line (raw terminal)
        self.internal_q = queue.Queue()
        self.status = ""
        self.state = "Unknown"
        self.status_n = 0
        self.status_cv = threading.Condition()
        self.hold = 0
        self.held = []
        self.last_client_line = 0.0
        self.alive = True
        self.seen_welcome = False        # a controller banner has been received
        self.last_banner = ""
        self.client_bufs = {}
        self.owners["internal"] = self.internal_q.put
        self.owners["terminal"] = lambda line: None   # shown via taps instead
        threading.Thread(target=self._reader, daemon=True).start()

    # ---- low level
    def _write(self, b):
        with self.wlock:
            self.t.write(b)

    def realtime(self, b):
        self._write(b)

    def send_line(self, owner, line):
        if isinstance(line, str):
            line = line.encode(errors="ignore")
        with self.plock:
            self.pending.append(owner)
            self._write(line.rstrip(b"\r\n") + b"\n")

    def close(self):
        self.alive = False
        self.t.close()

    # ---- reading + routing
    def _reader(self):
        buf = b""
        while self.alive:
            try:
                d = self.t.read()
            except Exception as e:
                if self.alive:
                    self.log(f"Connection lost: {e}")
                    self.alive = False
                    self._event("LOST")
                break
            if not d:
                continue
            buf += d
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.strip().decode(errors="ignore")
                if line:
                    try:
                        self._route(line)
                    except Exception as e:
                        file_log(f"route error {e}")

    def _event(self, what):
        self.internal_q.put(what)
        for cb in list(self.events):
            try:
                cb(what)
            except Exception:
                pass

    def _route(self, line):
        for tap in list(self.taps):
            try:
                tap(line)
            except Exception:
                pass
        if line == self.ok_token or line.startswith(self.error_prefix):
            with self.plock:
                owner = self.pending.popleft() if self.pending else None
            self._deliver(owner, line)
        elif line.startswith("<"):
            st = line[1:].split("|")[0].split(":")[0]
            with self.status_cv:
                self.status, self.state = line, st
                self.status_n += 1
                self.status_cv.notify_all()
            self._broadcast_clients(line)
        elif line.startswith("Grbl ") or line.startswith("GrblHAL") or "for help]" in line:
            with self.plock:
                self.pending.clear()
            self.seen_welcome = True
            self.last_banner = line
            self.log(f"Controller: {line}")
            self._broadcast_clients(line)
            self._event("RESET")
        elif line.startswith("ALARM"):
            self.log(f"Controller {line}  (unlock with $X or home)")
            self._broadcast_clients(line)
            self._event(line)
        elif line.startswith("[MSG") or line.startswith("[echo"):
            self._broadcast_clients(line)
            if "[MSG" in line:
                self.log(f"Controller {line}")
        else:
            with self.plock:
                owner = self.pending[0] if self.pending else None
            self._deliver(owner, line)

    def _deliver(self, owner, line):
        cb = self.owners.get(owner)
        if cb:
            cb(line)
        else:
            self._broadcast_clients(line)

    def _broadcast_clients(self, line):
        for oid, cb in list(self.owners.items()):
            if oid.startswith("tcp:"):
                cb(line)

    # ---- this program's own commands
    def command(self, line, timeout=120.0):
        """Send one line, wait for ok. Returns the other reply lines."""
        if not self.alive:
            raise RuntimeError("Not connected")
        with self.cmd_lock:
            while not self.internal_q.empty():
                self.internal_q.get_nowait()
            self.send_line("internal", line)
            lines = []
            end = time.time() + timeout
            while time.time() < end:
                try:
                    r = self.internal_q.get(timeout=0.5)
                except queue.Empty:
                    if not self.alive:
                        raise RuntimeError("Connection lost")
                    continue
                if r == self.ok_token:
                    return lines
                if r.startswith(self.error_prefix):
                    raise RuntimeError(f"Controller: '{line}' -> {r}{grbl_error_text(r)}")
                if r.startswith("ALARM"):
                    raise RuntimeError(f"Controller alarm during '{line}': {r}")
                if r in ("RESET", "LOST"):
                    raise RuntimeError(f"Controller {r.lower()} during '{line}'")
                lines.append(r)
            raise TimeoutError(f"No reply to '{line}'")

    def request_status(self, timeout=1.0):
        with self.status_cv:
            n = self.status_n
        self.realtime(self.status_char)
        with self.status_cv:
            self.status_cv.wait_for(lambda: self.status_n > n, timeout)
            return self.status

    # ---- other programs (TCP clients)
    def from_client(self, cid, data):
        buf = self.client_bufs.get(cid, b"")
        for byte in data:
            if byte in REALTIME_BYTES or byte >= 0x80:
                self.realtime(bytes([byte]))
                continue
            if byte == 10:  # \n
                line = buf.rstrip(b"\r")
                buf = b""
                self.last_client_line = time.time()
                if self.hold:
                    self.held.append((cid, line))
                else:
                    self.send_line(cid, line)
            else:
                buf += bytes([byte])
        self.client_bufs[cid] = buf

    def hold_clients(self):
        self.hold += 1

    def release_clients(self):
        self.hold = max(0, self.hold - 1)
        if not self.hold:
            held, self.held = self.held, []
            for cid, line in held:
                if cid in self.owners:
                    self.send_line(cid, line)

    def client_busy(self):
        with self.plock:
            other = any(o not in ("internal", "sender") for o in self.pending)
        return other or (time.time() - self.last_client_line) < 1.5


GRBL_ERRORS = {
    "1": "G-code word without a letter", "2": "bad number format", "3": "unknown $ command",
    "8": "not idle ($ command while running)", "9": "locked – alarm active, unlock with $X",
    "15": "jog target outside the machine travel", "16": "bad jog command",
    "20": "unsupported G-code command", "22": "feed rate not set", "33": "invalid arc / target",
}


def grbl_error_text(r):
    code = r.split(":")[-1].strip()
    return f" ({GRBL_ERRORS[code]})" if code in GRBL_ERRORS else ""


class TcpShare:
    """Lets another program connect to the controller through this one."""

    def __init__(self, hub, port=2323, allow_lan=False, log=print):
        self.hub, self.log = hub, log
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("0.0.0.0" if allow_lan else "127.0.0.1", int(port)))
        self.srv.listen(4)
        self.srv.settimeout(0.5)
        self.port = int(port)
        self.conns = {}
        self.alive = True
        threading.Thread(target=self._accept, daemon=True).start()
        log(f"Sharing the controller on TCP port {port}"
            f"{' (whole network)' if allow_lan else ' (this PC only)'}")

    def _accept(self):
        while self.alive:
            try:
                c, addr = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            cid = f"tcp:{addr[0]}:{addr[1]}"
            c.settimeout(0.2)
            self.conns[cid] = c

            def send(line, c=c):
                try:
                    c.sendall((line + "\r\n").encode())
                except OSError:
                    pass
            self.hub.owners[cid] = send
            self.log(f"Program connected through share: {addr[0]}")
            threading.Thread(target=self._client, args=(cid, c), daemon=True).start()

    def _client(self, cid, c):
        while self.alive and self.hub.alive:
            try:
                d = c.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not d:
                break
            self.hub.from_client(cid, _TELNET_RE.sub(b"", d))
        self.hub.owners.pop(cid, None)
        self.conns.pop(cid, None)
        try:
            c.close()
        except OSError:
            pass
        self.log(f"Shared program disconnected ({cid[4:]})")

    def close(self):
        self.alive = False
        for c in list(self.conns.values()):
            try:
                c.close()
            except OSError:
                pass
        try:
            self.srv.close()
        except OSError:
            pass


class GrblController:
    """This program's view of a GRBL-compatible controller (through the Hub)."""

    POS_RE = re.compile(r"(MPos|WPos):([-\d.]+),([-\d.]+),([-\d.]+)")
    WCO_RE = re.compile(r"WCO:([-\d.]+),([-\d.]+),([-\d.]+)")
    PRB_RE = re.compile(r"\[PRB:([-\d.]+),([-\d.]+),([-\d.]+)(?:,[-\d.]+)*:(\d)\]")

    def __init__(self, transport, log=print, profile=None):
        self.log = log
        self.profile = profile or dict(DEFAULT_CUSTOM_PROFILE)
        self.hub = Hub(transport, log, self.profile)
        self.wco = (0.0, 0.0, 0.0)
        self.name = transport.name
        self.share = None
        # Robust handshake: many boards reset and print a banner the instant the
        # port opens, which would eat an empty-line "ok". So we poll for a status
        # report (works even in Alarm) and also accept the power-on banner.
        self.hub.realtime(b"\r\n")
        deadline = time.time() + 6.0
        ready = False
        while time.time() < deadline:
            if self.hub.seen_welcome:
                ready = True
                break
            try:
                if self.hub.request_status(0.6):
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.15)
        if not ready:
            self.hub.close()
            raise RuntimeError(
                f"{self.name} opened, but nothing answered like a GRBL controller.\n"
                "• Check the baud rate (115200 is usual; some boards use 250000).\n"
                "• Make sure it is a GRBL / grblHAL / FluidNC board – if it is a different\n"
                "  controller, pick its type (or 'Custom') on the Connection tab.\n"
                "• Try ticking 'Reset controller on connect'.")
        for line in self.profile.get("init_lines", ["$X"]):
            try:
                self.send(line)      # e.g. $X clears a power-on alarm lock
            except Exception:
                pass
        try:
            self.position()
        except Exception:
            pass

    def supports_probe(self):
        return bool(self.profile.get("supports_probe", True))

    def send_terminal(self, line):
        """Send a raw line typed in the terminal (not tracked as a job line)."""
        self.hub.send_line("terminal", line)

    @property
    def state(self):
        return self.hub.state

    def close(self):
        if self.share:
            self.share.close()
        self.hub.close()

    def send(self, line, timeout=120.0):
        return self.hub.command(line, timeout)

    def emergency_stop(self):
        try:
            self.hub.realtime(b"!")
            time.sleep(0.25)
            self.hub.realtime(b"\x18")
        except Exception:
            pass

    def wait_idle(self):
        self.send("G4 P0.01")

    def last_position(self):
        """Position from the newest status report (does not wait)."""
        return self._parse_status(self.hub.status)

    def position(self):
        st = self.hub.request_status(1.0)
        return self._parse_status(st)

    def _parse_status(self, st):
        if not st:
            raise TimeoutError("No status report")
        w = self.WCO_RE.search(st)
        if w:
            self.wco = tuple(float(v) for v in w.groups())
        m = self.POS_RE.search(st)
        if not m:
            raise TimeoutError("Bad status report")
        p = tuple(float(v) for v in m.groups()[1:])
        if m.group(1) == "MPos":
            p = tuple(a - b for a, b in zip(p, self.wco))
        return p

    def move_xy(self, x, y, feed):
        self.send(f"G21 G90 G1 X{x:.3f} Y{y:.3f} F{feed:.0f}")

    def move_z(self, z, feed=1500):
        self.send(f"G21 G90 G1 Z{z:.3f} F{feed:.0f}")

    def probe_down(self, depth, feed):
        """G38.3 = probe toward, no alarm on miss. Returns (hit, z work)."""
        lines = self.send(f"G21 G91 G38.3 Z{-abs(depth):.3f} F{feed:.0f}")
        self.send("G90")
        for ln in lines:
            m = self.PRB_RE.search(ln)
            if m:
                return m.group(4) == "1", float(m.group(3)) - self.wco[2]
        self.wait_idle()
        return False, self.position()[2]

    def set_work_zero_xy(self, x, y):
        cur = self.position()
        self.send(f"G21 G10 L20 P1 X{cur[0] - x:.3f} Y{cur[1] - y:.3f}")

    def set_work_z(self, z):
        self.send(f"G21 G10 L20 P1 Z{z:.3f}")
        self.position()

    def jog(self, dx, dy, dz, feed):
        self.send(f"$J=G91 G21 X{dx:.3f} Y{dy:.3f} Z{dz:.3f} F{feed:.0f}")

    def home(self):
        self.send("$H", timeout=300)
        self.position()

    def unlock(self):
        self.send("$X")

    def go_to(self, x, y, safe_z):
        self.send(f"G21 G90 G0 Z{safe_z:.3f}")
        self.send(f"G21 G90 G0 X{x:.3f} Y{y:.3f}")
        self.wait_idle()


def detect_grbl_ports(baud=115200, log=print):
    """Try each free COM port for a GRBL reply. Returns [(port, banner)]."""
    found = []
    for dev, desc in list_serial_ports():
        try:
            t = SerialTransport(dev, baud)
        except PortBusyError:
            log(f"  {dev}: in use by another program")
            continue
        except Exception as e:
            log(f"  {dev}: {e}")
            continue
        try:
            t.write(b"\r\n?")
            end = time.time() + 1.5
            data = b""
            while time.time() < end:
                data += t.read()
                if b"<" in data or b"ok" in data or b"Grbl" in data:
                    break
            txt = data.decode(errors="ignore")
            if "<" in txt or "ok" in txt or "Grbl" in txt:
                st = re.search(r"<([A-Za-z]+)", txt)
                found.append((dev, desc, st.group(1) if st else "GRBL"))
                log(f"  {dev}: GRBL found ({desc})")
            else:
                log(f"  {dev}: no GRBL reply")
        finally:
            t.close()
    return found


class SimController:
    """Fake table: slats every 100 mm, a warped, slightly rotated sheet."""

    def __init__(self, log=print):
        self.log = log
        self.hub = None
        self.share = None
        self.name = "Simulator"
        self.state = "Idle"
        self.profile = dict(DEFAULT_CUSTOM_PROFILE)
        self.w = random.choice([1220, 1500, 2440])
        self.h = random.choice([610, 1000, 1220])
        self.cx = self.w / 2 + random.uniform(60, 400)
        self.cy = self.h / 2 + random.uniform(60, 250)
        self.angle = math.radians(random.uniform(-1.5, 1.5))
        self.thickness = random.choice([1.5, 3.0, 6.0])
        self.warp = random.uniform(0.5, 3.0)        # mm bulge in the middle
        self.slat_pitch, self.slat_width = 100.0, 4.0
        self.wz = 0.0                                # work Z offset
        self.speed = 0.0
        self.x, self.y = self._local_to_world(-self.w / 2 + 80, -self.h / 2 + 80)
        self.mz = self.thickness + self.warp + 8.0   # machine Z of torch tip
        log(f"[SIM] Sheet {self.w} x {self.h} x {self.thickness} mm, angle "
            f"{math.degrees(self.angle):+.2f} deg, warp {self.warp:.2f} mm")

    def _local_to_world(self, lx, ly):
        c, s = math.cos(self.angle), math.sin(self.angle)
        return self.cx + lx * c - ly * s, self.cy + lx * s + ly * c

    def _world_to_local(self, x, y):
        dx, dy = x - self.cx, y - self.cy
        c, s = math.cos(-self.angle), math.sin(-self.angle)
        return dx * c - dy * s, dx * s + dy * c

    def corners(self):
        hw, hh = self.w / 2, self.h / 2
        return [self._local_to_world(a, b) for a, b in
                [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]]

    def surface(self, x, y):
        """Machine Z of what is under (x, y), or None if nothing."""
        lx, ly = self._world_to_local(x, y)
        if abs(lx) <= self.w / 2 and abs(ly) <= self.h / 2:
            u, v = lx / self.w + 0.5, ly / self.h + 0.5
            return self.thickness + self.warp * math.sin(math.pi * u) * math.sin(math.pi * v)
        if (x % self.slat_pitch) < self.slat_width:
            return 0.0                               # slat top
        return None

    def close(self):
        pass

    def emergency_stop(self):
        pass

    def send(self, line, timeout=0):
        return []

    def wait_idle(self):
        pass

    def position(self):
        return (self.x, self.y, self.mz - self.wz)

    def last_position(self):
        return self.position()

    def supports_probe(self):
        return True

    def send_terminal(self, line):
        self.log(f"[SIM] >>> {line}")

    def move_xy(self, x, y, feed):
        if self.speed:
            time.sleep(self.speed)
        self.x, self.y = x, y

    def move_z(self, z, feed=1500):
        self.mz = z + self.wz

    def probe_down(self, depth, feed):
        if self.speed:
            time.sleep(self.speed)
        s = self.surface(self.x, self.y)
        target = self.mz - abs(depth)
        if s is not None and s >= target:
            self.mz = s + random.uniform(-0.03, 0.03)
            return True, self.mz - self.wz
        self.mz = target
        return False, self.mz - self.wz

    def set_work_zero_xy(self, x, y):
        self.log(f"[SIM] G10 L20: X0 Y0 would move to ({x:.2f}, {y:.2f})")

    def set_work_z(self, z):
        self.wz = self.mz - z

    def jog(self, dx, dy, dz, feed):
        self.x += dx
        self.y += dy
        self.mz += dz

    def unlock(self):
        pass

    def home(self):
        time.sleep(0.5)
        self.x, self.y, self.mz = 0.0, 0.0, 60.0

    def go_to(self, x, y, safe_z):
        self.move_z(safe_z)
        time.sleep(0.3)
        self.x, self.y = x, y


# ==========================================================================
# Probing logic
# ==========================================================================
class SheetFinder:
    def __init__(self, ctrl, settings: ProbeSettings, log=print,
                 on_point=None, stop_event=None):
        self.c = ctrl
        self.s = settings
        self.log = log
        self.on_point = on_point or (lambda x, y, kind: None)
        self.stop = stop_event or threading.Event()
        self.travel_z = None
        self.probe_count = 0

    def _check_stop(self):
        if self.stop.is_set():
            raise StopRequested()

    def probe_at(self, x, y):
        """Raise, move to (x, y), probe down, raise. Returns (hit, z)."""
        self._check_stop()
        self.c.move_z(self.travel_z)
        self.c.move_xy(x, y, self.s.travel_feed)
        hit, z = self.c.probe_down(self.s.probe_depth, self.s.probe_feed)
        self.c.move_z(self.travel_z)
        self.probe_count += 1
        return hit, z

    def is_sheet(self, x, y, ref_z):
        """True if the touch at (x, y) is on the sheet (not slats / air).
        Returns (on_sheet, z)."""
        hit, z = self.probe_at(x, y)
        on = hit and z > ref_z - self.s.edge_drop
        self.on_point(x, y, "sheet" if on else ("slat" if hit else "miss"))
        return on, z

    def find_edge(self, x0, y0, dx, dy, limit, ref_z):
        """Walk from (x0, y0) in direction (dx, dy) to the sheet edge."""
        last_hit, last_z, dist = 0.0, ref_z, 0.0
        while True:
            dist = min(dist + self.s.step, limit)
            on, z = self.is_sheet(x0 + dx * dist, y0 + dy * dist, last_z)
            if on:
                last_hit, last_z = dist, z
                if dist >= limit:
                    self.log(f"  No edge found within {limit:.0f} mm, using limit")
                    return x0 + dx * dist, y0 + dy * dist
            else:
                miss = dist
                break
        lo, hi = last_hit, miss
        while hi - lo > self.s.tolerance:
            mid = (lo + hi) / 2
            on, z = self.is_sheet(x0 + dx * mid, y0 + dy * mid, last_z)
            if on:
                lo, last_z = mid, z
            else:
                hi = mid
        edge = (lo + hi) / 2
        return x0 + dx * edge, y0 + dy * edge

    def run(self):
        s = self.s
        x0, y0, z0 = self.c.position()
        self.travel_z = z0
        self.log(f"Start at X{x0:.2f} Y{y0:.2f}, travel Z {z0:.2f}")

        hit, ref_z = self.probe_at(x0, y0)
        if not hit:
            raise RuntimeError("No metal under the start point. Jog the torch "
                               "over the sheet, lower it to ~5-10 mm, check the probe wiring.")
        self.on_point(x0, y0, "sheet")

        r = {}
        for key, dx, dy, lim, idx in [
                ("x_min", -1, 0, x0, 0), ("x_max", 1, 0, s.max_travel_x - x0, 0),
                ("y_min", 0, -1, y0, 1), ("y_max", 0, 1, s.max_travel_y - y0, 1)]:
            self.log(f"Finding {key.replace('_', ' ')} edge...")
            r[key] = self.find_edge(x0, y0, dx, dy, lim, ref_z)[idx]
            self.log(f"  {key} = {r[key]:.2f}")

        angle = 0.0
        if s.measure_skew:
            x2 = min(x0 + s.skew_offset, r["x_max"] - 20)
            if x2 - x0 > 50:
                self.log("Measuring skew on the -Y edge...")
                _, ye2 = self.find_edge(x2, y0, 0, -1, y0, ref_z)
                angle = math.atan2(ye2 - r["y_min"], x2 - x0)
                r["skew_points"] = [[x0, r["y_min"]], [x2, ye2]]
        r["angle_deg"] = math.degrees(angle)
        self.log(f"  Skew = {r['angle_deg']:+.3f} deg")

        # Exact rectangle from the four edge points + angle
        d = (math.cos(angle), math.sin(angle))      # along bottom edge
        e = (-math.sin(angle), math.cos(angle))     # along left edge
        B = (x0, r["y_min"])
        L = (r["x_min"], y0)
        t = (L[0] - B[0]) * d[0] + (L[1] - B[1]) * d[1]
        corner = (B[0] + t * d[0], B[1] + t * d[1])
        r["width"] = (r["x_max"] - L[0]) * d[0] + (y0 - L[1]) * d[1]
        r["length"] = (x0 - B[0]) * e[0] + (r["y_max"] - B[1]) * e[1]
        r["corner"] = list(corner)
        r["corners"] = sheet_corners(r)
        r["start"] = [x0, y0]
        r["surface_z"] = ref_z
        r["probes"] = self.probe_count

        self.c.move_z(self.travel_z)
        self.c.move_xy(x0, y0, s.travel_feed)
        return r

    # ---------- height map ----------
    def height_map(self, sheet, nx, ny, inset, switch_offset):
        """Probe an nx * ny grid inside the sheet. Returns a map in sheet
        coordinates (u along the bottom edge, v up the left edge, from the
        lower-left corner)."""
        x, y, z = self.c.position()
        self.travel_z = z
        a = math.radians(sheet["angle_deg"])
        cx, cy = sheet["corner"]
        W, L = sheet["width"], sheet["length"]
        us = [inset + i * (W - 2 * inset) / max(nx - 1, 1) for i in range(nx)]
        vs = [inset + j * (L - 2 * inset) / max(ny - 1, 1) for j in range(ny)]
        zs = []
        for j, v in enumerate(vs):
            row = []
            order = range(nx) if j % 2 == 0 else range(nx - 1, -1, -1)  # zig-zag
            vals = {}
            for i in order:
                u = us[i]
                px = cx + u * math.cos(a) - v * math.sin(a)
                py = cy + u * math.sin(a) + v * math.cos(a)
                hit, pz = self.probe_at(px, py)
                if not hit:
                    raise RuntimeError(f"No contact at X{px:.1f} Y{py:.1f}: "
                                       "lower the start Z or raise probe depth.")
                self.on_point(px, py, "sheet")
                vals[i] = pz + switch_offset
                self.log(f"  ({u:7.1f}, {v:7.1f})  Z {vals[i]:+.3f}")
            zs.append([vals[i] for i in range(nx)])
        self.c.move_z(self.travel_z)
        flat = [q for rr in zs for q in rr]
        return {"u": us, "v": vs, "z": zs, "min": min(flat), "max": max(flat),
                "flatness": max(flat) - min(flat), "angle_deg": sheet["angle_deg"],
                "corner": sheet["corner"]}


def sheet_corners(r):
    a = math.radians(r["angle_deg"])
    d = (math.cos(a), math.sin(a))
    e = (-math.sin(a), math.cos(a))
    c0 = r["corner"]
    W, L = r["width"], r["length"]
    c1 = (c0[0] + W * d[0], c0[1] + W * d[1])
    c2 = (c1[0] + L * e[0], c1[1] + L * e[1])
    c3 = (c0[0] + L * e[0], c0[1] + L * e[1])
    return [list(c0), list(c1), list(c2), list(c3)]


def interp_map(hmap, u, v):
    """Bilinear interpolation of the height map at sheet coords (u, v)."""
    us, vs, zs = hmap["u"], hmap["v"], hmap["z"]

    def locate(arr, t):
        if len(arr) == 1:
            return 0, 0, 0.0
        t = min(max(t, arr[0]), arr[-1])
        for k in range(len(arr) - 1):
            if t <= arr[k + 1]:
                return k, k + 1, (t - arr[k]) / (arr[k + 1] - arr[k])
        return len(arr) - 2, len(arr) - 1, 1.0

    i0, i1, fu = locate(us, u)
    j0, j1, fv = locate(vs, v)
    z00, z10 = zs[j0][i0], zs[j0][i1]
    z01, z11 = zs[j1][i0], zs[j1][i1]
    return (z00 * (1 - fu) * (1 - fv) + z10 * fu * (1 - fv) +
            z01 * (1 - fu) * fv + z11 * fu * fv)


# ==========================================================================
# G-code processor
# ==========================================================================
@dataclass
class GcodeOptions:
    ihs: bool = True              # touch off before every pierce
    use_map: bool = False         # height-map compensation
    rotate: bool = False          # rotate by sheet skew
    angle_deg: float = 0.0
    seg_len: float = 10.0         # mm, split cuts for smooth Z compensation
    use_chart_feed: bool = False


WORD_RE = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


def _clean(line):
    line = re.sub(r"\(.*?\)", "", line)
    return line.split(";")[0].strip().upper()


def process_gcode(text, t: TorchSettings, o: GcodeOptions, hmap=None):
    """Returns (output_text, stats dict). Input must be mm, absolute,
    torch on = M3/M4, torch off = M5, in sheet coordinates (X0 Y0 at the
    sheet's lower-left corner)."""
    if o.use_map and not hmap:
        raise ValueError("Height-map compensation is on, but no height map is loaded.")
    a = math.radians(o.angle_deg) if o.rotate else 0.0
    ca, sa = math.cos(a), math.sin(a)

    def rot(x, y):
        return x * ca - y * sa, x * sa + y * ca

    def f3(v):
        txt = f"{v:.3f}".rstrip("0").rstrip(".")
        return "0" if txt in ("-0", "") else txt

    pierce_ref = [0.0]

    def zcut(x, y, h):
        """Z for torch height h above the sheet at sheet coords (x, y)."""
        if not o.use_map:
            return h
        m = interp_map(hmap, x, y)
        return h + (m - pierce_ref[0] if o.ihs else m)

    out = [
        "(Processed by Plasma Sheet Finder)",
        f"({t.material} {t.thickness:g} mm, {t.amps:g} A, cut h {t.cut_height:g}, "
        f"pierce h {t.pierce_height:g}, delay {t.pierce_delay:g} s)",
        f"(IHS {'on' if o.ihs else 'off'}, height map {'on' if o.use_map else 'off'}, "
        f"rotation {math.degrees(a):+.3f} deg)",
        "G21 G90 G17 G94",
        "M5",
        f"G0 Z{f3(t.safe_z)}",
    ]
    x = y = 0.0
    mode = 0
    torch = False
    feed = None
    st = {"pierces": 0, "cut_mm": 0.0, "rapid_mm": 0.0, "lines_in": 0, "warnings": []}

    for n, raw in enumerate(text.splitlines(), 1):
        line = _clean(raw)
        if not line or line.startswith("%"):
            continue
        st["lines_in"] += 1
        words = WORD_RE.findall(line)
        gs = [float(v) for k, v in words if k == "G"]
        ms = [int(float(v)) for k, v in words if k == "M"]
        p = {}
        for k, v in words:
            if k not in "GMNOT":
                p[k] = float(v)
        for g in gs:
            if g in (0, 1, 2, 3):
                mode = int(g)
            elif g == 20:
                raise ValueError(f"Line {n}: inch mode (G20) – post your file in mm.")
            elif g == 91:
                raise ValueError(f"Line {n}: relative mode (G91) is not supported.")
        if "F" in p:
            feed = p["F"]
        cut_f = t.cut_feed if (o.use_chart_feed or not feed) else feed

        # --- torch on: IHS + pierce ---
        if any(m in (3, 4) for m in ms) and not torch:
            st["pierces"] += 1
            rx, ry = rot(x, y)
            s_word = f" S{f3(p['S'])}" if "S" in p else ""
            out.append(f"(--- pierce {st['pierces']} ---)")
            out.append(f"G0 X{f3(rx)} Y{f3(ry)}")
            if o.ihs:
                if o.use_map:
                    pierce_ref[0] = interp_map(hmap, x, y)
                out += ["G91",
                        f"G38.2 Z-{f3(t.ihs_depth)} F{f3(t.ihs_feed)}",
                        "G90",
                        f"G10 L20 P1 Z{f3(-t.switch_offset)}",
                        f"G0 Z{f3(t.pierce_height)}"]
            else:
                out.append(f"G0 Z{f3(zcut(x, y, t.pierce_height))}")
            out += [f"M3{s_word}",
                    f"G4 P{f3(t.pierce_delay)}",
                    f"G1 Z{f3(zcut(x, y, t.cut_height))} F{f3(t.plunge_feed)}"]
            torch = True

        # --- motion ---
        if "X" in p or "Y" in p:
            nx_, ny_ = p.get("X", x), p.get("Y", y)
            dist = math.hypot(nx_ - x, ny_ - y)
            if torch and mode == 1:
                segs = max(1, math.ceil(dist / o.seg_len)) if o.use_map else 1
                for k in range(1, segs + 1):
                    px = x + (nx_ - x) * k / segs
                    py = y + (ny_ - y) * k / segs
                    rx, ry = rot(px, py)
                    out.append(f"G1 X{f3(rx)} Y{f3(ry)} Z{f3(zcut(px, py, t.cut_height))} F{f3(cut_f)}")
                st["cut_mm"] += dist
            elif torch and mode in (2, 3):
                if "R" in p:
                    raise ValueError(f"Line {n}: R-format arcs not supported, use I/J.")
                i, j = p.get("I", 0.0), p.get("J", 0.0)
                ri, rj = rot(i, j)
                rx, ry = rot(nx_, ny_)
                out.append(f"G{mode} X{f3(rx)} Y{f3(ry)} I{f3(ri)} J{f3(rj)} "
                           f"Z{f3(zcut(nx_, ny_, t.cut_height))} F{f3(cut_f)}")
                r_ = math.hypot(i, j)
                a0 = math.atan2(-j, -i)
                a1 = math.atan2(ny_ - (y + j), nx_ - (x + i))
                sweep = (a1 - a0) if mode == 3 else (a0 - a1)
                sweep %= 2 * math.pi
                if sweep < 1e-9:
                    sweep = 2 * math.pi
                st["cut_mm"] += r_ * sweep
            else:
                if torch:
                    st["warnings"].append(f"Line {n}: rapid move while torch on.")
                rx, ry = rot(nx_, ny_)
                out.append(f"G0 X{f3(rx)} Y{f3(ry)}")
                st["rapid_mm"] += dist
            x, y = nx_, ny_

        if 4 in gs and "P" in p:
            out.append(f"G4 P{f3(p['P'])}")

        # --- torch off ---
        if 5 in ms and torch:
            out += ["M5", f"G0 Z{f3(t.safe_z)}"]
            torch = False
        if any(m in (2, 30) for m in ms):
            break

    if torch:
        st["warnings"].append("File ends with the torch still on; M5 added.")
    out += ["M5", f"G0 Z{f3(t.safe_z)}", "G0 X0 Y0", "M30"]
    st["est_time_min"] = (st["cut_mm"] / max(t.cut_feed, 1) +
                          st["rapid_mm"] / 8000 +
                          st["pierces"] * (t.pierce_delay + (2.0 if o.ihs else 0.5)) / 60)
    st["lines_out"] = len(out)
    return "\n".join(out) + "\n", st


# ==========================================================================
# GUI
# ==========================================================================
def heat_color(t):
    """0..1 -> blue..green..red"""
    t = min(max(t, 0.0), 1.0)
    if t < 0.5:
        k = t / 0.5
        r, g, b = 40, int(90 + 140 * k), int(220 - 120 * k)
    else:
        k = (t - 0.5) / 0.5
        r, g, b = int(40 + 200 * k), int(230 - 150 * k), int(100 - 60 * k)
    return f"#{r:02x}{g:02x}{b:02x}"



# ==========================================================================
# Tool-path preview
# ==========================================================================
def parse_toolpath(text, max_segs=200000):
    """Returns list of (x0, y0, x1, y1, kind, line_index) where kind is
    'rapid', 'cut' or 'move'. line_index counts sendable lines."""
    segs = []
    x = y = 0.0
    mode = 0
    torch = False
    li = -1
    for raw in text.splitlines():
        line = _clean(raw)
        if not line or line.startswith("%"):
            continue
        li += 1
        words = WORD_RE.findall(line)
        p = {}
        for k, v in words:
            if k == "G" and float(v) in (0, 1, 2, 3):
                mode = int(float(v))
            elif k == "M":
                mv = int(float(v))
                if mv in (3, 4):
                    torch = True
                elif mv == 5:
                    torch = False
            elif k not in "GMNOT":
                p[k] = float(v)
        if "G10" in line.replace(" ", "") or "G38" in line or "G28" in line or "G53" in line:
            continue
        if "X" in p or "Y" in p:
            nx_, ny_ = p.get("X", x), p.get("Y", y)
            kind = "rapid" if mode == 0 else ("cut" if torch else "move")
            if mode in (2, 3) and ("I" in p or "J" in p):
                cx, cy = x + p.get("I", 0.0), y + p.get("J", 0.0)
                r = math.hypot(x - cx, y - cy)
                a0 = math.atan2(y - cy, x - cx)
                a1 = math.atan2(ny_ - cy, nx_ - cx)
                sweep = (a1 - a0) if mode == 3 else (a0 - a1)
                sweep %= 2 * math.pi
                if sweep < 1e-9:
                    sweep = 2 * math.pi
                n = max(4, int(sweep * r / 3))
                px, py = x, y
                for k in range(1, n + 1):
                    a = a0 + (sweep if mode == 3 else -sweep) * k / n
                    qx, qy = cx + r * math.cos(a), cy + r * math.sin(a)
                    segs.append((px, py, qx, qy, kind, li))
                    px, py = qx, qy
            else:
                segs.append((x, y, nx_, ny_, kind, li))
            x, y = nx_, ny_
            if len(segs) > max_segs:
                break
    return segs


def sendable_lines(text, dry_run=False):
    """Clean lines for streaming (comments removed). Dry run removes M3/M4."""
    out = []
    for raw in text.splitlines():
        line = _clean(raw)
        if not line or line.startswith("%"):
            continue
        if dry_run and re.search(r"M0*[34](?!\d)", line):
            line = re.sub(r"M0*[34](?!\d)", "", line)
            line = re.sub(r"S[-+]?\d*\.?\d+", "", line).strip() or "(dry run: torch off)"
            if line.startswith("("):
                line = "G4 P0"
        out.append(line)
    return out


# ==========================================================================
# Built-in G-code sender (GRBL character-counting streaming)
# ==========================================================================
class Sender:
    RX_SIZE = 120          # GRBL RX buffer is 128; keep a little margin

    def __init__(self, ctrl, lines, log, on_progress, on_done):
        self.c = ctrl
        self.lines = lines
        self.log = log
        self.on_progress = on_progress
        self.on_done = on_done
        self.acked = 0
        self.sent = 0
        self.paused = False
        self.stop_flag = threading.Event()
        self.t0 = None
        self.error = None

    def start(self):
        self.t0 = time.time()
        threading.Thread(target=self._run, daemon=True).start()

    def pause(self):
        self.paused = True
        if getattr(self.c, "hub", None):
            self.c.hub.realtime(b"!")

    def resume(self):
        self.paused = False
        if getattr(self.c, "hub", None):
            self.c.hub.realtime(b"~")

    def stop(self):
        self.stop_flag.set()
        if getattr(self.c, "hub", None):
            self.c.emergency_stop()

    def _run(self):
        try:
            if isinstance(self.c, SimController):
                self._run_sim()
            else:
                self._run_grbl()
        except Exception as e:
            self.error = str(e)
            file_log(traceback.format_exc())
        finally:
            self.on_done(self)

    def _run_grbl(self):
        hub = self.c.hub
        q = queue.Queue()
        hub.owners["sender"] = q.put
        hub.events.append(q.put)
        hub.hold_clients()
        inflight = deque()
        total = len(self.lines)
        try:
            while self.acked < total:
                if self.stop_flag.is_set():
                    self.error = "Stopped by user"
                    return
                while (self.sent < total and not self.paused and
                       sum(inflight) + len(self.lines[self.sent]) + 1 <= self.RX_SIZE):
                    ln = self.lines[self.sent]
                    hub.send_line("sender", ln)
                    inflight.append(len(ln) + 1)
                    self.sent += 1
                try:
                    r = q.get(timeout=0.25)
                except queue.Empty:
                    if not hub.alive:
                        raise RuntimeError("Connection lost")
                    continue
                if r == "ok" or r.startswith("error"):
                    if inflight:
                        inflight.popleft()
                    self.acked += 1
                    self.on_progress(self)
                    if r.startswith("error"):
                        bad = self.lines[self.acked - 1]
                        hub.realtime(b"!")
                        self.paused = True
                        self.error = f"Line {self.acked}: '{bad}' -> {r}{grbl_error_text(r)}. Paused."
                        self.log(self.error)
                        while self.paused and not self.stop_flag.is_set():
                            time.sleep(0.2)
                        if self.stop_flag.is_set():
                            return
                        self.error = None
                elif r.startswith("ALARM") or r in ("RESET", "LOST"):
                    self.error = f"Job aborted: {r}"
                    return
                elif r.startswith("[MSG"):
                    self.log(f"Controller {r}")
            # wait for the machine to finish moving
            while not self.stop_flag.is_set():
                st = hub.request_status(1.0)
                if st.startswith("<Idle"):
                    break
                time.sleep(0.3)
        finally:
            hub.owners.pop("sender", None)
            if q.put in hub.events:
                hub.events.remove(q.put)
            hub.release_clients()

    def _run_sim(self):
        sim = self.c
        mode = 0
        for i, ln in enumerate(self.lines):
            while self.paused and not self.stop_flag.is_set():
                time.sleep(0.1)
            if self.stop_flag.is_set():
                self.error = "Stopped by user"
                return
            p = {}
            for k, v in WORD_RE.findall(ln):
                if k == "G" and float(v) in (0, 1, 2, 3):
                    mode = int(float(v))
                elif k not in "GMNOT":
                    p[k] = float(v)
            if ("X" in p or "Y" in p) and "G10" not in ln and "G38" not in ln:
                nx_, ny_ = p.get("X", sim.x), p.get("Y", sim.y)
                d = math.hypot(nx_ - sim.x, ny_ - sim.y)
                feed = p.get("F", getattr(self, "_sim_feed", 3000))
                self._sim_feed = feed
                speed = 12000 if mode == 0 else max(feed, 300)      # mm/min
                time.sleep(min(1.5, d / (speed / 60) / 6))          # 6x real time
                sim.x, sim.y = nx_, ny_
            elif "G4" in ln:
                time.sleep(min(float(p.get("P", 0)), 0.3))
            self.sent = self.acked = i + 1
            self.on_progress(self)


# ==========================================================================
# Auto-update from GitHub
# ==========================================================================
class Updater:
    def __init__(self, repo=GITHUB_REPO, branch=GITHUB_BRANCH, log=print):
        self.repo, self.branch, self.log = repo, branch, log

    def _get(self, url, binary=False, timeout=20):
        req = urllib.request.Request(url, headers={
            "User-Agent": f"PlasmaSheetFinder/{__version__}",
            "Cache-Control": "no-cache", "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        return data if binary else data.decode("utf-8", errors="replace")

    def check(self):
        """Returns info dict about the newest version, or None."""
        if FROZEN:
            rels = json.loads(self._get(
                f"https://api.github.com/repos/{self.repo}/releases?per_page=30"))
            best = None
            for r in rels:
                tag = r.get("tag_name", "")
                if r.get("draft") or r.get("prerelease") or not tag.startswith(RELEASE_TAG_PREFIX):
                    continue
                asset = next((a for a in r.get("assets", [])
                              if a.get("name", "").lower().endswith(".exe")), None)
                ver = tag[len(RELEASE_TAG_PREFIX):]
                if asset and (best is None or parse_ver(ver) > parse_ver(best["version"])):
                    best = {"version": ver, "kind": "exe",
                            "url": asset["browser_download_url"],
                            "notes": (r.get("body") or "")[:600]}
            return best
        url = (f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/"
               f"{GITHUB_FILE}?t={int(time.time())}")
        txt = self._get(url)
        m = re.search(r'^__version__\s*=\s*"([^"]+)"', txt, re.M)
        if not m:
            return None
        return {"version": m.group(1), "kind": "py", "text": txt, "notes": ""}

    @staticmethod
    def is_newer(info):
        return bool(info) and parse_ver(info["version"]) > parse_ver(__version__)

    def install(self, info):
        """Install the update and start the new version. Caller then exits."""
        if info["kind"] == "py":
            txt = info["text"]
            compile(txt, "plasma_sheet_finder.py", "exec")                  # refuse a broken download
            target = os.path.abspath(__file__)
            with open(target, encoding="utf-8", errors="ignore") as f:
                old = f.read()
            with open(target + ".bak", "w", encoding="utf-8") as f:
                f.write(old)
            tmp = target + ".new"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(txt)
            os.replace(tmp, target)
            subprocess.Popen([sys.executable] + sys.argv, creationflags=NO_WINDOW,
                             close_fds=True, cwd=os.getcwd())
            return
        # exe: download next to the running exe, swap it after we exit
        exe = sys.executable
        new = exe + ".new"
        data = self._get(info["url"], binary=True, timeout=120)
        if len(data) < 1_000_000 or data[:2] != b"MZ":
            raise RuntimeError("Downloaded file does not look like a program – update cancelled.")
        with open(new, "wb") as f:
            f.write(data)
        bat = os.path.join(tempfile.gettempdir(), "plasma_sheet_finder_update.bat")
        pid = os.getpid()
        with open(bat, "w") as f:
            f.write(f'''@echo off
:wait
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (timeout /t 1 /nobreak >nul & goto wait)
copy /y "{exe}" "{exe}.bak" >nul
move /y "{new}" "{exe}" >nul
start "" "{exe}"
del "%~f0"
''')
        subprocess.Popen(["cmd", "/c", bat], creationflags=NO_WINDOW, close_fds=True)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME}  v{__version__}")
        self.geometry("1300x840")
        self.minsize(1080, 680)
        self.ctrl = None
        self.probe = ProbeSettings()
        self.torch = TorchSettings()
        self.chart = [list(r) for r in DEFAULT_CUT_CHART]
        self.conn = {"mode": "sim", "port": "", "baud": "115200", "host": "192.168.0.1",
                     "tcp_port": "23", "reset": False, "keep_trying": True,
                     "share": False, "share_port": "2323", "share_lan": False,
                     "auto_update": True, "auto_connect": False,
                     "profile": "grbl", "custom_profile": dict(DEFAULT_CUSTOM_PROFILE)}
        self.points = []
        self.result = None
        self.hmap = None
        self.gcode_in = None
        self.gcode_path = None
        self.run_text = None
        self.run_name = ""
        self.run_segs = []
        self.sender = None
        self.sheet_top_z = None
        self.slat_z = None
        self.worker = None
        self.connecting = False
        self.retry_job = None
        self.update_info = None
        self.stop_event = threading.Event()
        self.msgs = queue.Queue()
        self.report_callback_exception = self._tk_error
        self._load_config()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.log(f"{APP_NAME} v{__version__}  –  log file: {LOG_PATH}")
        if serial is None and not FROZEN:
            threading.Thread(target=lambda: (ensure_pyserial(self.log),
                                             self.call(self._refresh_ports)), daemon=True).start()
        if self.conn.get("auto_update", True):
            self.after(2500, lambda: self._check_update(silent=True))
        if self.conn.get("auto_connect") and self.conn.get("mode") != "sim":
            self.after(800, self._connect)

    def _tk_error(self, exc, val, tb):
        file_log("".join(traceback.format_exception(exc, val, tb)))
        self.log(f"ERROR: {val}")

    # ------------------------------------------------------------ config
    def _load_config(self):
        for path in (CONFIG_PATH, OLD_CONFIG_PATH):
            try:
                with open(path) as f:
                    cfg = json.load(f)
            except Exception:
                continue
            for obj, key in [(self.probe, "probe"), (self.torch, "torch")]:
                for k, v in cfg.get(key, {}).items():
                    if hasattr(obj, k):
                        setattr(obj, k, v)
            if cfg.get("chart"):
                self.chart = cfg["chart"]
            self.conn.update(cfg.get("connection", {}))
            break

    def _save_config(self):
        try:
            self._read_vars()
        except (ValueError, AttributeError):
            pass
        try:
            self._read_conn_vars()
        except AttributeError:
            pass
        try:
            with open(CONFIG_PATH, "w") as f:
                json.dump({"version": __version__, "probe": asdict(self.probe),
                           "torch": asdict(self.torch), "chart": self.chart,
                           "connection": self.conn}, f, indent=2)
        except Exception as e:
            file_log(f"Could not save config: {e}")

    def _on_close(self):
        if self.sender and self.sender.acked < len(self.sender.lines):
            if not messagebox.askyesno("Job running", "A job is running. Stop it and quit?"):
                return
            self.sender.stop()
        self._save_config()
        if self.ctrl:
            try:
                self.ctrl.close()
            except Exception:
                pass
        self.destroy()

    # ------------------------------------------------------------ layout
    def _build(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Big.TButton", font=("Segoe UI", 11, "bold"), padding=6)
        style.configure("Horizontal.TProgressbar", background="#2e7d32", troughcolor="#d0d0d0",
                        thickness=14)
        left = ttk.Frame(self, padding=8)
        left.pack(side="left", fill="y")
        right = ttk.Frame(self, padding=(0, 8, 8, 8))
        right.pack(side="right", fill="both", expand=True)
        self._build_left(left)

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)
        tabs = [("tab_sheet", "  Sheet  ", self._build_sheet_tab),
                ("tab_torch", "  Torch height  ", self._build_torch_tab),
                ("tab_map", "  Height map  ", self._build_map_tab),
                ("tab_gc", "  G-code  ", self._build_gcode_tab),
                ("tab_run", "  ▶ Run  ", self._build_run_tab),
                ("tab_conn", "  Connection & updates  ", self._build_conn_tab)]
        for attr, text, builder in tabs:
            f = ttk.Frame(self.nb, padding=6)
            setattr(self, attr, f)
            self.nb.add(f, text=text)
        for attr, text, builder in tabs:
            builder(getattr(self, attr))

        self.log_txt = tk.Text(right, height=8, bg="#111", fg="#ddd",
                               font=("Consolas", 9))
        self.log_txt.pack(fill="x", pady=(6, 0))

    def _entry_grid(self, parent, obj, items, store, width=9):
        for i, (k, label) in enumerate(items):
            ttk.Label(parent, text=label).grid(row=i, column=0, sticky="w", pady=1)
            v = tk.StringVar(value=str(getattr(obj, k)))
            ttk.Entry(parent, textvariable=v, width=width).grid(row=i, column=1, sticky="e")
            store[k] = v
        return len(items)

    def _build_left(self, left):
        con = ttk.LabelFrame(left, text="Machine", padding=6)
        con.pack(fill="x", pady=4)
        self.conn_lbl = ttk.Label(con, text="Not connected", foreground="#c62828",
                                  font=("Segoe UI", 10, "bold"), wraplength=210)
        self.conn_lbl.pack(anchor="w")
        self.con_btn = ttk.Button(con, text="Connect", style="Big.TButton",
                                  command=self._toggle_connect)
        self.con_btn.pack(fill="x", pady=(4, 2))
        ttk.Button(con, text="Unlock ($X)", command=self._unlock).pack(fill="x")
        ttk.Label(con, text="Port, sharing, updates:\nConnection & updates tab",
                  foreground="#888").pack(anchor="w", pady=(4, 0))

        pos = ttk.LabelFrame(left, text="Position (work)", padding=6)
        pos.pack(fill="x", pady=4)
        self.pos_lbl = ttk.Label(pos, text="X  -\nY  -\nZ  -", font=("Consolas", 13))
        self.pos_lbl.pack(anchor="w")
        self.state_lbl = ttk.Label(pos, text="", font=("Consolas", 10))
        self.state_lbl.pack(anchor="w")

        jog = ttk.LabelFrame(left, text="Jog", padding=6)
        jog.pack(fill="x", pady=4)
        self.jog_step = tk.StringVar(value="10")
        b = lambda t, dx, dy, dz, r, c: ttk.Button(
            jog, text=t, width=5, command=lambda: self._jog(dx, dy, dz)).grid(row=r, column=c, padx=1, pady=1)
        b("Y+", 0, 1, 0, 0, 1)
        b("X-", -1, 0, 0, 1, 0)
        b("X+", 1, 0, 0, 1, 2)
        b("Y-", 0, -1, 0, 2, 1)
        b("Z+", 0, 0, 1, 0, 3)
        b("Z-", 0, 0, -1, 2, 3)
        ttk.Label(jog, text="Step mm").grid(row=3, column=0, columnspan=2, sticky="w")
        ttk.Combobox(jog, textvariable=self.jog_step, width=6,
                     values=["0.1", "1", "5", "10", "50", "100"]).grid(row=3, column=2, columnspan=2)
        ttk.Label(jog, text="Arrow keys / PgUp PgDn jog\nwhen the window has focus",
                  foreground="#888").grid(row=4, column=0, columnspan=4, sticky="w")
        for key, d in [("<Left>", (-1, 0, 0)), ("<Right>", (1, 0, 0)), ("<Up>", (0, 1, 0)),
                       ("<Down>", (0, -1, 0)), ("<Prior>", (0, 0, 1)), ("<Next>", (0, 0, -1))]:
            self.bind(key, lambda e, d=d: self._key_jog(e, *d))

        home = ttk.LabelFrame(left, text="Home", padding=6)
        home.pack(fill="x", pady=4)
        ttk.Button(home, text="⌂  Home machine ($H)", command=self._home).pack(fill="x")
        ttk.Button(home, text="Go to X0 Y0 (work zero)", command=self._go_zero).pack(fill="x", pady=2)
        ttk.Button(home, text="Go to sheet corner", command=self._go_corner).pack(fill="x")

        stop = tk.Button(left, text="STOP", bg="#c62828", fg="white",
                         font=("Arial", 14, "bold"), command=self._stop)
        stop.pack(fill="x", pady=(10, 4), ipady=6)
        self.bind("<Escape>", lambda e: self._stop())
        ttk.Label(left, text="Esc = STOP", foreground="#888").pack()
    # ---------- Sheet tab ----------
    def _build_sheet_tab(self, tab):
        side = ttk.Frame(tab)
        side.pack(side="left", fill="y")
        main = ttk.Frame(tab)
        main.pack(side="right", fill="both", expand=True, padx=(8, 0))

        st = ttk.LabelFrame(side, text="Edge-probe settings", padding=6)
        st.pack(fill="x")
        self.pvars = {}
        n = self._entry_grid(st, self.probe, [
            ("step", "Coarse step (mm)"), ("tolerance", "Edge tolerance (mm)"),
            ("probe_depth", "Probe depth (mm)"), ("probe_feed", "Probe feed"),
            ("travel_feed", "Travel feed"), ("edge_drop", "Slat drop (mm)"),
            ("max_travel_x", "Table X (mm)"), ("max_travel_y", "Table Y (mm)"),
            ("skew_offset", "Skew probe gap (mm)")], self.pvars)
        self.skew_var = tk.BooleanVar(value=self.probe.measure_skew)
        ttk.Checkbutton(st, text="Measure skew", variable=self.skew_var).grid(
            row=n, column=0, columnspan=2, sticky="w")

        act = ttk.LabelFrame(side, text="Actions", padding=6)
        act.pack(fill="x", pady=6)
        self.find_btn = ttk.Button(act, text="▶  Find sheet", command=self._start_find)
        self.find_btn.pack(fill="x")
        ttk.Button(act, text="Frame sheet (trace outline)", command=self._frame).pack(fill="x", pady=2)
        ttk.Button(act, text="Set X0 Y0 at sheet corner", command=self._set_zero).pack(fill="x", pady=2)
        ttk.Button(act, text="Save result (JSON)", command=self._save_result).pack(fill="x")

        self.res_lbl = ttk.Label(main, text="No sheet measured yet.\nJog over the sheet near "
                                 "the lower-left corner, ~5–10 mm above it, then press Find sheet.",
                                 font=("Consolas", 11), justify="left")
        self.res_lbl.pack(anchor="w")
        self.canvas = tk.Canvas(main, bg="#1e1e1e", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=6)
        self.canvas.bind("<Configure>", lambda e: self._draw())

    # ---------- Torch tab ----------
    def _build_torch_tab(self, tab):
        top = ttk.Frame(tab)
        top.pack(fill="x")
        hs = ttk.LabelFrame(top, text="Torch heights & motion", padding=6)
        hs.pack(side="left", fill="y")
        self.tvars = {}
        self._entry_grid(hs, self.torch, [
            ("pierce_height", "Pierce height (mm)"), ("cut_height", "Cut height (mm)"),
            ("pierce_delay", "Pierce delay (s)"), ("cut_feed", "Cut feed (mm/min)"),
            ("safe_z", "Safe travel Z (mm)"), ("plunge_feed", "Pierce→cut feed"),
            ("switch_offset", "Switch offset (mm)"), ("ihs_depth", "IHS max depth (mm)"),
            ("ihs_feed", "IHS probe feed")], self.tvars)

        info = ttk.LabelFrame(top, text="Current material", padding=6)
        info.pack(side="left", fill="y", padx=6)
        self._entry_grid(info, self.torch, [
            ("material", "Material"), ("thickness", "Thickness (mm)"), ("amps", "Amps"),
            ("kerf", "Kerf (mm)"), ("arc_voltage", "Arc voltage (THC)")], self.tvars, width=12)
        ttk.Label(info, text="Switch offset: how far a floating\nhead travels before "
                  "its switch trips.\nUse 0 for ohmic sensing.",
                  foreground="#888").grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        ms = ttk.LabelFrame(top, text="Measure", padding=6)
        ms.pack(side="left", fill="both", expand=True)
        ttk.Button(ms, text="Touch off Z0 here (sheet surface)",
                   command=lambda: self._run_job(self._job_touch_off)).pack(fill="x")
        ttk.Button(ms, text="Probe sheet top here",
                   command=lambda: self._run_job(lambda: self._job_probe_here("top"))).pack(fill="x", pady=2)
        ttk.Button(ms, text="Probe slat / table here",
                   command=lambda: self._run_job(lambda: self._job_probe_here("slat"))).pack(fill="x")
        self.meas_lbl = ttk.Label(ms, text="Sheet top: –\nSlat top:  –\nThickness: –",
                                  font=("Consolas", 11), justify="left")
        self.meas_lbl.pack(anchor="w", pady=6)
        ttk.Button(ms, text="Pick cut-chart row for this thickness",
                   command=self._suggest_from_thickness).pack(fill="x")

        ch = ttk.LabelFrame(tab, text="Cut chart (double-click a cell to edit) – generic "
                            "starting values, replace with your torch manual's chart",
                            padding=6)
        ch.pack(fill="both", expand=True, pady=(6, 0))
        heads = ["Material", "Thick", "Amps", "Cut h", "Pierce h", "Delay s",
                 "Feed", "Kerf", "Volts"]
        self.tree = ttk.Treeview(ch, columns=CUT_CHART_COLUMNS, show="headings", height=8)
        for c, h in zip(CUT_CHART_COLUMNS, heads):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=110 if c == "material" else 70, anchor="center")
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(ch, orient="vertical", command=self.tree.yview)
        sb.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", self._edit_cell)
        self.tree.bind("<Return>", lambda e: self._apply_chart_row())
        btns = ttk.Frame(ch)
        btns.pack(side="left", fill="y", padx=(6, 0))
        ttk.Button(btns, text="Use selected ▶", command=self._apply_chart_row).pack(fill="x")
        ttk.Button(btns, text="Add row", command=self._add_row).pack(fill="x", pady=2)
        ttk.Button(btns, text="Delete row", command=self._del_row).pack(fill="x")
        ttk.Button(btns, text="Reset defaults", command=self._reset_chart).pack(fill="x", pady=2)
        ttk.Button(btns, text="Export chart…", command=self._export_chart).pack(fill="x")
        ttk.Button(btns, text="Import chart…", command=self._import_chart).pack(fill="x", pady=2)
        self._fill_tree()

    # ---------- Height map tab ----------
    def _build_map_tab(self, tab):
        side = ttk.Frame(tab)
        side.pack(side="left", fill="y")
        main = ttk.Frame(tab)
        main.pack(side="right", fill="both", expand=True, padx=(8, 0))
        g = ttk.LabelFrame(side, text="Grid", padding=6)
        g.pack(fill="x")
        self.map_nx = tk.StringVar(value="6")
        self.map_ny = tk.StringVar(value="4")
        self.map_inset = tk.StringVar(value="25")
        for i, (lbl, var) in enumerate([("Points along X", self.map_nx),
                                        ("Points along Y", self.map_ny),
                                        ("Edge inset (mm)", self.map_inset)]):
            ttk.Label(g, text=lbl).grid(row=i, column=0, sticky="w")
            ttk.Entry(g, textvariable=var, width=7).grid(row=i, column=1)
        a = ttk.LabelFrame(side, text="Actions", padding=6)
        a.pack(fill="x", pady=6)
        ttk.Button(a, text="▶  Probe height map", command=self._start_map).pack(fill="x")
        ttk.Button(a, text="Save map…", command=self._save_map).pack(fill="x", pady=2)
        ttk.Button(a, text="Load map…", command=self._load_map).pack(fill="x")
        ttk.Label(side, text="Find the sheet first.\nTouch off Z0 on the sheet\n"
                  "first too, so map values\nare heights above Z0.",
                  foreground="#888", justify="left").pack(anchor="w", pady=6)
        self.map_lbl = ttk.Label(main, text="No height map yet.", font=("Consolas", 11),
                                 justify="left")
        self.map_lbl.pack(anchor="w")
        self.map_canvas = tk.Canvas(main, bg="#1e1e1e", highlightthickness=0)
        self.map_canvas.pack(fill="both", expand=True, pady=6)
        self.map_canvas.bind("<Configure>", lambda e: self._draw_map())

    # ---------- G-code tab ----------
    def _build_gcode_tab(self, tab):
        side = ttk.Frame(tab)
        side.pack(side="left", fill="y")
        main = ttk.Frame(tab)
        main.pack(side="right", fill="both", expand=True, padx=(8, 0))
        f = ttk.LabelFrame(side, text="Input", padding=6)
        f.pack(fill="x")
        ttk.Button(f, text="Load G-code…", command=self._load_gcode).pack(fill="x")
        self.gc_file_lbl = ttk.Label(f, text="(none)", foreground="#888", wraplength=200)
        self.gc_file_lbl.pack(anchor="w", pady=2)
        o = ttk.LabelFrame(side, text="Add to the program", padding=6)
        o.pack(fill="x", pady=6)
        self.opt_ihs = tk.BooleanVar(value=True)
        self.opt_map = tk.BooleanVar(value=False)
        self.opt_rot = tk.BooleanVar(value=False)
        self.opt_feed = tk.BooleanVar(value=False)
        ttk.Checkbutton(o, text="IHS touch-off before each pierce", variable=self.opt_ihs).pack(anchor="w")
        ttk.Checkbutton(o, text="Height-map Z compensation", variable=self.opt_map).pack(anchor="w")
        ttk.Checkbutton(o, text="Rotate to sheet skew", variable=self.opt_rot).pack(anchor="w")
        ttk.Checkbutton(o, text="Use cut-chart feed rate", variable=self.opt_feed).pack(anchor="w")
        r = ttk.Frame(o)
        r.pack(fill="x", pady=(4, 0))
        ttk.Label(r, text="Segment length (mm)").pack(side="left")
        self.opt_seg = tk.StringVar(value="10")
        ttk.Entry(r, textvariable=self.opt_seg, width=6).pack(side="right")
        ttk.Button(side, text="Process & save…", command=self._process_gcode).pack(fill="x")
        ttk.Button(side, text="▶  Send to Run tab", command=self._run_use_processed).pack(fill="x", pady=2)
        ttk.Label(side, text="Input: mm, absolute (G90),\nM3 = torch on, M5 = off,\n"
                  "X0 Y0 = sheet lower-left.\nI/J arcs (no R).\n\nRun the result from the\n"
                  "▶ Run tab (or your own\nsender) after you set\nX0 Y0 at the corner.",
                  foreground="#888", justify="left").pack(anchor="w", pady=8)
        self.gc_stats = ttk.Label(main, text="", font=("Consolas", 11), justify="left")
        self.gc_stats.pack(anchor="w")
        self.gc_txt = tk.Text(main, bg="#161616", fg="#9fe39f", font=("Consolas", 9), wrap="none")
        self.gc_txt.pack(fill="both", expand=True, pady=6)

    # ---------- Run tab (built-in sender) ----------
    def _build_run_tab(self, tab):
        side = ttk.Frame(tab)
        side.pack(side="left", fill="y")
        main = ttk.Frame(tab)
        main.pack(side="right", fill="both", expand=True, padx=(8, 0))
        f = ttk.LabelFrame(side, text="Program", padding=6)
        f.pack(fill="x")
        ttk.Button(f, text="Load G-code…", command=self._run_load).pack(fill="x")
        ttk.Button(f, text="Use processed file (G-code tab)",
                   command=self._run_use_processed).pack(fill="x", pady=2)
        self.run_file_lbl = ttk.Label(f, text="(none)", foreground="#888", wraplength=210)
        self.run_file_lbl.pack(anchor="w")
        self.dry_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Dry run (torch never fires)",
                        variable=self.dry_var).pack(anchor="w", pady=(4, 0))

        c = ttk.LabelFrame(side, text="Control", padding=6)
        c.pack(fill="x", pady=6)
        self.run_btn = ttk.Button(c, text="▶  Start", style="Big.TButton", command=self._run_start)
        self.run_btn.pack(fill="x")
        self.pause_btn = ttk.Button(c, text="❚❚  Pause", command=self._run_pause)
        self.pause_btn.pack(fill="x", pady=2)
        ttk.Button(c, text="■  Stop job", command=self._run_stop).pack(fill="x")

        fo = ttk.LabelFrame(side, text="Feed override", padding=6)
        fo.pack(fill="x")
        row = ttk.Frame(fo)
        row.pack(fill="x")
        for txt, b in [("−10%", b"\x92"), ("100%", b"\x90"), ("+10%", b"\x91")]:
            ttk.Button(row, text=txt, width=6,
                       command=lambda b=b: self._realtime(b)).pack(side="left", expand=True, fill="x")
        self.ov_lbl = ttk.Label(fo, text="Feed 100%", font=("Consolas", 10))
        self.ov_lbl.pack(anchor="w", pady=(4, 0))

        ttk.Label(side, text="Runs the cut file from this\nprogram – your other plasma\n"
                  "software does not need the\nCOM port while this runs.\n\n"
                  "Check X0 Y0 and Z before\nstarting a real cut.",
                  foreground="#888", justify="left").pack(anchor="w", pady=8)

        self.run_stats = ttk.Label(main, text="Load a G-code file to run it here.",
                                   font=("Consolas", 11), justify="left")
        self.run_stats.pack(anchor="w")
        self.run_prog = ttk.Progressbar(main, maximum=1000)
        self.run_prog.pack(fill="x", pady=4)
        self.run_canvas = tk.Canvas(main, bg="#1e1e1e", highlightthickness=0)
        self.run_canvas.pack(fill="both", expand=True)
        self.run_canvas.bind("<Configure>", lambda e: self._draw_run())

    # ---------- Connection tab ----------
    def _build_conn_tab(self, tab):
        cfg = self.conn
        col1 = ttk.Frame(tab)
        col1.pack(side="left", fill="y")
        col2 = ttk.Frame(tab)
        col2.pack(side="left", fill="both", expand=True, padx=(10, 0))

        m = ttk.LabelFrame(col1, text="How to connect", padding=8)
        m.pack(fill="x")
        self.mode_var = tk.StringVar(value=cfg["mode"])
        for val, txt in [("serial", "USB / COM port"),
                         ("network", "Network (FluidNC / grblHAL WiFi or Ethernet)"),
                         ("sim", "Simulator (no machine)")]:
            ttk.Radiobutton(m, text=txt, value=val, variable=self.mode_var).pack(anchor="w")

        ct = ttk.LabelFrame(col1, text="Controller type", padding=8)
        ct.pack(fill="x", pady=(0, 6))
        self.profile_var = tk.StringVar(
            value=dict(PROFILE_LABELS).get(cfg.get("profile", "grbl")))
        self._profile_key = {lbl: key for key, lbl in PROFILE_LABELS}
        pcb = ttk.Combobox(ct, textvariable=self.profile_var, state="readonly",
                           width=26, values=[lbl for _, lbl in PROFILE_LABELS])
        pcb.pack(side="left")
        pcb.bind("<<ComboboxSelected>>", lambda e: self._profile_changed())
        ttk.Button(ct, text="Edit custom…", command=self._edit_custom_profile).pack(side="left", padx=6)

        s = ttk.LabelFrame(col1, text="COM port", padding=8)
        s.pack(fill="x", pady=6)
        self.port_var = tk.StringVar(value=cfg["port"])
        self.port_cb = ttk.Combobox(s, textvariable=self.port_var, width=34)
        self.port_cb.grid(row=0, column=0, columnspan=3, sticky="ew")
        ttk.Button(s, text="Refresh", command=self._refresh_ports).grid(row=1, column=0, sticky="ew", pady=2)
        ttk.Button(s, text="Find controller", command=self._detect).grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Button(s, text="Release port", command=self._release).grid(row=1, column=2, sticky="ew", pady=2)
        ttk.Label(s, text="Baud").grid(row=2, column=0, sticky="w")
        self.baud_var = tk.StringVar(value=cfg["baud"])
        ttk.Combobox(s, textvariable=self.baud_var, width=10,
                     values=["115200", "250000", "230400", "57600", "38400", "9600"]
                     ).grid(row=2, column=1, sticky="w")
        self.reset_var = tk.BooleanVar(value=cfg["reset"])
        self.keep_var = tk.BooleanVar(value=cfg["keep_trying"])
        self.autocon_var = tk.BooleanVar(value=cfg["auto_connect"])
        ttk.Checkbutton(s, text="Reset controller on connect", variable=self.reset_var
                        ).grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(s, text="Port busy? Keep trying until it is free (take turns)",
                        variable=self.keep_var).grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(s, text="Connect when the program starts", variable=self.autocon_var
                        ).grid(row=5, column=0, columnspan=3, sticky="w")
        ttk.Label(s, text="You can also type the port, e.g. COM7.\nNot listed? Check the USB "
                  "cable and Device\nManager > Ports (COM & LPT).",
                  foreground="#888").grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))

        n = ttk.LabelFrame(col1, text="Network controller", padding=8)
        n.pack(fill="x")
        self.host_var = tk.StringVar(value=cfg["host"])
        self.tport_var = tk.StringVar(value=cfg["tcp_port"])
        ttk.Label(n, text="IP address").grid(row=0, column=0, sticky="w")
        ttk.Entry(n, textvariable=self.host_var, width=18).grid(row=0, column=1)
        ttk.Label(n, text="Port").grid(row=1, column=0, sticky="w")
        ttk.Entry(n, textvariable=self.tport_var, width=8).grid(row=1, column=1, sticky="w")
        ttk.Label(n, text="FluidNC/grblHAL take a network connection\nwhile USB is used by "
                  "another program.", foreground="#888").grid(row=2, column=0, columnspan=2, sticky="w")

        sh = ttk.LabelFrame(col2, text="Share the machine with another program", padding=8)
        sh.pack(fill="x")
        self.share_var = tk.BooleanVar(value=cfg["share"])
        self.share_port_var = tk.StringVar(value=cfg["share_port"])
        self.share_lan_var = tk.BooleanVar(value=cfg["share_lan"])
        ttk.Checkbutton(sh, text="Share on TCP port", variable=self.share_var).grid(row=0, column=0, sticky="w")
        ttk.Entry(sh, textvariable=self.share_port_var, width=7).grid(row=0, column=1, sticky="w")
        ttk.Checkbutton(sh, text="Allow other computers on the network",
                        variable=self.share_lan_var).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(sh, justify="left", foreground="#888", text=(
            "Only one program can open a COM port. Ways to use both:\n"
            " 1. Run the cut from the ▶ Run tab here – no other program needed.\n"
            " 2. Share: this program holds the port; a program that can connect to\n"
            "    GRBL over TCP/telnet connects to 127.0.0.1 : this port instead.\n"
            "    While this program probes, the other program's commands wait.\n"
            " 3. Take turns: press 'Release port', connect the other program,\n"
            "    disconnect it when done – with 'Keep trying' this program\n"
            "    reconnects by itself.")).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))

        u = ttk.LabelFrame(col2, text="Updates", padding=8)
        u.pack(fill="x", pady=6)
        self.ver_lbl = ttk.Label(u, text=f"This version: {__version__}"
                                 f"{'  (exe)' if FROZEN else ''}", font=("Segoe UI", 10, "bold"))
        self.ver_lbl.grid(row=0, column=0, columnspan=3, sticky="w")
        self.upd_lbl = ttk.Label(u, text="", foreground="#888", wraplength=430)
        self.upd_lbl.grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Button(u, text="Check for updates", command=lambda: self._check_update(False)
                   ).grid(row=2, column=0, sticky="ew", pady=4)
        self.upd_btn = ttk.Button(u, text="Install update", command=self._install_update,
                                  state="disabled")
        self.upd_btn.grid(row=2, column=1, sticky="ew", padx=4)
        ttk.Button(u, text="Open on GitHub", command=lambda: webbrowser.open(
            f"https://github.com/{GITHUB_REPO}")).grid(row=2, column=2, sticky="ew")
        self.autoupd_var = tk.BooleanVar(value=cfg["auto_update"])
        ttk.Checkbutton(u, text="Check for updates when the program starts",
                        variable=self.autoupd_var).grid(row=3, column=0, columnspan=3, sticky="w")

        term = ttk.LabelFrame(col2, text="Raw terminal (debug / identify an unknown controller)",
                              padding=8)
        term.pack(fill="both", expand=True, pady=6)
        self.term_txt = tk.Text(term, height=8, bg="#0c0c0c", fg="#9fe39f",
                                font=("Consolas", 9), wrap="word")
        self.term_txt.pack(fill="both", expand=True)
        trow = ttk.Frame(term)
        trow.pack(fill="x", pady=(4, 0))
        self.term_in = ttk.Entry(trow)
        self.term_in.pack(side="left", fill="x", expand=True)
        self.term_in.bind("<Return>", lambda e: self._term_send())
        ttk.Button(trow, text="Send", command=self._term_send).pack(side="left", padx=4)
        ttk.Button(trow, text="Identify", command=self._identify).pack(side="left")
        ttk.Label(term, foreground="#888", justify="left",
                  text="Type a line and press Send (e.g. ? for status, $$ for GRBL settings, "
                       "$I for build info). 'Identify' asks the board what it is. Every byte "
                       "the controller sends shows here — handy when a board will not connect.").pack(
            anchor="w", pady=(4, 0))

        lg = ttk.LabelFrame(col2, text="Help", padding=8)
        lg.pack(fill="x")
        ttk.Button(lg, text="Open log / settings folder", command=self._open_app_dir).pack(anchor="w")
        ttk.Label(lg, foreground="#888", text=f"{APP_DIR}").pack(anchor="w")
        self._refresh_ports()

    # ------------------------------------------------------------ helpers
    def log(self, msg):
        file_log(msg)
        self.msgs.put(("log", msg))

    def call(self, fn):
        self.msgs.put(("call", fn))

    def _is_sim(self):
        return isinstance(self.ctrl, SimController) or (
            self.ctrl is None and self.mode_var.get() == "sim")

    def _read_conn_vars(self):
        self.conn.update({
            "mode": self.mode_var.get(), "port": port_from_label(self.port_var.get()),
            "baud": self.baud_var.get().strip(), "host": self.host_var.get().strip(),
            "tcp_port": self.tport_var.get().strip(), "reset": self.reset_var.get(),
            "keep_trying": self.keep_var.get(), "share": self.share_var.get(),
            "share_port": self.share_port_var.get().strip(), "share_lan": self.share_lan_var.get(),
            "auto_update": self.autoupd_var.get(), "auto_connect": self.autocon_var.get(),
            "profile": self._profile_key.get(self.profile_var.get(), "grbl")})

    def _current_profile(self):
        return get_profile(self.conn.get("profile", "grbl"), self.conn.get("custom_profile"))

    def _profile_changed(self):
        key = self._profile_key.get(self.profile_var.get(), "grbl")
        self.conn["profile"] = key
        prof = self._current_profile()
        self.baud_var.set(str(prof.get("baud", 115200)))
        if key == "custom":
            self._edit_custom_profile()
        else:
            self.log(f"Controller type: {prof['name']} (baud {prof['baud']})")

    def _edit_custom_profile(self):
        cp = dict(DEFAULT_CUSTOM_PROFILE)
        cp.update(self.conn.get("custom_profile") or {})
        win = tk.Toplevel(self)
        win.title("Custom controller profile")
        win.transient(self)
        win.grab_set()
        fields = [("name", "Name"), ("baud", "Baud rate"), ("status_char", "Status request char"),
                  ("ok_token", "OK reply token"), ("error_prefix", "Error reply prefix"),
                  ("welcome_contains", "Banner contains"), ("init_lines", "Init lines (comma sep)")]
        vars_ = {}
        for i, (k, lbl) in enumerate(fields):
            ttk.Label(win, text=lbl).grid(row=i, column=0, sticky="w", padx=8, pady=3)
            val = ",".join(cp["init_lines"]) if k == "init_lines" else cp[k]
            v = tk.StringVar(value=str(val))
            ttk.Entry(win, textvariable=v, width=30).grid(row=i, column=1, padx=8, pady=3)
            vars_[k] = v
        probe_v = tk.BooleanVar(value=cp.get("supports_probe", True))
        ttk.Checkbutton(win, text="Controller supports G38 touch-probing",
                        variable=probe_v).grid(row=len(fields), column=0, columnspan=2, sticky="w", padx=8)
        ttk.Label(win, foreground="#888", wraplength=340, justify="left",
                  text="For a controller that speaks a GRBL-like text protocol over serial. "
                       "If it is a closed USB controller (MyPlasm, FlashCut, a USB-stick loader), "
                       "this will not drive it — use the G-code tab to export files for its own "
                       "software instead.").grid(row=len(fields) + 1, column=0, columnspan=2,
                                                 padx=8, pady=6)

        def save():
            try:
                cp2 = dict(DEFAULT_CUSTOM_PROFILE)
                cp2.update({
                    "name": vars_["name"].get().strip() or "Custom",
                    "baud": int(float(vars_["baud"].get())),
                    "status_char": (vars_["status_char"].get() or "?")[:1],
                    "ok_token": vars_["ok_token"].get().strip() or "ok",
                    "error_prefix": vars_["error_prefix"].get().strip() or "error",
                    "welcome_contains": vars_["welcome_contains"].get().strip(),
                    "init_lines": [s.strip() for s in vars_["init_lines"].get().split(",") if s.strip()],
                    "supports_probe": probe_v.get()})
            except ValueError:
                messagebox.showerror("Profile", "Baud must be a number.")
                return
            self.conn["custom_profile"] = cp2
            self.conn["profile"] = "custom"
            self.profile_var.set(dict(PROFILE_LABELS)["custom"])
            self.baud_var.set(str(cp2["baud"]))
            self.log(f"Saved custom controller profile '{cp2['name']}'.")
            win.destroy()
        ttk.Button(win, text="Save", command=save).grid(row=len(fields) + 2, column=0,
                                                         columnspan=2, pady=8)

    def _term_write(self, text, tag=None):
        self.term_txt.insert("end", text + "\n")
        self.term_txt.see("end")

    def _term_send(self):
        if not self.ctrl:
            self._term_write("(not connected)")
            return
        line = self.term_in.get().strip()
        if not line:
            return
        self.term_in.delete(0, "end")
        self._term_write(">>> " + line)
        try:
            if len(line) == 1 and line in "?!~":
                self.ctrl.hub.realtime(line.encode())
            else:
                self.ctrl.send_terminal(line)
        except Exception as e:
            self._term_write(f"(error: {e})")

    def _identify(self):
        if not self.ctrl:
            self._term_write("(connect first)")
            return
        self._term_write(">>> identify: ? , $I , $$")
        for cmd in ("?", "$I", "$$"):
            try:
                if cmd == "?":
                    self.ctrl.hub.realtime(b"?")
                else:
                    self.ctrl.send_terminal(cmd)
                time.sleep(0.2)
            except Exception as e:
                self._term_write(f"(error: {e})")

    def _refresh_ports(self):
        ports = list_serial_ports()
        labels = [port_label(d, desc) for d, desc in ports]
        self.port_cb["values"] = labels
        cur = port_from_label(self.port_var.get())
        if cur:
            match = [l for l in labels if port_from_label(l) == cur]
            if match:
                self.port_var.set(match[0])
        elif labels:
            self.port_var.set(labels[0])
        if serial is None:
            self.log("No COM port list yet: pyserial is not installed (installing…).")
        elif not ports:
            self.log("No COM ports found. Plug in the USB cable, then press Refresh.")
        else:
            self.log("COM ports: " + ", ".join(labels))

    def _detect(self):
        if self.ctrl and not self._is_sim():
            messagebox.showinfo("Connected", "Disconnect first.")
            return
        baud = self.baud_var.get()

        def job():
            self.log("Looking for a GRBL-type controller on every free COM port…")
            found = detect_grbl_ports(int(baud), self.log)
            if found:
                dev, desc, st = found[0]
                self.call(lambda: (self.port_var.set(port_label(dev, desc)),
                                   self.mode_var.set("serial")))
                self.log(f"Using {dev} ({desc}) – press Connect.")
            else:
                self.log("No free port answered like GRBL. If your plasma software has it "
                         "open, close it there or use Keep trying.")
        self._run_job(job, need_ctrl=False)

    def _toggle_connect(self):
        if self.ctrl or self.retry_job:
            self._disconnect()
        else:
            self._connect()

    def _set_conn_label(self, text, color):
        self.conn_lbl.config(text=text, foreground=color)

    def _connect(self):
        if self.connecting or self.ctrl:
            return
        self._read_conn_vars()
        cfg = dict(self.conn)
        self.connecting = True
        self.con_btn.config(text="Cancel")
        self._set_conn_label("Connecting…", "#b26a00")

        prof = get_profile(cfg.get("profile", "grbl"), cfg.get("custom_profile"))

        def job():
            try:
                if cfg["mode"] == "sim":
                    ctrl = SimController(log=self.log)
                    ctrl.speed = 0.01
                elif cfg["mode"] == "network":
                    ctrl = GrblController(TcpTransport(cfg["host"], cfg["tcp_port"]),
                                          log=self.log, profile=prof)
                else:
                    if not cfg["port"]:
                        raise RuntimeError("Pick a COM port on the Connection & updates tab.")
                    ctrl = GrblController(SerialTransport(cfg["port"], cfg["baud"], cfg["reset"]),
                                          log=self.log, profile=prof)
                if cfg["share"] and ctrl.hub:
                    try:
                        ctrl.share = TcpShare(ctrl.hub, cfg["share_port"], cfg["share_lan"], self.log)
                    except OSError as e:
                        self.log(f"Could not share on port {cfg['share_port']}: {e}")
                if ctrl.hub:
                    ctrl.hub.events.append(lambda ev: ev == "LOST" and self.call(self._on_lost))
                    ctrl.hub.taps.append(lambda ln: self.call(lambda: self._term_write(ln)))
                self.call(lambda: self._connected(ctrl))
            except PortBusyError as e:
                self.call(lambda: self._busy_port(str(e), cfg))
            except Exception as e:
                msg = str(e)
                file_log(traceback.format_exc())
                self.call(lambda: self._connect_failed(msg))
        threading.Thread(target=job, daemon=True).start()

    def _connected(self, ctrl):
        self.connecting = False
        if self.retry_job is None and self.con_btn.cget("text") != "Cancel":
            ctrl.close()          # cancelled meanwhile
            return
        self.retry_job = None
        self.ctrl = ctrl
        self.con_btn.config(text="Disconnect")
        self._set_conn_label(f"Connected: {ctrl.name}", "#2e7d32")
        self.log(f"Connected to {ctrl.name}")
        self.points.clear()
        self._draw()

    def _busy_port(self, msg, cfg):
        self.connecting = False
        if cfg["keep_trying"] and self.con_btn.cget("text") == "Cancel":
            self._set_conn_label(f"Waiting for {cfg['port']} to be free…", "#b26a00")
            if not self.retry_job:
                self.log(msg)
                self.log("Will connect as soon as the other program lets go of the port.")
            self.retry_job = self.after(3000, self._retry)
        else:
            self._connect_failed(msg)

    def _retry(self):
        if self.retry_job:
            self._connect()

    def _connect_failed(self, msg):
        self.connecting = False
        self.retry_job = None
        self.con_btn.config(text="Connect")
        self._set_conn_label("Not connected", "#c62828")
        self.log(f"Connect failed: {msg}")
        messagebox.showerror("Connect failed", msg)

    def _on_lost(self):
        if self.ctrl:
            self.log("Connection lost.")
            self._disconnect(quiet=True)
            if self.conn.get("keep_trying") and self.conn.get("mode") == "serial":
                self.log("Trying to reconnect…")
                self._connect()

    def _disconnect(self, quiet=False):
        if self.retry_job:
            try:
                self.after_cancel(self.retry_job)
            except Exception:
                pass
        self.retry_job = None
        if self.sender and self.sender.acked < len(self.sender.lines):
            self.sender.stop()
        if self.ctrl:
            try:
                self.ctrl.close()
            except Exception:
                pass
        self.ctrl = None
        self.connecting = False
        self.con_btn.config(text="Connect")
        self._set_conn_label("Not connected", "#c62828")
        if not quiet:
            self.log("Disconnected – the port is free for other programs.")

    def _release(self):
        keep = self.keep_var.get()
        self._disconnect()
        if keep:
            self.log("Port released. Connect your other program now. When it disconnects, "
                     "press Connect here (or tick 'Keep trying' and press Connect – it waits).")

    def _unlock(self):
        if not self.ctrl:
            return
        self._run_job(lambda: (self.ctrl.unlock(), self.log("Unlocked ($X)")))

    def _realtime(self, b):
        if self.ctrl and getattr(self.ctrl, "hub", None):
            self.ctrl.hub.realtime(b)

    def _key_jog(self, ev, dx, dy, dz):
        if isinstance(ev.widget, (tk.Entry, ttk.Entry, tk.Text, ttk.Combobox, ttk.Treeview)):
            return
        self._jog(dx, dy, dz)

    def _jog(self, dx, dy, dz):
        if not self.ctrl or self._busy() or self._job_running():
            return
        hub = getattr(self.ctrl, "hub", None)
        if hub and hub.client_busy():
            self.log("The other program is using the machine – jog blocked.")
            return
        try:
            st = float(self.jog_step.get())
            self.ctrl.jog(dx * st, dy * st, dz * st, 3000)
        except Exception as e:
            self.log(f"Jog error: {e}")
        self._draw()

    def _busy(self):
        return self.worker is not None and self.worker.is_alive()

    def _job_running(self):
        return self.sender is not None and self.sender.acked < len(self.sender.lines) \
            and not self.sender.stop_flag.is_set() and self.sender.error is None

    def _read_vars(self):
        for k, v in self.pvars.items():
            setattr(self.probe, k, float(v.get()))
        self.probe.measure_skew = self.skew_var.get()
        for k, v in self.tvars.items():
            setattr(self.torch, k, v.get().strip() if k == "material" else float(v.get()))

    def _write_torch_vars(self):
        for k, v in self.tvars.items():
            v.set(str(getattr(self.torch, k)))

    def _run_job(self, fn, need_ctrl=True):
        """Run fn in a worker thread with stop support. Other programs sharing
        the connection wait while it runs."""
        if need_ctrl and not self.ctrl:
            messagebox.showwarning("Not connected", "Connect first (left panel).")
            return False
        if self._busy() or self._job_running():
            self.log("Busy – wait or press STOP.")
            return False
        hub = getattr(self.ctrl, "hub", None) if need_ctrl else None
        if hub and hub.client_busy():
            messagebox.showwarning("Machine in use", "The other program connected through the "
                                   "share is sending commands. Wait until it is idle.")
            return False
        try:
            self._read_vars()
        except ValueError:
            messagebox.showerror("Settings", "All number fields must be numbers.")
            return False
        self.stop_event.clear()

        def wrap():
            if hub:
                hub.hold_clients()
            try:
                fn()
            except StopRequested:
                self.log("Stopped by user")
            except Exception as e:
                file_log(traceback.format_exc())
                self.log(f"ERROR: {e}")
            finally:
                if hub:
                    hub.release_clients()
                self.call(self._draw)

        self.worker = threading.Thread(target=wrap, daemon=True)
        self.worker.start()
        return True

    def _require_probe(self):
        if self.ctrl and not self.ctrl.supports_probe():
            messagebox.showwarning(
                "Probing not available",
                "The selected controller type is marked as not supporting G38 touch-probing, "
                "so edge finding, Z touch-off and height mapping can't run. Use the G-code tab "
                "to prepare cut files for this controller's own software instead.")
            return False
        return True

    def _confirm_real(self, what):
        if not self._require_probe():
            return False
        if self._is_sim():
            return True
        return messagebox.askokcancel(
            "Check before moving",
            f"{what}\n\n• Plasma will NOT fire\n"
            "• Probe / ohmic input is connected\n"
            "• Torch is at a safe height, path is clear\n\nContinue?")

    def _open_app_dir(self):
        try:
            if IS_WIN:
                os.startfile(APP_DIR)
            else:
                webbrowser.open("file://" + APP_DIR)
        except Exception as e:
            self.log(str(e))

    # ------------------------------------------------------------ updates
    def _check_update(self, silent=False):
        def job():
            try:
                info = Updater(log=self.log).check()
            except Exception as e:
                msg = f"Update check failed: {e}"
                self.call(lambda: self.upd_lbl.config(text=msg))
                if not silent:
                    self.log(msg)
                return
            self.call(lambda: self._update_checked(info, silent))
        threading.Thread(target=job, daemon=True).start()
        if not silent:
            self.upd_lbl.config(text="Checking…")

    def _update_checked(self, info, silent):
        if Updater.is_newer(info):
            self.update_info = info
            self.upd_lbl.config(text=f"Version {info['version']} is available.")
            self.upd_btn.config(state="normal")
            self.log(f"Update available: v{info['version']} (you have v{__version__})")
            if messagebox.askyesno("Update available",
                                   f"{APP_NAME} {info['version']} is available "
                                   f"(you have {__version__}).\n\n"
                                   f"{info.get('notes') or ''}\n\nInstall it now? "
                                   "The program restarts."):
                self._install_update()
        else:
            when = time.strftime("%H:%M")
            self.upd_lbl.config(text=f"You have the newest version (checked {when}).")
            if not silent:
                self.log("No update – you have the newest version.")

    def _install_update(self):
        if not self.update_info:
            return
        if self._job_running() or self._busy():
            messagebox.showwarning("Busy", "Wait until the machine is finished.")
            return
        self.upd_lbl.config(text="Downloading…")
        info = self.update_info

        def job():
            try:
                Updater(log=self.log).install(info)
            except Exception as e:
                msg = f"Update failed: {e}"
                file_log(traceback.format_exc())
                self.call(lambda: (self.upd_lbl.config(text=msg), self.log(msg)))
                return
            self.log(f"Installed v{info['version']} – restarting…")
            self.call(self._restart_quit)
        threading.Thread(target=job, daemon=True).start()

    def _restart_quit(self):
        self._save_config()
        if self.ctrl:
            try:
                self.ctrl.close()
            except Exception:
                pass
        self.destroy()
        os._exit(0)

    # ------------------------------------------------------------ run tab
    def _run_set_program(self, text, name):
        self.run_text = text
        self.run_name = name
        self.run_segs = parse_toolpath(text)
        n = len(sendable_lines(text))
        pierces = len(re.findall(r"^\s*M0*[34](?!\d)", text, re.M | re.I))
        self.run_file_lbl.config(text=f"{name}\n{n} lines, {pierces} pierces")
        self.run_stats.config(text=f"Ready: {name}")
        self.run_prog["value"] = 0
        self._draw_run()

    def _run_load(self):
        p = filedialog.askopenfilename(filetypes=[("G-code", "*.nc *.gcode *.ngc *.tap *.txt *.cnc"),
                                                  ("All", "*.*")])
        if p:
            with open(p, errors="ignore") as f:
                self._run_set_program(f.read(), os.path.basename(p))

    def _run_use_processed(self):
        txt = getattr(self, "processed_text", None)
        if not txt:
            messagebox.showinfo("Nothing processed", "Process a file on the G-code tab first.")
            return
        self._run_set_program(txt, getattr(self, "processed_name", "processed.nc"))

    def _run_start(self):
        if not self.run_text:
            messagebox.showinfo("No program", "Load a G-code file first.")
            return
        if not self.ctrl:
            messagebox.showwarning("Not connected", "Connect first (left panel).")
            return
        if self._busy() or self._job_running():
            return
        hub = getattr(self.ctrl, "hub", None)
        if hub and hub.client_busy():
            messagebox.showwarning("Machine in use", "The other program is sending commands.")
            return
        if hub and hub.state.startswith("Alarm"):
            messagebox.showwarning("Alarm", "The machine is in ALARM. Home it or press Unlock ($X).")
            return
        dry = self.dry_var.get()
        if not self._is_sim() and not messagebox.askokcancel(
                "Start job", f"Run {self.run_name}{' (DRY RUN – torch off)' if dry else ''}?\n\n"
                "• X0 Y0 set at the sheet corner\n• Torch height / IHS checked\n"
                "• Eye/ear protection on, fire safety ready\n• Hand near the STOP button (Esc)"):
            return
        lines = sendable_lines(self.run_text, dry_run=dry)
        self.sender = Sender(self.ctrl, lines, self.log,
                             on_progress=lambda s: None,
                             on_done=lambda s: self.call(lambda: self._run_done(s)))
        self.sender.start()
        self.pause_btn.config(text="❚❚  Pause")
        self.log(f"Job started: {self.run_name} ({len(lines)} lines){' – DRY RUN' if dry else ''}")
        self.nb.select(self.tab_run)

    def _run_pause(self):
        s = self.sender
        if not s or s.acked >= len(s.lines):
            return
        if s.paused:
            s.resume()
            self.pause_btn.config(text="❚❚  Pause")
            self.log("Resumed")
        else:
            s.pause()
            self.pause_btn.config(text="▶  Resume")
            self.log("Paused (feed hold)")

    def _run_stop(self):
        if self.sender:
            self.sender.stop()
            self.log("Job stopped. Torch off (soft reset). Unlock ($X) or home before moving.")

    def _run_done(self, s):
        dt = time.time() - (s.t0 or time.time())
        if s.error:
            self.log(f"Job ended: {s.error}")
            self.run_stats.config(text=f"Ended: {s.error}")
        else:
            self.log(f"Job finished in {dt / 60:.1f} min")
            self.run_stats.config(text=f"Finished {self.run_name} in {dt / 60:.1f} min")
        self.pause_btn.config(text="❚❚  Pause")
        self._draw_run()

    def _update_run_stats(self):
        s = self.sender
        if not s or not s.lines:
            return
        frac = s.acked / len(s.lines)
        self.run_prog["value"] = frac * 1000
        if self._job_running():
            dt = time.time() - s.t0
            eta = dt / frac - dt if frac > 0.01 else 0
            self.run_stats.config(text=(
                f"{'PAUSED  ' if s.paused else 'Running '}{self.run_name}   "
                f"line {s.acked}/{len(s.lines)}  ({frac * 100:.1f}%)\n"
                f"Elapsed {dt / 60:5.1f} min   Remaining ~{eta / 60:5.1f} min"))
        st = getattr(getattr(self.ctrl, "hub", None), "status", "")
        m = re.search(r"Ov:(\d+),(\d+),(\d+)", st or "")
        if m:
            self.ov_lbl.config(text=f"Feed {m.group(1)}%   Rapid {m.group(2)}%")

    def _draw_run(self):
        cv = self.run_canvas
        cv.delete("all")
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 20 or not self.run_segs:
            if W > 20:
                cv.create_text(W / 2, H / 2, text="No program loaded", fill="#666")
            return
        xs = [v for s in self.run_segs for v in (s[0], s[2])]
        ys = [v for s in self.run_segs for v in (s[1], s[3])]
        x0, x1, y0, y1 = min(xs + [0]), max(xs), min(ys + [0]), max(ys)
        pad = 25
        sc = min((W - 2 * pad) / max(x1 - x0, 1), (H - 2 * pad) / max(y1 - y0, 1))
        P = lambda x, y: (pad + (x - x0) * sc, H - pad - (y - y0) * sc)
        done = self.sender.acked if self.sender else 0
        step = max(1, len(self.run_segs) // 40000)
        for s in self.run_segs[::step]:
            a, b, c, d, kind, li = s
            if kind == "rapid":
                cv.create_line(*P(a, b), *P(c, d), fill="#444", dash=(2, 3))
            else:
                col = ("#555" if li < done else "#ff9800") if kind == "cut" else "#3c6"
                if kind == "cut" and li >= done:
                    col = "#ff9800"
                cv.create_line(*P(a, b), *P(c, d), fill=col, width=2 if kind == "cut" else 1)
        ox, oy = P(0, 0)
        cv.create_line(ox, oy, ox + 30, oy, fill="#f44", width=2, arrow="last")
        cv.create_line(ox, oy, ox, oy - 30, fill="#4f4", width=2, arrow="last")
        if self.ctrl:
            try:
                x, y, _ = self.ctrl.last_position()
                px, py = P(x, y)
                cv.create_oval(px - 6, py - 6, px + 6, py + 6, outline="#f0f", width=2)
            except Exception:
                pass
        cv.create_text(W - 8, 8, anchor="ne", fill="#888",
                       text=f"{x1 - x0:.0f} x {y1 - y0:.0f} mm   orange = to cut, grey = done, "
                            "dashed = rapid")

    def _finder(self):
        return SheetFinder(self.ctrl, self.probe, log=self.log,
                           on_point=lambda x, y, k: self.msgs.put(("pt", (x, y, k))),
                           stop_event=self.stop_event)

    # ------------------------------------------------------------ sheet
    def _start_find(self):
        if not self._confirm_real("Find the sheet edges by probing."):
            return
        self.points.clear()
        self.result = None

        def job():
            t0 = time.time()
            res = self._finder().run()
            res["time_s"] = round(time.time() - t0, 1)
            self.call(lambda: self._set_result(res))
        self._run_job(job)

    def _set_result(self, r):
        self.result = r
        self.res_lbl.config(text=(
            f"Width:  {r['width']:8.1f} mm      Corner  X {r['corner'][0]:.1f}  Y {r['corner'][1]:.1f}\n"
            f"Length: {r['length']:8.1f} mm      Skew    {r['angle_deg']:+.3f}°\n"
            f"Probes: {r['probes']}   Time: {r.get('time_s', 0)} s   Surface Z {r['surface_z']:+.2f}"))
        self.log(f"DONE  {r['width']:.1f} x {r['length']:.1f} mm, skew {r['angle_deg']:+.3f}°")
        self.opt_rot.set(abs(r["angle_deg"]) > 0.05)
        self._draw()

    def _home(self):
        if not self._confirm_real("Run the homing cycle ($H). The machine moves to its "
                                  "home switches. Make sure the path is clear."):
            return

        def job():
            self.log("Homing...")
            self.ctrl.home()
            self.log("Homed")
        self._run_job(job)

    def _go_zero(self):
        if not self._confirm_real("Lift to safe Z and rapid to work X0 Y0."):
            return

        def job():
            self.ctrl.go_to(0.0, 0.0, self.torch.safe_z)
            self.log(f"At X0 Y0 (Z{self.torch.safe_z})")
        self._run_job(job)

    def _go_corner(self):
        if not self.result:
            messagebox.showinfo("No result", "Find the sheet first.")
            return
        if not self._confirm_real("Lift to safe Z and rapid to the sheet corner."):
            return
        cx, cy = self.result["corner"]

        def job():
            self.ctrl.go_to(cx, cy, self.torch.safe_z)
            self.log(f"At sheet corner X{cx:.2f} Y{cy:.2f}")
        self._run_job(job)

    def _stop(self):
        self.stop_event.set()
        if self.sender and self._job_running():
            self.sender.stop()
        if self.ctrl and not self._is_sim():
            self.ctrl.emergency_stop()
            self.log("STOP: feed hold + soft reset sent (torch off). Unlock ($X) or home before moving.")

    def _set_zero(self):
        if not (self.ctrl and self.result):
            messagebox.showinfo("No result", "Find the sheet first.")
            return
        r = self.result
        try:
            self.ctrl.set_work_zero_xy(*r["corner"])
            self.log(f"X0 Y0 set at sheet corner ({r['corner'][0]:.2f}, {r['corner'][1]:.2f})")
            if abs(r["angle_deg"]) > 0.05:
                self.log(f"Sheet skew {r['angle_deg']:+.3f}° – tick 'Rotate to sheet skew' "
                         "on the G-code tab.")
        except Exception as e:
            self.log(f"Error: {e}")

    def _frame(self):
        if not self.result:
            messagebox.showinfo("No result", "Find the sheet first.")
            return
        if not self._confirm_real("Trace the sheet outline at the current Z (no firing)."):
            return
        corners = self.result["corners"]

        def job():
            for c in corners + [corners[0]]:
                if self.stop_event.is_set():
                    raise StopRequested()
                self.ctrl.move_xy(c[0], c[1], self.probe.travel_feed)
                self.ctrl.wait_idle()
                time.sleep(0.3 if isinstance(self.ctrl, SimController) else 0)
                self.call(self._draw)
            self.log("Frame done")
        self._run_job(job)

    def _save_result(self):
        if not self.result:
            return
        path = filedialog.asksaveasfilename(defaultextension=".json",
                                            filetypes=[("JSON", "*.json")])
        if path:
            with open(path, "w") as f:
                json.dump({"sheet": self.result, "probe_settings": asdict(self.probe),
                           "torch": asdict(self.torch), "height_map": self.hmap}, f, indent=2)
            self.log(f"Saved {path}")

    # ------------------------------------------------------------ torch
    def _job_touch_off(self):
        c, t = self.ctrl, self.torch
        x, y, z = c.position()
        hit, zt = c.probe_down(t.ihs_depth, t.ihs_feed)
        if not hit:
            raise RuntimeError("No contact – lower the torch or raise IHS max depth.")
        c.set_work_z(-t.switch_offset)
        c.move_z(t.safe_z)
        self.log(f"Z0 set at sheet surface (switch offset {t.switch_offset} mm). "
                 f"Torch raised to Z{t.safe_z}.")

    def _job_probe_here(self, kind):
        c, t = self.ctrl, self.torch
        x, y, z = c.position()
        hit, zt = c.probe_down(t.ihs_depth, t.ihs_feed)
        c.move_z(z)
        if not hit:
            raise RuntimeError("No contact.")
        surf = zt + t.switch_offset
        if kind == "top":
            self.sheet_top_z = surf
        else:
            self.slat_z = surf
        self.log(f"{'Sheet top' if kind == 'top' else 'Slat top'} at X{x:.1f} Y{y:.1f}: Z {surf:+.3f}")
        self.call(self._update_meas)

    def _update_meas(self):
        f = lambda v: "–" if v is None else f"{v:+.3f}"
        th = "–"
        if self.sheet_top_z is not None and self.slat_z is not None:
            th = f"{self.sheet_top_z - self.slat_z:.2f} mm"
        self.meas_lbl.config(text=f"Sheet top: {f(self.sheet_top_z)}\n"
                                  f"Slat top:  {f(self.slat_z)}\nThickness: {th}")

    def _suggest_from_thickness(self):
        if self.sheet_top_z is None or self.slat_z is None:
            try:
                th = float(self.tvars["thickness"].get())
            except ValueError:
                return
        else:
            th = self.sheet_top_z - self.slat_z
        mat = self.tvars["material"].get().strip().lower()
        rows = [r for r in self.chart if str(r[0]).lower() == mat] or self.chart
        best = min(rows, key=lambda r: abs(float(r[1]) - th))
        idx = self.chart.index(best)
        iid = self.tree.get_children()[idx]
        self.tree.selection_set(iid)
        self.tree.see(iid)
        self._apply_chart_row()
        self.log(f"Measured {th:.2f} mm -> using chart row {best[0]} {best[1]} mm")

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        for r in self.chart:
            self.tree.insert("", "end", values=r)

    def _apply_chart_row(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        for k, v in zip(CUT_CHART_COLUMNS, self.chart[idx]):
            setattr(self.torch, k, v if k == "material" else float(v))
        self._write_torch_vars()
        self.log(f"Using {self.torch.material} {self.torch.thickness:g} mm: "
                 f"cut h {self.torch.cut_height}, pierce h {self.torch.pierce_height}, "
                 f"delay {self.torch.pierce_delay} s, feed {self.torch.cut_feed:g}")

    def _edit_cell(self, ev):
        iid = self.tree.identify_row(ev.y)
        col = self.tree.identify_column(ev.x)
        if not iid or not col:
            return
        ci = int(col[1:]) - 1
        x, y, w, h = self.tree.bbox(iid, col)
        val = self.tree.item(iid, "values")[ci]
        e = ttk.Entry(self.tree)
        e.insert(0, val)
        e.select_range(0, "end")
        e.place(x=x, y=y, width=w, height=h)
        e.focus()

        def done(_=None):
            new = e.get().strip()
            e.destroy()
            idx = self.tree.index(iid)
            if ci > 0:
                try:
                    new = float(new)
                except ValueError:
                    return
            self.chart[idx][ci] = new
            self._fill_tree()
        e.bind("<Return>", done)
        e.bind("<FocusOut>", done)
        e.bind("<Escape>", lambda _: e.destroy())

    def _add_row(self):
        self.chart.append(["New material", 3.0, 45, 1.5, 3.8, 0.2, 3000, 1.5, 125])
        self._fill_tree()

    def _del_row(self):
        sel = self.tree.selection()
        if sel:
            del self.chart[self.tree.index(sel[0])]
            self._fill_tree()

    def _reset_chart(self):
        if messagebox.askyesno("Reset", "Replace the cut chart with the default values?"):
            self.chart = [list(r) for r in DEFAULT_CUT_CHART]
            self._fill_tree()

    def _export_chart(self):
        p = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if p:
            with open(p, "w") as f:
                f.write(",".join(CUT_CHART_COLUMNS) + "\n")
                for r in self.chart:
                    f.write(",".join(str(v) for v in r) + "\n")
            self.log(f"Cut chart saved to {p}")

    def _import_chart(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if not p:
            return
        rows = []
        with open(p) as f:
            for ln in f.read().splitlines()[1:]:
                parts = [s.strip() for s in ln.split(",")]
                if len(parts) >= 9:
                    rows.append([parts[0]] + [float(v) for v in parts[1:9]])
        if rows:
            self.chart = rows
            self._fill_tree()
            self.log(f"Imported {len(rows)} chart rows")

    # ------------------------------------------------------------ height map
    def _start_map(self):
        if not self.result:
            messagebox.showinfo("No sheet", "Find the sheet first (Sheet tab).")
            return
        try:
            nx, ny = int(self.map_nx.get()), int(self.map_ny.get())
            inset = float(self.map_inset.get())
        except ValueError:
            return
        if nx < 1 or ny < 1 or nx * ny > 400:
            messagebox.showerror("Grid", "Use 1–400 points in total.")
            return
        if not self._confirm_real(f"Probe a {nx} × {ny} height map over the sheet."):
            return
        self.points.clear()

        def job():
            self.log(f"Height map {nx} × {ny}...")
            m = self._finder().height_map(self.result, nx, ny, inset, self.torch.switch_offset)
            self.call(lambda: self._set_map(m))
        self._run_job(job)

    def _set_map(self, m):
        self.hmap = m
        self.opt_map.set(True)
        self.map_lbl.config(text=(
            f"Grid {len(m['u'])} × {len(m['v'])}   Min Z {m['min']:+.3f}   "
            f"Max Z {m['max']:+.3f}\nFlatness (max − min): {m['flatness']:.3f} mm" +
            ("   ⚠ more than your cut height – use compensation or IHS"
             if m["flatness"] > self.torch.cut_height else "")))
        self.log(f"Height map done, flatness {m['flatness']:.2f} mm")
        self._draw_map()

    def _save_map(self):
        if not self.hmap:
            return
        p = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if p:
            with open(p, "w") as f:
                json.dump(self.hmap, f, indent=2)
            self.log(f"Map saved {p}")

    def _load_map(self):
        p = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if p:
            with open(p) as f:
                m = json.load(f)
            if "height_map" in m:
                m = m["height_map"]
            self._set_map(m)

    def _draw_map(self):
        cv = self.map_canvas
        cv.delete("all")
        m = self.hmap
        W, H = cv.winfo_width(), cv.winfo_height()
        if not m or W < 20:
            return
        us, vs, zs = m["u"], m["v"], m["z"]
        Wm = (us[-1] + us[0]) if len(us) > 1 else 100
        Lm = (vs[-1] + vs[0]) if len(vs) > 1 else 100
        pad = 40
        sc = min((W - 2 * pad - 60) / Wm, (H - 2 * pad) / Lm)
        P = lambda u, v: (pad + u * sc, H - pad - v * sc)
        lo, hi = m["min"], m["max"]
        span = max(hi - lo, 1e-6)
        res = 28
        for a in range(res):
            for b in range(res):
                u0, u1 = Wm * a / res, Wm * (a + 1) / res
                v0, v1 = Lm * b / res, Lm * (b + 1) / res
                z = interp_map(m, (u0 + u1) / 2, (v0 + v1) / 2)
                cv.create_rectangle(*P(u0, v0), *P(u1, v1),
                                    fill=heat_color((z - lo) / span), outline="")
        cv.create_rectangle(*P(0, 0), *P(Wm, Lm), outline="#ddd")
        for j, v in enumerate(vs):
            for i, u in enumerate(us):
                px, py = P(u, v)
                cv.create_oval(px - 3, py - 3, px + 3, py + 3, fill="#000", outline="#fff")
                if sc * min(Wm / max(len(us), 1), Lm / max(len(vs), 1)) > 45:
                    cv.create_text(px, py - 10, text=f"{zs[j][i]:+.2f}", fill="#000",
                                   font=("Consolas", 9, "bold"))
        # legend
        lx = W - pad - 30
        for k in range(100):
            y0 = H - pad - (H - 2 * pad) * k / 100
            cv.create_rectangle(lx, y0, lx + 16, y0 - (H - 2 * pad) / 100 - 1,
                                fill=heat_color(k / 100), outline="")
        cv.create_text(lx + 8, pad - 12, text=f"{hi:+.2f}", fill="#ddd")
        cv.create_text(lx + 8, H - pad + 12, text=f"{lo:+.2f}", fill="#ddd")
        cv.create_text(pad, pad - 18, anchor="w", fill="#aaa",
                       text="Sheet seen from above, X0 Y0 at lower-left (sheet coordinates)")

    # ------------------------------------------------------------ G-code
    def _load_gcode(self):
        p = filedialog.askopenfilename(filetypes=[("G-code", "*.nc *.gcode *.ngc *.tap *.txt *.cnc"),
                                                  ("All", "*.*")])
        if not p:
            return
        with open(p, errors="ignore") as f:
            self.gcode_in = f.read()
        self.gcode_path = p
        self.gc_file_lbl.config(text=f"{os.path.basename(p)}\n"
                                     f"{len(self.gcode_in.splitlines())} lines")
        self.gc_txt.delete("1.0", "end")
        self.gc_txt.insert("1.0", self.gcode_in[:60000])

    def _process_gcode(self):
        if not self.gcode_in:
            messagebox.showinfo("No file", "Load a G-code file first.")
            return
        try:
            self._read_vars()
            opts = GcodeOptions(ihs=self.opt_ihs.get(), use_map=self.opt_map.get(),
                                rotate=self.opt_rot.get(),
                                angle_deg=self.result["angle_deg"] if self.result else 0.0,
                                seg_len=max(float(self.opt_seg.get()), 1.0),
                                use_chart_feed=self.opt_feed.get())
            if opts.rotate and not self.result:
                raise ValueError("Rotation needs a measured sheet (Sheet tab).")
            text, st = process_gcode(self.gcode_in, self.torch, opts, self.hmap)
        except Exception as e:
            messagebox.showerror("G-code", str(e))
            return
        base = os.path.splitext(self.gcode_path)[0] + "_plasma.nc"
        p = filedialog.asksaveasfilename(initialfile=os.path.basename(base),
                                         initialdir=os.path.dirname(base),
                                         defaultextension=".nc")
        if not p:
            return
        with open(p, "w") as f:
            f.write(text)
        self.processed_text = text
        self.processed_name = os.path.basename(p)
        self.gc_stats.config(text=(
            f"Pierces: {st['pierces']}   Cut length: {st['cut_mm'] / 1000:.2f} m   "
            f"Rapids: {st['rapid_mm'] / 1000:.2f} m\n"
            f"Estimated time: {st['est_time_min']:.1f} min   "
            f"Lines: {st['lines_in']} → {st['lines_out']}" +
            ("\n⚠ " + "\n⚠ ".join(st["warnings"][:5]) if st["warnings"] else "")))
        self.gc_txt.delete("1.0", "end")
        self.gc_txt.insert("1.0", text[:60000])
        self.log(f"Wrote {p}")

    # ------------------------------------------------------------ UI loop
    def _poll(self):
        redraw = False
        while not self.msgs.empty():
            kind, data = self.msgs.get()
            if kind == "log":
                self.log_txt.insert("end", data + "\n")
                self.log_txt.see("end")
            elif kind == "pt":
                self.points.append(data)
                redraw = True
            elif kind == "call":
                data()
        busy = self._busy() or self._job_running()
        self.find_btn.state(["disabled"] if busy else ["!disabled"])
        self.run_btn.state(["disabled"] if busy else ["!disabled"])
        if self.ctrl:
            try:
                hub = getattr(self.ctrl, "hub", None)
                if hub:
                    if hub.alive:
                        hub.realtime(b"?")     # answer is read by the hub thread
                    state = hub.state
                else:
                    state = "Idle (sim)"
                x, y, z = self.ctrl.last_position()
                self.pos_lbl.config(text=f"X {x:9.2f}\nY {y:9.2f}\nZ {z:9.2f}")
                extra = ""
                if hub and getattr(self.ctrl, "share", None):
                    n = sum(1 for o in hub.owners if o.startswith("tcp:"))
                    extra = f"\nShared: {n} program(s)"
                self.state_lbl.config(text=f"State: {state}{extra}",
                                      foreground="#c62828" if "Alarm" in state else "")
            except Exception:
                pass
            self._poll_n = getattr(self, "_poll_n", 0) + 1
            if self.sender:
                self._update_run_stats()
                if self._job_running() and self._poll_n % 4 == 0:
                    self._draw_run()
            if self._poll_n % 3 == 0 and not redraw:
                self._draw()
        if redraw:
            self._draw()
        self.after(250, self._poll)

    def _draw(self):
        cv = self.canvas
        cv.delete("all")
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 10:
            return
        try:
            tx = float(self.pvars["max_travel_x"].get())
            ty = float(self.pvars["max_travel_y"].get())
        except ValueError:
            tx, ty = 3100, 1600
        m = 20
        sc = min((W - 2 * m) / tx, (H - 2 * m) / ty)
        P = lambda x, y: (m + x * sc, H - m - y * sc)

        cv.create_rectangle(*P(0, 0), *P(tx, ty), outline="#555")
        for gx in range(0, int(tx) + 1, 250):
            cv.create_line(*P(gx, 0), *P(gx, ty), fill="#2a2a2a")
        for gy in range(0, int(ty) + 1, 250):
            cv.create_line(*P(0, gy), *P(tx, gy), fill="#2a2a2a")

        if isinstance(self.ctrl, SimController):
            for sx in range(0, int(tx), int(self.ctrl.slat_pitch)):
                cv.create_line(*P(sx, 0), *P(sx, ty), fill="#3a3a3a")
            pts = [c for p in self.ctrl.corners() for c in P(*p)]
            cv.create_polygon(*pts, fill="#33414f", outline="#5b7590", dash=(3, 2))

        if self.result:
            r = self.result
            pts = [c for p in r["corners"] for c in P(*p)]
            cv.create_polygon(*pts, fill="", outline="#4caf50", width=2)
            cx = sum(p[0] for p in r["corners"]) / 4
            cy = sum(p[1] for p in r["corners"]) / 4
            cv.create_text(*P(cx, cy), fill="#8f8",
                           text=f"{r['width']:.1f} x {r['length']:.1f} mm\n{r['angle_deg']:+.2f}°",
                           font=("Consolas", 12, "bold"))
            ox, oy = P(*r["corner"])
            cv.create_oval(ox - 5, oy - 5, ox + 5, oy + 5, outline="#ff0", width=2)
            cv.create_text(ox + 8, oy + 10, text="X0 Y0", fill="#ff0", anchor="w")

        colors = {"sheet": "#3cf", "slat": "#fa0", "miss": "#f44"}
        for x, y, kind in self.points:
            px, py = P(x, y)
            cv.create_oval(px - 2, py - 2, px + 2, py + 2, fill=colors.get(kind, "#fff"), outline="")

        if self.ctrl:
            try:
                x, y, _ = self.ctrl.last_position()
                px, py = P(x, y)
                cv.create_line(px - 8, py, px + 8, py, fill="#f0f", width=2)
                cv.create_line(px, py - 8, px, py + 8, fill="#f0f", width=2)
            except Exception:
                pass
        cv.create_text(W - 10, 10, anchor="ne", fill="#888",
                       text="blue = sheet   orange = slat   red = nothing   pink + = torch")


def main():
    hide_console()

    def excepthook(exc, val, tb):
        msg = "".join(traceback.format_exception(exc, val, tb))
        file_log(msg)
        try:
            messagebox.showerror(APP_NAME, f"{val}\n\nDetails are in:\n{LOG_PATH}")
        except Exception:
            pass
    sys.excepthook = excepthook
    threading.excepthook = lambda a: file_log(
        "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
    file_log(f"--- start v{__version__} {'exe' if FROZEN else sys.executable}")
    App().mainloop()


if __name__ == "__main__":
    main()

