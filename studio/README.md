# SKR Studio 2026.12.13.1 (in testing)

The successor to SkrHudPlayer, built step by step from parts that have been
checked against rF2 itself. A Qt window that reads an rF2 replay (.Vcr)
and drives rF2's replay over its local REST API.

- **Events**: race start lights, contacts (with who hit whom), wall hits,
  wheels off, pit stops and passes, each with the raw record it came from.
  Per-event clip start/end and camera, duplicates, hide, verdict buttons.
- **Cameras**: test which rF2 views work for each car and track.
- **Corners**: corner names per track, by clicking the map or pasting a list.
- **Auto highlights**: rules choose the clips. *Standard* goes by weights per
  event type, *Everyone* gives each driver a fair share of the screen. Rules
  are small Python programs you can change or have an AI change. Load only
  rules you trust: they run on your PC.
- **Scripted highlights**: a script (JSON) says which clip comes when, which
  car and camera, and what the cards say. Write in plain words what video you
  want, copy the prompt into an AI of your choice, answer its questions, and
  drag its script back in. Studio checks it and lists mistakes for the AI.
- **Rules / Filming style**: the rules and the camera settings as files you
  can edit and share.
- **Overlay** (OBS): a see-through page at http://127.0.0.1:8765/ that follows
  rF2's replay clock. Timing tower, car on camera (speed, gear, pedals,
  damage), track map, event timeline and log, yellow flags, lap, clock and
  your own text. Drag and resize everything in the Overlay tab, choose the
  tower's columns, and save as many layouts as you like. Add the page in OBS
  as a Browser source, 1920 x 1080.
  Comment cards, a radar and your own logos too (none are included).
  Play video, on the same tab, plays the whole reel in rF2 while you record.

Studio finds rF2 on any drive. A red banner warns when rF2 plays another
replay than the one open in Studio.

Car numbers and damage need a recording of the same race, made by the
recorder plugin in `recorder/`.

Every control has a pop-up that says what it does. Tabs can be dragged into
another order.

Run from source (Python 3.13, PySide6):

    pythonw app/main.py "<path to a .Vcr replay>"

Wait about 30 s after rF2 loads a replay before playing anything.
