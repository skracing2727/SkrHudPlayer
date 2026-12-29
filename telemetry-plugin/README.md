# rF2SkrTelemetry

An rFactor 2 plugin that records your own car's telemetry while you drive. Each stint becomes one `.skrtel` file.

It draws nothing. rFactor 2 calls it 100 times a second, and every reading keeps its own time on the session clock, which is also the clock of the replay.

**Your car only.** The plugin records the player's car and no other. A file holds nothing about the other drivers, except how many cars are in the session.

## Before you share a file

A `.skrtel` file tells more than your lap times:

- how much fuel is in the tank, and how worn the tyres are, all through the stint;
- ride heights, wheel angles, tyre pressures and brake balance, which say a lot about your setup;
- your driver name, the car, the track, and the date and time.

Give a file only to people you would tell all of that.

## What it records

| Group | Channels |
|---|---|
| Driver | throttle, brake, clutch, steering, gear, steering torque |
| Engine | rpm, torque, water and oil temperature, turbo pressure, fuel |
| Car | speed, position, G forces, rotation, ride heights, drag, downforce, brake balance |
| Each wheel | suspension travel and force, camber, toe, wheel speed, slip speeds, forces, load, grip |
| Each tyre | pressure, wear, surface, temperatures (outer, centre, inner, carcass, inner layer) |
| Each brake | temperature, pressure |
| Session | lap distance, place, lap and sector times, pit lane, flags for the pit limiter and damage |

Temperatures are in degrees Celsius.

**Some channels can stay flat.** The plugin writes what the game hands it. For some cars rFactor 2 gives nothing for forces, tyre load, downforce, ride heights, engine torque, and water and oil temperature. The channels are then in the file but never change. The `Exp` channels are bytes the game keeps for future use, recorded as they are.

How often a value is stored:

- pedals, gear and flags: every time they change;
- speed, position, drag and brake temperature: 25 times a second;
- water, oil, tyre wear, fuel and the inner tyre temperatures: twice a second;
- everything else: every time the game calls the plugin.

Pedals, gear and flags are exact. The rest is rounded slightly to keep files small: speed to 1/64 km/h, temperatures to 1/32 degree. `FullRate=1` in the settings turns off the rounding and stores everything every time.

## Install

1. Close rFactor 2.
2. Copy `rF2SkrTelemetry.dll` into `rFactor 2\Bin64\Plugins\`. The usual place is `C:\Program Files (x86)\Steam\steamapps\common\rFactor 2\Bin64\Plugins\`. You can copy `rF2SkrTelemetry.ini` along with it; if you don't, the plugin writes the same file at its first start.
3. Start rFactor 2. Go to *Settings*, *Gameplay*, *Plugins* and enable `rF2SkrTelemetry`. New plugins are off until you do.
4. Restart rFactor 2 once.

rFactor 2 keeps the list of plugins in `rFactor 2\UserData\player\CustomPluginVariables.JSON`.

> **If you edit that JSON file by hand**, do it with rFactor 2 closed and keep its Windows line endings (CRLF). With Unix line endings (LF) rFactor 2 hangs while starting. Windows Notepad keeps them as they are.

## Where the files go

`rFactor 2\UserData\Log\SkrTelemetry\`, with names like `2026-12-28 - 21-25-18 - Track Name - R1.skrtel`. The end of the name is the session: `T` test day, `P` practice, `Q` qualifying, `W` warm-up, `R` race.

- The stint is kept in memory and written when you leave the car. Two short tones tell you it is saved.
- **If the game crashes while you are in the car, that stint is lost.**
- Stints under 20 seconds are not kept.
- If the race is restarted while you sit in the car, the session clock starts again and so does the recording, in a new file.
- The plugin never deletes saved files. Clear the folder yourself now and then.

SKR Studio opens `.skrtel` files: its Telemetry tab finds the file that belongs to a replay by itself and shows the channels you choose over the video. MoTeC cannot open them.

## How big they get

At most about 0.9 MB a minute, or 55 MB for an hour. Measured over 657 real stints (frame times not counted), half took under 0.6 MB a minute.

While you drive, a stint takes about 3.4 MB of memory a minute. At 1024 MB (about five hours without a stop) recording stops, and what was recorded until then is saved when you leave the car. `MaxMemoryMB` changes that limit.

## Settings

`rF2SkrTelemetry.ini`, beside the DLL. Every setting is explained in the file. Restart rFactor 2 after a change.

| Setting | Default | |
|---|---|---|
| `Enabled` | 1 | 0 = record nothing |
| `Beep` | 1 | the two tones when a stint is saved |
| `MinStintSeconds` | 20 | shorter stints are not kept |
| `MediumHz`, `SlowHz` | 25, 2 | how often the slower channels are stored |
| `FullRate` | 0 | 1 = every channel every time, not rounded; files about three times as big |
| `MaxMemoryMB` | 1024 | recording stops here |
| `OutputFolder` | empty | another folder for the files. The folder above it must exist |

**Frame times** (`[Frames]`) are off. They are for people who study how smoothly the game runs, not for driving. `Enabled=1` reads frame times from Intel PresentMon, a separate program you install yourself. `CpuTime=1` as well measures the processor time of each frame, and for that hooks into the game's drawing as overlays do.

## Switch it off or remove it

- For a while: disable `rF2SkrTelemetry` in the game's plugin settings and restart, or set `Enabled=0` in the ini. If you turned the frame times on, set `Enabled=0` under `[Frames]` too.
- For good: close rFactor 2 and delete `rF2SkrTelemetry.dll` and `rF2SkrTelemetry.ini` from `Bin64\Plugins`. Your recordings stay.

## If nothing is recorded

Look in `rFactor 2\Bin64\rF2SkrTelemetry.log`. It is written new at each start of the game and says which settings were read, which file was recorded, and what went wrong. No log at all means rFactor 2 did not load the plugin.

## Build it yourself

You need Visual Studio's C++ build tools (x64) and Studio 397's two SDK headers, `InternalsPlugin.hpp` and `PluginObjects.hpp`. They are not in this repository; the main [README](../README.md) says where to get them. Put both in `sdk/` or name their folder in the environment variable `RF2_SDK_DIR`, then run `build.bat`. The DLL lands in `build\`. Python, if you have it, stamps the version.

The file format is described in `src/TelFormat.h`.

Files from version 26.11.13.1 and older have their brake temperatures in Kelvin although the unit says C. That is why the version in the file must not go backwards.

Licence: GPL-3.0, like the rest of this repository.
