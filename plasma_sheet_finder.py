#!/usr/bin/env python3
"""
Plasma Sheet Finder  v2
=======================
A GUI tool for GRBL-style CNC plasma tables (GRBL, grblHAL, FluidNC).
The plasma arc is NEVER fired by this program; it only probes with the
torch's ohmic / floating-head sensor. Fired cutting happens when you run
the G-code it writes, on your normal sender.

Tabs
----
1. Sheet       Finds the sheet's edges by touch-probing: width, length,
               true lower-left corner, skew angle. Set work zero there,
               or trace the outline ("Frame") to check it.
2. Torch height  Pierce height, cut height, pierce delay, switch offset,
               safe Z. Cut-chart presets per material/thickness.
               Touch off Z0, measure sheet top / slat -> sheet thickness.
3. Height map  Probes a grid over the sheet to measure warp. Heat map,
               flatness, saves/loads the map.
4. G-code      Loads a cut file and writes a new one with:
               - Initial Height Sensing (IHS) before every pierce
               - pierce height -> pierce delay -> drop to cut height
               - height-map Z compensation along every cut
               - rotation to match the sheet's skew
               - optional cut-chart feed rate

Requirements:  Python 3.8+, tkinter, pyserial (pip install pyserial)
Tick "Simulator" to try everything without a machine.
"""

import json
import math
import os
import queue
import random
import re
import threading
import time
from dataclasses import dataclass, asdict, fields

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

try:
    import serial
    import serial.tools.list_ports
except ImportError:  # simulator still works without pyserial
    serial = None

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".plasma_sheet_finder.json")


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
class GrblController:
    """Talks to a GRBL-compatible controller over serial."""

    PRB_RE = re.compile(r"\[PRB:([-\d.]+),([-\d.]+),([-\d.]+)(?:,[-\d.]+)*:(\d)\]")
    POS_RE = re.compile(r"(MPos|WPos):([-\d.]+),([-\d.]+),([-\d.]+)")
    WCO_RE = re.compile(r"WCO:([-\d.]+),([-\d.]+),([-\d.]+)")

    def __init__(self, port, baud=115200, log=print):
        if serial is None:
            raise RuntimeError("pyserial is not installed: pip install pyserial")
        self.log = log
        self.ser = serial.Serial(port, baud, timeout=0.1)
        self.lock = threading.Lock()
        self.wco = (0.0, 0.0, 0.0)
        time.sleep(2.0)                 # GRBL resets on connect
        self.ser.write(b"\r\n\r\n")
        time.sleep(0.5)
        self.ser.reset_input_buffer()
        self.send("$X")                 # clear alarm lock
        self.send("G21 G90")            # mm, absolute
        self.position()                 # fetch WCO

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def _readline(self, timeout):
        end = time.time() + timeout
        buf = b""
        while time.time() < end:
            c = self.ser.read(1)
            if not c:
                continue
            if c == b"\n":
                return buf.decode(errors="ignore").strip()
            buf += c
        return None

    def send(self, line, timeout=120.0):
        """Send one line, wait for ok/error. Returns all other lines received."""
        with self.lock:
            self.ser.write((line + "\n").encode())
            lines = []
            end = time.time() + timeout
            while time.time() < end:
                r = self._readline(1.0)
                if r is None:
                    continue
                if r == "ok":
                    return lines
                if r.startswith("error") or r.startswith("ALARM"):
                    raise RuntimeError(f"Controller: '{line}' -> {r}")
                lines.append(r)
            raise TimeoutError(f"No reply to '{line}'")

    def emergency_stop(self):
        try:
            self.ser.write(b"!")
            time.sleep(0.2)
            self.ser.write(b"\x18")
        except Exception:
            pass

    def wait_idle(self):
        self.send("G4 P0.01")  # dwell = waits until motion is finished

    def position(self):
        """Current work position (x, y, z)."""
        with self.lock:
            self.ser.write(b"?")
            end = time.time() + 2
            while time.time() < end:
                r = self._readline(0.5)
                if r and r.startswith("<"):
                    w = self.WCO_RE.search(r)
                    if w:
                        self.wco = tuple(float(v) for v in w.groups())
                    m = self.POS_RE.search(r)
                    if m:
                        p = tuple(float(v) for v in m.groups()[1:])
                        if m.group(1) == "MPos":
                            p = tuple(a - b for a, b in zip(p, self.wco))
                        return p
        raise TimeoutError("No status report")

    def move_xy(self, x, y, feed):
        self.send(f"G90 G1 X{x:.3f} Y{y:.3f} F{feed:.0f}")

    def move_z(self, z, feed=1500):
        self.send(f"G90 G1 Z{z:.3f} F{feed:.0f}")

    def probe_down(self, depth, feed):
        """G38.3 = probe toward, no alarm on miss. Returns (hit, z work)."""
        lines = self.send(f"G91 G38.3 Z{-abs(depth):.3f} F{feed:.0f}")
        self.send("G90")
        for ln in lines:
            m = self.PRB_RE.search(ln)
            if m:
                return m.group(4) == "1", float(m.group(3)) - self.wco[2]
        self.wait_idle()
        return False, self.position()[2]

    def set_work_zero_xy(self, x, y):
        """Make the current work point (x, y) the new X0 Y0 in G54."""
        cur = self.position()
        self.send(f"G10 L20 P1 X{cur[0] - x:.3f} Y{cur[1] - y:.3f}")

    def set_work_z(self, z):
        """Tell the controller the current Z is `z` (G10 L20)."""
        self.send(f"G10 L20 P1 Z{z:.3f}")
        self.position()

    def jog(self, dx, dy, dz, feed):
        self.send(f"$J=G91 G21 X{dx:.3f} Y{dy:.3f} Z{dz:.3f} F{feed:.0f}")

    def home(self):
        """Run the homing cycle ($H). Needs homing enabled ($22=1) and switches."""
        self.send("$H", timeout=300)
        self.position()

    def go_to(self, x, y, safe_z):
        """Lift to safe Z, rapid to (x, y) in work coordinates."""
        self.send(f"G90 G0 Z{safe_z:.3f}")
        self.send(f"G90 G0 X{x:.3f} Y{y:.3f}")
        self.wait_idle()


