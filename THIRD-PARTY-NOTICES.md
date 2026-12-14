# Third-Party Notices

CNC Sign Maker bundles and/or depends on third-party components. Each remains
under its own license; the project's own `LICENSE` does not override those terms.
This file lists them so that redistribution (including the built executable)
carries the required attribution.

---

## Fonts (bundled in `*/fonts/*.woff`)

These are Google Fonts, redistributed in WOFF form. All except Roboto Slab are
licensed under the **SIL Open Font License, Version 1.1** (OFL-1.1); Roboto Slab
is under the **Apache License, Version 2.0**. The OFL permits bundling,
redistribution and embedding; it does **not** allow selling the fonts on their
own, and any derivative font must not use the reserved font names.

| Font file | Family | License |
|---|---|---|
| `petit-formal-script-latin-400-normal.woff` | Petit Formal Script | OFL-1.1 |
| `great-vibes-latin-400-normal.woff` | Great Vibes | OFL-1.1 |
| `pinyon-script-latin-400-normal.woff` | Pinyon Script | OFL-1.1 |
| `rouge-script-latin-400-normal.woff` | Rouge Script | OFL-1.1 |
| `parisienne-latin-400-normal.woff` | Parisienne | OFL-1.1 |
| `alex-brush-latin-400-normal.woff` | Alex Brush | OFL-1.1 |
| `allura-latin-400-normal.woff` | Allura | OFL-1.1 |
| `monsieur-la-doulaise-latin-400-normal.woff` | Monsieur La Doulaise | OFL-1.1 |
| `montserrat-latin-800-normal.woff` | Montserrat | OFL-1.1 |
| `arvo-latin-700-normal.woff` | Arvo | OFL-1.1 |
| `roboto-slab-latin-800-normal.woff` | Roboto Slab | Apache-2.0 |
| `alfa-slab-one-latin-400-normal.woff` | Alfa Slab One | OFL-1.1 |
| `oswald-latin-700-normal.woff` | Oswald | OFL-1.1 |
| `bebas-neue-latin-400-normal.woff` | Bebas Neue | OFL-1.1 |
| `cinzel-latin-900-normal.woff` | Cinzel | OFL-1.1 |
| `playfair-display-latin-800-normal.woff` | Playfair Display | OFL-1.1 |
| `abril-fatface-latin-400-normal.woff` | Abril Fatface | OFL-1.1 |
| `josefin-slab-latin-700-normal.woff` | Josefin Slab | OFL-1.1 |

Full license text: SIL OFL 1.1 — https://openfontlicense.org ·
Apache-2.0 — https://www.apache.org/licenses/LICENSE-2.0 · Each font's copyright
and designer are recorded in the font's own metadata and on its Google Fonts
page (https://fonts.google.com).

The build scripts download these same fonts from the Fontsource CDN
(https://fontsource.org) when a `fonts` folder is empty.

---

## JavaScript libraries (inlined into the designer page)

| Library | Purpose | License |
|---|---|---|
| opentype.js | reads font outlines in the browser preview | MIT |
| Clipper (clipper-lib, by Angus Johnson) | polygon boolean/offset geometry | Boost Software License 1.0 |

---

## Python libraries (used to generate geometry / build the executable)

| Library | Purpose | License |
|---|---|---|
| Shapely | polygon geometry | BSD-3-Clause |
| ezdxf | writes DXF files | MIT |
| fontTools | reads font outlines | MIT |
| Pillow | writes PNG previews | MIT-CMU (HPND) |
| PyInstaller | packs the standalone executable | GPL-2.0 **with a packaging exception** that permits distributing the resulting executable under this project's own terms |
| PyArmor (optional, build-time only) | code obfuscation | proprietary (publisher's terms) |

PyInstaller and PyArmor are build tools; they are not redistributed as part of
the program's source. The bootloader embedded by PyInstaller is covered by its
packaging exception.
