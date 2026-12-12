# SKR Studio (in testing)

The successor to SkrHudPlayer, built step by step from parts that have been
checked against rF2 itself. A Qt window that reads an rF2 replay (.Vcr)
and drives rF2's replay over its local REST API.

- **Events**: race start lights, contacts (with who hit whom), wall hits,
  wheels off, pit stops and passes, each with the raw record it came from.
  Per-event clip start/end and camera, duplicates, hide, verdict buttons.
- **Cameras**: test which rF2 views work for each car and track.
- **Corners**: corner names per track, by clicking the map or pasting a list.
- **Auto highlights**: rules (length, complete first lap, weights per event
  type, focus cars) pick the reel; Play picked plays it in rF2.
- **Overlay** (OBS): a see-through page at http://127.0.0.1:8765/ that follows
  rF2's replay clock. Timing tower, car on camera (speed, gear, pedals,
  damage), track map, event timeline and log, yellow flags, lap, clock and
  your own text. Drag and resize everything in the Overlay tab, choose the
  tower's columns, and save as many layouts as you like. Add the page in OBS
  as a Browser source, 1920 x 1080.

Studio finds rF2 on any drive. A red banner warns when rF2 plays another
replay than the one open in Studio.

Car numbers and damage need a recording of the same race, made by the
recorder plugin in `recorder/`. Off-track events are new and not checked yet.

Run from source (Python 3.13, PySide6):

    pythonw app/main.py "<path to a .Vcr replay>"

Wait about 30 s after rF2 loads a replay before playing anything.
