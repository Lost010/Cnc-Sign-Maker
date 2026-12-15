# CNC Sign Maker

Design **split-monogram signs** and export cut-ready files for a **plasma table, laser or CNC router**. Type a big script letter, a family name and a date, switch on decorations like flowers, trees, ferns, wheat, a laurel wreath, stars or birds, and watch the cut part update live. Export **DXF, SVG and PNG** — every sign comes out as one connected, cut-ready piece.

![The designer](docs/designer.png)

![Example signs](docs/examples.png)

---

## Highlights

- **Live designer** in your browser — change anything and the cut part redraws instantly.
- **One connected piece, every time.** Loose bits are bridged, needle-thin tips are rounded off, and holes too small to cut are filled.
- **Cut-ready DXF.** Inside cuts are listed before the outside cut, on layers `CUT_INSIDE` / `CUT_OUTSIDE`, in inches or millimetres.
- **Every letter A–Z** is drawn as the big script monogram; decorations grow to fill the open space around it.
- **Runs offline and self-contained.** The finished program holds Python, every library and all the fonts. Nothing is sent anywhere; the designer is served from memory on `127.0.0.1`.
- **No install for end users.** Build a single executable once and copy it to any similar machine.

---

## Quick start

### Windows

1. Download or clone this repo and open the **`windows x64`** folder.
2. Double-click **`Build EXE.bat`**. It finds Python (or installs it for you, no admin needed), builds everything in a private folder, obfuscates the code, and packs **`Sign Maker\sign_maker.exe`**. It then tests the exe.
3. Double-click **`sign_maker.exe`**. The designer opens in a clean app window (Microsoft Edge or Chrome in app mode — already on Windows).

Don't want to build? Double-click **`Run Sign Maker.bat`** to run it straight from Python (libraries install themselves the first time).

> After a successful build the script deletes the source files so only the finished program is left. Keep a copy of the folder if you may want to rebuild, or build with `.\build_exe.ps1 -KeepSource`.

### Linux

```bash
cd "linux x64"
chmod +x build_linux.sh
./build_linux.sh          # makes  Sign Maker/sign_maker
./"Sign Maker"/sign_maker # opens the designer (needs Chrome, Chromium, Edge or Brave)
```

Run it straight from Python instead with `./run_without_building.sh`. On Debian/Ubuntu you may first need `sudo apt install python3 python3-venv python3-pip`.

The lettering fonts are already in `linux x64/fonts/`, so nothing is downloaded during a Linux build.

---

## Using the designer

- **Words** — big letter, name, and top-left / top-right text (e.g. `EST` / `1966`). Each part can be switched off, so a sign can be just the frame and decorations.
- **Fonts** — 8 script fonts for the big letter, 10 fonts for the name.
- **Size & frame** — inches or millimetres; circle, rounded square or octagon; frame and band thickness; an optional hanging tab.
- **Decorations** — flowers, tulips, pine, oak, ferns, wheat, laurel wreath, mountains, stars, hearts, birds, butterflies. Each is sized and placed to fill the open space inside the frame.
- **Cutting** — smallest metal width and smallest hole, so the result suits your machine and material.

Live read-outs show overall size, cut length, number of pierces and plate weight for the steel gauge you pick. Buttons export **DXF**, **SVG**, **PNG** and a **settings** file.

---

## Command line

The program is fully scriptable (use `sign_maker.exe` on Windows, `./sign_maker` on Linux, or `python sign_maker.py`):

```bash
sign_maker --name SMITH --letter S --top-right 2024 --decor pine,bird
sign_maker --no-letter --no-name --no-top-text --decor oak,flower   # frame + decorations only
sign_maker --shape octagon --units mm --size 600 --name MUELLER
sign_maker --batch "example names.csv"                              # many signs at once
sign_maker --config "HAWLEY EST 1966 sign 24in settings.json"       # reuse a saved design
sign_maker --menu        # a simple text menu
sign_maker --list        # all fonts, frames and decorations
sign_maker --help
```

