# SkrHudPlayer

**A broadcast timing overlay and live TV director for rFactor 2, in step with its own replay.**

**Questions, bugs or news?** [Join the SKR Discord](https://discord.gg/FJsNPwcYCG).

rFactor 2's plugins, shared memory and usual web endpoints all freeze while a replay plays, so an overlay cannot follow one. SkrHudPlayer reads the replay's live clock instead, with no admin rights needed. Its timing tower, map, gaps and captions follow rF2's replay to the moment, as you play, pause, scrub or jump. It runs as an OBS Browser Source.

On top of that clock it drives the replay itself, like a TV director:

- highlights of any length;
- a director's cut from a shot list;
- a **live director** that follows a race still running, about two minutes behind.

Because it runs behind the race, it already knows what is coming. When two things happen at once, it shows one whole, then goes back and shows the other as a replay, so nothing is missed. A page for the commentator lists what is coming up, and any event can be clicked to go on air.

| | |
|---|---|
| **Player** | `SkrHudPlayer.exe` (Python). It serves the HUD at `http://127.0.0.1:8749` |
| **Recorder** | `rF2SkrRecorder.dll`, an rFactor 2 plugin (C++) that records each session to a `.skrrec` file |
| **Licence** | GPL-3.0 |

## What it does

- **Timing tower and HUD**: gaps, pit stops, penalties, flags, fastest laps, a track map, damage, tyre sets and strategy, and battle and incident captions. The layout is set from a control page.
- **Race events**, worked out from the recording: passes, battles, contacts and wall hits, cars going off, time losses, pit stops, cars going to the garage, and damage.
- **Highlights** of any length, best moments first, with trackside and onboard cameras chosen by what is happening.
- **Live director**: follows a race about two minutes behind and replays overlapping incidents, so nothing is missed. It sends nothing to rFactor 2 while you are driving or have a car in an online race. You can still spectate online races.
- **Live Director & Commentator page**: a page for the commentator showing what is coming next, the race so far, and filters. Click any event to have it shown next, trackside, onboard or both.
- **Finished races without the plugin**: timing is rebuilt from rFactor 2's own `.Vcr` replay.
- **Replay splitter for the 2 GB crash**: rFactor 2 crashes when it reads a replay past 2 GB, so a long race's replay cannot be watched whole. *Split replay...* in the start window cuts it, and its recording, into pieces under 1900 MB that each play on their own in rF2.
- **2 GB replay warning**: while a race runs, both pages show the replay's size and the time left, and the live director stops before the limit.

## Download and install

1. Download the zip from **Releases**.
2. With rFactor 2 closed, copy `rF2SkrRecorder.dll` into `rFactor 2\Bin64\Plugins\`. It writes its settings file, `rF2SkrRecorder.ini`, beside itself the first time it runs.
3. Start rFactor 2 and enable the plugin in the game's plugin settings. Restart rFactor 2 once.
4. Put `SkrHudPlayer.exe` in a folder of its own, not inside Program Files, and run it. Pick **Live race** or a finished race.
5. In OBS, add a Browser Source for `http://127.0.0.1:8749/?obs=1`.

Test builds stop starting 30 days after the date in their version and ask you to download the latest one. Running from source has no limit.

The **user guide** ([docs/SkrHudPlayer-guide.html](docs/SkrHudPlayer-guide.html)) covers the details: recording, playback, OBS, options, warnings and limits.

## Documentation

| Document | For |
|---|---|
| [SKR rF2 Studio manual](docs/SKR-Studio-manual.html) | SKR rF2 Studio, the successor app: from a replay to a finished video, step by step with pictures |
| [User guide](docs/SkrHudPlayer-guide.html) | Using it: install, record, play back, live mode, OBS |
| [Reference](docs/README.html) | Everything the code does: player, page and recorder, file formats, endpoints, code map |

All are single HTML files. GitHub shows HTML files as source code: download them and open them in a browser, or view them through GitHub Pages.

## Repository layout

| Folder | What |
|---|---|
| `player/` | SkrHudPlayer: the Python player, the HUD page (`hud_template.html`) and the PyInstaller spec |
| `studio/` | SKR rF2 Studio 2027.01.01.4, the successor app, in testing: see `studio/README.md` |
| `recorder/` | rF2SkrRecorder: the C++ plugin source and its build script |
| `telemetry-plugin/` | rF2SkrTelemetry: a plugin that records your own car's telemetry, see its README |
| `sdk/` | Where you put Studio 397's SDK headers to build the two plugins (git ignores both) |
| `docs/` | The user guide and the reference |
| `tools/` | Scripts that stamp versions into the docs and apply their layout |

## Building from Source

**Player.** You need Python 3 with `numpy` and `psutil` (`tkinter` comes with Python), plus `pyinstaller` to build the exe. From `player/`:

```
python -m PyInstaller --noconfirm --distpath dist --workpath build\SkrHudPlayer build\SkrHudPlayer.spec
```

You can also run it directly with `python hudplayer.py`.

**Recorder.** You need Visual Studio's C++ build tools (x64) and two rFactor 2 SDK headers, `InternalsPlugin.hpp` and `PluginObjects.hpp`. They are not in this repository because Studio 397's licence is proprietary. Before compiling, copy both from your local `rFactor 2\Support\Tools\Plugins\` folder into `sdk/`. Not every install has them there; if yours doesn't, use the copies from your own rFactor 2 plugin SDK.

The build script uses the first of these folders that holds both headers:

1. the one named by the `RF2_SDK_DIR` environment variable, if set;
2. `C:\Program Files (x86)\Steam\steamapps\common\rFactor 2\Support\Tools\Plugins`;
3. `sdk/` in this repository.

Run `recorder\build.bat`; the DLL lands in `recorder\build\`. `tools\genversion.py` stamps the version (adjust the `vcvars64.bat` path in `build.bat` if your Visual Studio is elsewhere).

**Docs.** After a build, from the repository root:
- `python tools/docversions.py`: writes the current player and recorder versions into both docs.
- `python tools/docskin.py`: re-applies the docs' layout (sections, sidebar, search) after editing them.

## Licence

SkrHudPlayer and rF2SkrRecorder are free software under the [GNU General Public License v3.0](LICENSE). They come with no warranty.

Third-party fonts and the rFactor 2 SDK headers needed to build are listed in [THIRD-PARTY.md](THIRD-PARTY.md).

rFactor 2 is a trademark of its owners. This project is not affiliated with them.
