# SKR rF2 Studio 2027.01.01.4 (in testing)

The successor to SkrHudPlayer, built step by step from parts that have been
checked against rF2 itself. A Qt window that reads an rF2 replay (.Vcr)
and drives rF2's replay over its local REST API.

How to use it, with pictures: `docs/SKR-Studio-manual.html` (download it and open
it in a browser).

Questions, bugs or news: [join the SKR Discord](https://discord.gg/FJsNPwcYCG).

The window leads through four steps: **Replay, Clips** (or **Laps**)**, Overlay, Record**.
A line at the top says what comes next, with the button for it. You choose what to
make: race highlights or hot laps, or the race director, which makes no video. Everything
else is under **More**, and the manual too (Ctrl+M).

- **Replays**: every replay on the PC, with its track, session, length and size.
  Splits a replay that is too long for rF2, and cleans up old ones.

- **I pick (events)**: race start lights, passes (only when one car is fully ahead),
  contacts (with who hit whom), wall and kerb hits, spins, cars off the track, lost wheels
  and wings, pit stops, places won in the pits, driver changes, cars that retire
  and cars that rejoin after a tow, each with the raw record it came from. The
  rules that find them are a Python file you can change.
  Per-event clip start/end and camera, duplicates, hide, verdict buttons.
- **Race director**: the incidents between cars, one after the other: contacts, moves while
  braking, changes of direction, overtakes, and cars far from the racing line with another one
  close behind. The cars from above with their lines, throttle and brake,
  graphs of speed, pedals and place across the road, and the measured facts in words, with
  a button that takes rF2 to the moment. It gives no verdict: that is up to the race
  director. Tick what you have seen, and copy the facts or the picture. The limits it measures with are a file you can change.
- **Cameras**: test which rF2 views work for each car and track.
- **Corners**: corner names per track. They come from CrewChief by themselves if it is
  installed; or click the map, or paste a list.
- **Studio picks** (automatic highlights): rules choose the clips. *Standard* goes by weights per
  event type, *Everyone* gives each driver a fair share of the screen. Rules
  are small Python programs you can change or have an AI change. Load only
  rules you trust: they run on your PC.
- **Script**: a script (JSON) says which clip comes when, which
  car and camera, and what the cards say. Write in plain words what video you
  want, copy the prompt into an AI of your choice, answer its questions, and
  drag its script back in. Studio checks it and lists mistakes for the AI.
- **Clip picking / Filming style**: the rules and the camera settings as files you
  can edit and share.
- **Overlay** (OBS): a see-through page at http://127.0.0.1:8765/ that follows
  rF2's replay clock. Timing tower, car on camera (speed, gear, pedals, tyre type,
  damage), track map, event timeline and log, yellow flags, lap, clock and
  your own text. Drag and resize everything in the Overlay tab, choose the
  tower's columns, and save as many layouts as you like. Add the page in OBS
  as a Browser source, in the size chosen on the tab (720p to 4K).
  Comment cards, a radar and your own logos too (none are included).
- **Telemetry** (OBS): an overlay of its own in the same Browser source, with graphs
  of the channels you choose over the distance round the lap or over time, and a line for
  the time gained or lost. Compare a car with another lap, another car, or the car it is
  battling, which changes by itself. Speed, gear, pedals, steering and revs come from the
  replay, for every car. **Driving lines** show the road from above with the line of each car, coloured by
  pedals or by how much faster or slower it is than the lap it is compared with. Tyre temperatures, suspension and the rest come from a telemetry
  file of your own car: a `.skrtel` from the plugin in `telemetry-plugin/`, or a MoTeC `.ld`.
- **Play video** plays the whole video in rF2. **Play and record** also starts and
  stops the recording in OBS by itself (OBS's WebSocket server, port 4455, no
  password).
- **Hot laps**: every lap of the replay in a list. Tick laps, or each driver's best with one
  button, choose the order, and play or record them in a row with the telemetry of a lap to
  compare with. It can also make a replay in which the ticked laps start at the same moment.
- **Highlights or Telemetry**: a switch beside the play buttons says which overlay OBS shows. Only
  one of the two is shown at a time.

Studio finds rF2 on any drive. A red banner warns when rF2 plays another
replay than the one open in Studio.

Car numbers and damage need a recording of the same race, made by the
recorder plugin in `recorder/`.

Every control has a pop-up that says what it does. Tabs can be dragged into
another order.

Run from source (Python 3.13, PySide6, numpy):

    pythonw app/main.py "<path to a .Vcr replay>"

Replays are read by a small Rust program, `rust/skrread`, about seven times
faster than the Python code that does the same. It is compiled, unzips on one
processor core while it reads on another, and passes on only the records Studio
uses. What a record means is still decided in Python, in `core/raceread.py`. It
is in the exe. From source it
is optional: run `cargo build --release` in `rust/skrread` and copy `skrread.exe`
into `studio/bin`. Without it, Studio reads in Python.

When the exe starts, it asks GitHub if there is a newer version, and says so at
the top of the window. It downloads nothing by itself. `"check_updates": false`
in `settings.json` switches this off.

Wait about 30 s after rF2 loads a replay before playing anything.