class SimController:
    """Fake table: slats every 100 mm, a warped, slightly rotated sheet."""

    def __init__(self, log=print):
        self.log = log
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


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Plasma Sheet Finder")
        self.geometry("1250x800")
        self.minsize(1050, 650)
        self.ctrl = None
        self.probe = ProbeSettings()
        self.torch = TorchSettings()
        self.chart = [list(r) for r in DEFAULT_CUT_CHART]
        self.points = []
        self.result = None
        self.hmap = None
        self.gcode_in = None
        self.gcode_path = None
        self.sheet_top_z = None
        self.slat_z = None
        self.worker = None
        self.stop_event = threading.Event()
        self.msgs = queue.Queue()
        self._load_config()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)

    # ------------------------------------------------------------ config
    def _load_config(self):
        try:
            with open(CONFIG_PATH) as f:
                cfg = json.load(f)
            for obj, key in [(self.probe, "probe"), (self.torch, "torch")]:
                for k, v in cfg.get(key, {}).items():
                    if hasattr(obj, k):
                        setattr(obj, k, v)
            if cfg.get("chart"):
                self.chart = cfg["chart"]
        except Exception:
            pass

    def _save_config(self):
        try:
            self._read_vars()
        except ValueError:
            pass
        try:
            with open(CONFIG_PATH, "w") as f:
                json.dump({"probe": asdict(self.probe), "torch": asdict(self.torch),
                           "chart": self.chart}, f, indent=2)
        except Exception as e:
            print("Could not save config:", e)

    def _on_close(self):
        self._save_config()
        if self.ctrl:
            self.ctrl.close()
        self.destroy()

    # ------------------------------------------------------------ layout
    def _build(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        left = ttk.Frame(self, padding=8)
        left.pack(side="left", fill="y")
        right = ttk.Frame(self, padding=(0, 8, 8, 8))
        right.pack(side="right", fill="both", expand=True)
        self._build_left(left)

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)
        self.tab_sheet = ttk.Frame(self.nb, padding=6)
        self.tab_torch = ttk.Frame(self.nb, padding=6)
        self.tab_map = ttk.Frame(self.nb, padding=6)
        self.tab_gc = ttk.Frame(self.nb, padding=6)
        self.nb.add(self.tab_sheet, text="  Sheet  ")
        self.nb.add(self.tab_torch, text="  Torch height  ")
        self.nb.add(self.tab_map, text="  Height map  ")
        self.nb.add(self.tab_gc, text="  G-code  ")
        self._build_sheet_tab(self.tab_sheet)
        self._build_torch_tab(self.tab_torch)
        self._build_map_tab(self.tab_map)
        self._build_gcode_tab(self.tab_gc)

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
        con = ttk.LabelFrame(left, text="Connection", padding=6)
        con.pack(fill="x", pady=4)
        self.port_var = tk.StringVar()
        self.baud_var = tk.StringVar(value="115200")
        self.sim_var = tk.BooleanVar(value=True)
        self.port_cb = ttk.Combobox(con, textvariable=self.port_var, width=16)
        self.port_cb.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Button(con, text="↻", width=3, command=self._refresh_ports).grid(row=0, column=2)
        ttk.Label(con, text="Baud").grid(row=1, column=0, sticky="w")
        ttk.Entry(con, textvariable=self.baud_var, width=9).grid(row=1, column=1, sticky="w")
        ttk.Checkbutton(con, text="Simulator", variable=self.sim_var).grid(row=1, column=2)
        self.con_btn = ttk.Button(con, text="Connect", command=self._toggle_connect)
        self.con_btn.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self._refresh_ports()

        pos = ttk.LabelFrame(left, text="Position (work)", padding=6)
        pos.pack(fill="x", pady=4)
        self.pos_lbl = ttk.Label(pos, text="X  -\nY  -\nZ  -", font=("Consolas", 13))
        self.pos_lbl.pack(anchor="w")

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

        home = ttk.LabelFrame(left, text="Home", padding=6)
        home.pack(fill="x", pady=4)
        ttk.Button(home, text="⌂  Home machine ($H)", command=self._home).pack(fill="x")
        ttk.Button(home, text="Go to X0 Y0 (work zero)", command=self._go_zero).pack(fill="x", pady=2)
        ttk.Button(home, text="Go to sheet corner", command=self._go_corner).pack(fill="x")

        stop = tk.Button(left, text="STOP", bg="#c62828", fg="white",
                         font=("Arial", 14, "bold"), command=self._stop)
        stop.pack(fill="x", pady=(10, 4), ipady=6)
        ttk.Label(left, text="Plasma is never fired by\nthis program – probing only.",
                  foreground="#888", justify="center").pack(pady=4)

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
        ttk.Button(side, text="▶  Process & save…", command=self._process_gcode).pack(fill="x")
        ttk.Label(side, text="Input: mm, absolute (G90),\nM3 = torch on, M5 = off,\n"
                  "X0 Y0 = sheet lower-left.\nI/J arcs (no R).\n\nRun the result on your\n"
                  "usual sender after you\nset X0 Y0 at the corner.",
                  foreground="#888", justify="left").pack(anchor="w", pady=8)
        self.gc_stats = ttk.Label(main, text="", font=("Consolas", 11), justify="left")
        self.gc_stats.pack(anchor="w")
        self.gc_txt = tk.Text(main, bg="#161616", fg="#9fe39f", font=("Consolas", 9), wrap="none")
        self.gc_txt.pack(fill="both", expand=True, pady=6)

    # ------------------------------------------------------------ helpers
    def log(self, msg):
        self.msgs.put(("log", msg))

    def call(self, fn):
        self.msgs.put(("call", fn))

    def _refresh_ports(self):
        ports = []
        if serial is not None:
            ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_cb["values"] = ports
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def _toggle_connect(self):
        if self.ctrl:
            self.ctrl.close()
            self.ctrl = None
            self.con_btn.config(text="Connect")
            self.log("Disconnected")
            return
        try:
            if self.sim_var.get():
                self.ctrl = SimController(log=self.log)
                self.ctrl.speed = 0.01
            else:
                self.ctrl = GrblController(self.port_var.get(),
                                           int(self.baud_var.get()), log=self.log)
            self.con_btn.config(text="Disconnect")
            self.log("Connected")
            self.points.clear()
            self.result = None
            self._draw()
        except Exception as e:
            messagebox.showerror("Connect failed", str(e))

    def _jog(self, dx, dy, dz):
        if not self.ctrl or self._busy():
            return
        try:
            st = float(self.jog_step.get())
            self.ctrl.jog(dx * st, dy * st, dz * st, 3000)
        except Exception as e:
            self.log(f"Jog error: {e}")
        self._draw()

    def _busy(self):
        return self.worker is not None and self.worker.is_alive()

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
        """Run fn in a worker thread with stop support."""
        if need_ctrl and not self.ctrl:
            messagebox.showwarning("Not connected", "Connect first.")
            return False
        if self._busy():
            self.log("Busy – wait or press STOP.")
            return False
        try:
            self._read_vars()
        except ValueError:
            messagebox.showerror("Settings", "All number fields must be numbers.")
            return False
        self.stop_event.clear()

        def wrap():
            try:
                fn()
            except StopRequested:
                self.log("Stopped by user")
            except Exception as e:
                self.log(f"ERROR: {e}")
            finally:
                self.call(self._draw)

        self.worker = threading.Thread(target=wrap, daemon=True)
        self.worker.start()
        return True

    def _confirm_real(self, what):
        if self.sim_var.get():
            return True
        return messagebox.askokcancel(
            "Check before moving",
            f"{what}\n\n• Plasma is OFF – this program never fires it\n"
            "• Probe / ohmic input is connected\n"
            "• Torch is at a safe height, path is clear\n\nContinue?")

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
        if self.ctrl and not self.sim_var.get():
            self.ctrl.emergency_stop()
            self.log("Feed hold + soft reset sent. Re-home / unlock ($X) if needed.")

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
        self.find_btn.state(["disabled"] if self._busy() else ["!disabled"])
        if self.ctrl and (not self._busy() or isinstance(self.ctrl, SimController)):
            try:
                x, y, z = self.ctrl.position()
                self.pos_lbl.config(text=f"X {x:9.2f}\nY {y:9.2f}\nZ {z:9.2f}")
            except Exception:
                pass
        if redraw:
            self._draw()
        self.after(150, self._poll)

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
                x, y, _ = self.ctrl.position()
                px, py = P(x, y)
                cv.create_line(px - 8, py, px + 8, py, fill="#f0f", width=2)
                cv.create_line(px, py - 8, px, py + 8, fill="#f0f", width=2)
            except Exception:
                pass
        cv.create_text(W - 10, 10, anchor="ne", fill="#888",
                       text="blue = sheet   orange = slat   red = nothing   pink + = torch")


if __name__ == "__main__":
    App().mainloop()
