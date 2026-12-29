# Third-party material

- **Fonts** embedded in `player/hud_template.html`: Titillium Web, Archivo Black, Orbitron and Press Start 2P, from Google Fonts, under the SIL Open Font License 1.1.
- **rFactor 2 SDK headers** `InternalsPlugin.hpp` and `PluginObjects.hpp`: copyright Studio 397 B.V., proprietary. They are **not included** in this repository; the recorder and the telemetry plugin need them to build (see README.md).
- **PresentMon** (Intel, MIT): `telemetry-plugin/src/Frames.cpp` declares a few functions of its API. Nothing of PresentMon is included, and the plugin only uses it when you turn frame timing on.
- **TinyPedal** (GPL-3.0, github.com/TinyPedal/TinyPedal): the damage icon's layout, the order of the dent points and the two damage percentages in SKR Studio follow its method.
- **Rust libraries** in `skrread.exe` (part of `SkrStudio.exe`): flate2, miniz_oxide, crc32fast, simd-adler32 and what they need, under the MIT licence (some also Apache-2.0 or Zlib).
- **Qt for Python (PySide6), with Qt WebEngine**: LGPL-3.0, The Qt Company; Qt WebEngine contains Chromium and its own third-party licences. Bundled in `SkrStudio.exe`, not in this repository.

rFactor 2 is a trademark of its owners. This project is not affiliated with Studio 397 or Motorsport Games.
