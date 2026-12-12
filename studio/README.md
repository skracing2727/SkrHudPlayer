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

Run from source (Python 3.13, PySide6):

    pythonw app/main.py "<path to a .Vcr replay>"

Wait about 30 s after rF2 loads a replay before playing anything.
