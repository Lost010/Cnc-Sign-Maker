# Plasma Sheet Finder

Part of [CNC Sign Maker](../README.md). `plasma_sheet_finder.py` is a tool for **GRBL-type plasma tables** (GRBL, grblHAL, FluidNC). It touch-probes the sheet with the torch's ohmic / floating-head sensor and runs your cuts.

## Tabs

| Tab | What it does |
|---|---|
| **Sheet** | Finds the sheet's edges: width, length, true lower-left corner and skew. Sets X0 Y0 there, traces the outline. |
| **Torch height** | Pierce height, cut height, pierce delay, switch offset, safe Z. Editable cut chart (CSV import/export). Touch off Z0, measure sheet thickness. |
| **Height map** | Probes a grid to measure warp; colour map and flatness. |
| **G-code** | Adds IHS before every pierce, pierce → cut height, warp compensation and skew rotation to a cut file. |
| **▶ Run** | Built-in G-code sender: start, pause, stop, feed override, dry run (torch off), live tool-path view. |
| **Connection & updates** | COM port / network / simulator, sharing, take turns, auto-update. |

## Files

| File | What it is |
|---|---|
| `plasma_sheet_finder.py` | the program |
| `Plasma Sheet Finder.pyw` | double-click to start, no console |
| `Start Plasma Sheet Finder.vbs` | starts the exe if built, otherwise Python; no console |
| `windows/Build Plasma Finder EXE.bat` | builds a single windowed exe |

## Start it (no black console window)

- Double-click **`Start Plasma Sheet Finder.vbs`** or **`Plasma Sheet Finder.pyw`**. pyserial installs itself the first time.
- Or build a single exe: **`windows\Build Plasma Finder EXE.bat`** → `windows\exe\plasma_sheet_finder.exe` (windowed, nothing to install).
- Add `--console` to see a console for debugging. Logs and settings live in `%LOCALAPPDATA%\PlasmaSheetFinder`.

## Using it with your other plasma software

Windows lets only **one** program open a COM port at a time. No extra drivers are needed, pick one:

1. **Run the cut from the ▶ Run tab** — this program does everything, the other one doesn't need the port.
2. **Share** — tick *Share on TCP port* (2323). This program holds the COM port; a program that can talk to GRBL over TCP/telnet connects to `127.0.0.1:2323`. While this program probes, the other program's commands wait.
3. **Take turns** — *Release port*, use the other program, disconnect it there; with *Keep trying* this program reconnects by itself.
4. **Network** — FluidNC / grblHAL boards with WiFi/Ethernet accept a network connection while USB is in use.

If the COM port doesn't show: plug in the USB cable, press **Refresh** or **Find controller**, or type it (e.g. `COM7`). Device Manager → *Ports (COM & LPT)* shows the number. If no COM port ever appears, your controller may not use one (many closed "Spark"/MyPlasm/FlashCut tables don't) — see *Controller type* below.

## Controller type

Pick the board on the **Connection & updates** tab:

- **GRBL (Arduino)**, **grblHAL**, **FluidNC** — the supported boards.
- **Custom / other…** — for any controller that speaks a GRBL-like text protocol over serial. **Edit custom…** lets you set the baud rate, the status-request character, the "ok"/error tokens, the start-up lines and whether it supports `G38` touch-probing.

The **Raw terminal** (same tab) lets you type straight to the board and watch every byte it sends back — type `?` for status, `$$` / `$I` on GRBL, or press **Identify**. Use it to work out what an unknown board is and whether this program can drive it.

If the table uses a **closed USB controller** (MyPlasm, FlashCut, a USB-stick loader, a proprietary dongle), this program can't move it directly. Use the **G-code** tab to add IHS, pierce/cut heights, warp and skew to your files and cut them from that controller's own software.

## Auto-update

On start (and with **Check for updates**) it compares its version with GitHub:

- the `.py` / `.pyw` version updates from `Plasma Sheet Finder/plasma_sheet_finder.py` on the `main` branch (a backup is kept as `.bak`);
- the exe updates from the newest release tagged `plasma-vX.Y.Z`, which the **Plasma Sheet Finder release** GitHub Action builds when such a tag is pushed.

To publish an update: raise `__version__` in `plasma_sheet_finder.py` and push to `main` (the `.py` users get it). For the exe, run the **Plasma Sheet Finder release** action from the Actions tab (or push the tag `plasma-v<version>`).

> The plasma only fires from G-code you run on the ▶ Run tab (M3). Probing, framing, homing and height mapping never fire it. Always dry-run a new file first.