Batch CSV columns are `letter,name,top_left,top_right` (only `name` is required; a blank `letter` uses the name's first letter). Output files go into a `signs` folder next to the program.

---

## Output and machine notes

- Files are **DXF** (the cut file), **SVG** and a **PNG** preview, plus a JSON settings file.
- The DXF is in inches (or mm) and scales as one piece in your CAM software.
- Suited to roughly **16-gauge (1/16") to 1/8" steel**; keep signs **18 inches or larger** so the thinnest strokes stay clean.
- Let your CAM software cut the inside openings before the outer edge and add lead-ins (most do both automatically).

---

## Project layout

```
windows x64/   Build EXE.bat, build_exe.ps1, Run Sign Maker.bat, sign_maker.py, READ ME.txt, example names.csv
linux x64/     build_linux.sh, run_without_building.sh, sign_maker.py, fonts/, READ ME.txt, example names.csv
```

`sign_maker.py` contains the whole program, with the designer web page (engine, decorations, fonts and helper libraries) embedded so it runs offline. The Windows and Linux copies are identical.

---

## Fonts and third-party components

The bundled fonts are Google Fonts under the **SIL Open Font License 1.1** (Roboto Slab under **Apache-2.0**). The browser preview uses opentype.js (MIT) and Clipper (Boost Software License). Geometry and packaging use Shapely, ezdxf, fontTools, Pillow and PyInstaller. Full attributions and licenses are in [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md). Each component keeps its own license.

---

## License

**Source-available, not OSI open source.** You may view, modify and run the software, and **sell physical signs you make with it**, but you may **not sell or commercially redistribute the software itself**. See [`LICENSE`](LICENSE) for the full terms and [`SECURITY.md`](SECURITY.md) for reporting security issues.

---

## Plasma Sheet Finder (plasma table control)

`plasma_sheet_finder.py` is a separate tool for **GRBL-type plasma tables** (GRBL, grblHAL, FluidNC). It touch-probes the sheet with the torch's ohmic / floating-head sensor and runs your cuts.

| Tab | What it does |
|---|---|
| **Sheet** | Finds the sheet's edges: width, length, true lower-left corner and skew. Sets X0 Y0 there, traces the outline. |
| **Torch height** | Pierce height, cut height, pierce delay, switch offset, safe Z. Editable cut chart (CSV import/export). Touch off Z0, measure sheet thickness. |
| **Height map** | Probes a grid to measure warp; colour map and flatness. |
| **G-code** | Adds IHS before every pierce, pierce → cut height, warp compensation and skew rotation to a cut file. |
| **▶ Run** | Built-in G-code sender: start, pause, stop, feed override, dry run (torch off), live tool-path view. |
| **Connection & updates** | COM port / network / simulator, sharing, take turns, auto-update. |

### Start it (no black console window)

- Double-click **`Start Plasma Sheet Finder.vbs`** or **`Plasma Sheet Finder.pyw`**. pyserial installs itself the first time.
- Or build a single exe: **`plasma finder windows\Build Plasma Finder EXE.bat`** → `plasma_sheet_finder.exe` (windowed, nothing to install).
- Add `--console` to see a console for debugging. Logs and settings live in `%LOCALAPPDATA%\PlasmaSheetFinder`.

### Using it with your other plasma software

Windows lets only **one** program open a COM port at a time. No extra drivers are needed, pick one:

1. **Run the cut from the ▶ Run tab** — this program does everything, the other one doesn't need the port.
2. **Share** — tick *Share on TCP port* (2323). This program holds the COM port; a program that can talk to GRBL over TCP/telnet connects to `127.0.0.1:2323`. While this program probes, the other program's commands wait.
3. **Take turns** — *Release port*, use the other program, disconnect it there; with *Keep trying* this program reconnects by itself.
4. **Network** — FluidNC / grblHAL boards with WiFi/Ethernet accept a network connection while USB is in use.

If the COM port doesn't show: plug in the USB cable, press **Refresh** or **Find GRBL**, or type it (e.g. `COM7`). Device Manager → *Ports (COM & LPT)* shows the number.

### Auto-update

On start (and with **Check for updates**) it compares its version with GitHub:

- the `.py` / `.pyw` version updates from `plasma_sheet_finder.py` on the `main` branch (a backup is kept as `.bak`);
- the exe updates from the newest release tagged `plasma-vX.Y.Z`, which the **Plasma Sheet Finder release** GitHub Action builds when such a tag is pushed.

To publish an update: raise `__version__` in `plasma_sheet_finder.py`, push to `main`, then push the tag `plasma-v<version>`.

> The plasma only fires from G-code you run on the ▶ Run tab (M3). Probing, framing, homing and height mapping never fire it. Always dry-run a new file first.
