"""The pop-up help of every control. A control with its own tooltip keeps it;
one without gets it from TIPS, by the text on it. sweep() also gives each
pop-up the control's name as a title and lets long lines wrap. The lines of
the events list are plain cells, not controls: main.py gives each its tip.

A new button, box or slider needs a pop-up (rule of the owner): setToolTip() where it is made, or a line in TIPS.
missing() finds those that have none; it must give an empty list. A line in TIPS goes by the text on the control:
when that text is changed, the line here must be changed too, or the pop-up is gone without a sign."""
import html
import re

from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit, QListWidget, QPlainTextEdit, QProxyStyle, QSlider, QStyle, QWidget

# The tabs, by the text on them (main.py, explain)
TABS = {
    'Replays': 'Every replay of rF2 on this PC: open one, or sort, split and delete them.',
    'Events': 'Everything that happened in the race. Tick what goes in the video, click a line to set its clip, camera and comment.',
    'Cameras': 'The camera views rF2 has, to try out.',
    'Corners': 'The track map: the names of the corners, and which parts are corners (red) and straights (blue).',
    'Auto highlights': 'Studio picks the clips for you, by the rules on the Clip picking tab. They work for any race.',
    'Scripted highlights': 'A script names every clip of this race. An AI, you or somebody else can write it.',
    'Clip picking': 'Read, change or load the rules that pick the clips in Auto highlights. (How events are found is the Event rules, on the Events page.)',
    'Filming style': 'How clips are filmed: how long before and after each event, and which camera.',
    'Overlay': 'What viewers see on top of the race in OBS: the timing, the map and the cards. With a live preview.',
    'Telemetry': 'Graphs of speed, pedals and everything else your telemetry files have, shown in place of the race overlay.',
    'Hot laps': 'Tick laps of this replay and play them in rF2. Choose one lap, also of another session, to compare with in the telemetry.',
    'Record': 'What will play, in this order, and what has to be ready before you record.',
    'Race director': 'Incidents between cars, for a race director: seen from above, with pedals, graphs and what was measured.',
    'Log': 'What Studio has done, line by line.',
}
# The columns of the events list, by their title
COLUMNS = {
    'Video': 'Ticked = this event is in the video', 'Race time': 'Time since the green light', 'Lap': 'The lap of the driver in the event',
    'What': 'The kind of event', 'Event': 'What happened', 'Card': 'What the comment card on the overlay says. Green: yours, blue: the script or the rules, yellow: a joke, grey: Studio\'s own line',
    'Checked': 'yes = this kind of event was compared with the replay by eye and is right', 'Your verdict': 'What you said about it with the two buttons beside it',
    'Raw record': 'What the replay file says, before Studio made it into an event', 'ET': 'The replay\'s own clock, in seconds',
    'Loop': 'Click the green mark to play that event in rF2, again and again. Click it again to stop. The play button at the bottom shows the same and stops it too', 'Right': 'Click when the event played right',
    'Wrong': 'Click when the event is wrong: you can add a note', 'Hide': 'Takes the event out of the list and out of the video', 'Copy': 'Makes a copy of the event, or deletes a copy',
}
# Everything else, by the text on a button or tick box. The names in front of a setting are looked up by overlay_tab.py.
TIPS = {
    # every tab
    'Show not-yet-watched (rear wheels)': 'Also list the kinds of event that nobody has compared with the replay yet, such as a lost rear wheel. They may be wrong.',
    'Show hidden events': 'Also list the events you hid with their "hide" button.',
    # cameras, corners
    'Try': 'Switches rF2 to this camera now, on the car chosen above.',
    'Use corner names in events': 'Adds the name of the corner to events and comments, if the corners have names.',
    'Save corners': 'Keeps the corner names for this track.',
    # auto highlights
    'Show the first lap, from the green light': 'The video begins with the first lap.',
    # overlay: boxes and looks
    'Locked (cannot be dragged)': 'You cannot move it by accident in the preview.',
    'Keep proportions (off = stretch to the box)': 'On: the picture keeps its shape. Off: it fills the whole box.',
    'Change picture…': 'Choose another picture for this logo.',
    'Lap length': 'Shows how long the track is.', 'Sector lines': 'Shows where the sectors begin.',
    'Speed': 'Shows the speed of the car on camera.', 'Gear': 'Shows its gear.', 'Throttle and brake': 'Shows how far both pedals are pressed.',
    'Tyre type beside the name (front, rear)': 'Shows the tyre type next to the driver\'s name.', 'Tyre type as four circles': 'One circle for each wheel, in the colour of its tyre type.',
    'Damage': 'Shows damage on the drawing of the car. Needs a recording of the same race.', 'Damage: % intact, as TinyPedal': 'How much of the car is still whole, worked out as TinyPedal does.',
    'Road and its edges': 'Draws the road in the radar.', 'Also on the chase camera (swingman)': 'Shows the radar on the chase camera too.',
    'Sector number': 'Says in which sector the yellow flag is.',
    'Only events with my own comment': 'No card for events without a comment of yours or of the script.', 'Only the car on camera': 'Leaves out events of other cars.',
    'Jokes instead of some comments': 'Now and then shows a joke from the list in place of the usual line.', 'Race start': 'Shows a card when the lights go out.',
    'Labels': 'Writes what each mark on the timeline is.', 'Show what is still to come': 'Also shows events that have not happened yet at this moment of the video.',
    'Sector marks': 'Marks the sectors on the map.', 'Pit lane': 'A thinner line on the map. From the track file: as the track maker drew it. From the cars\' positions: where the cars drove in this race; when nobody came through the pits, the track file is used.', 'Yellow flag: colour that sector': 'The sector with a yellow flag turns yellow on the map.', 'Mirror': 'Turns the map over, left to right.',
    'Class badge next to the name, when all cars are together': 'A small coloured label with the car\'s class. Not used when the cars stand under their class title: it would say the same twice.',
    'Stays for': 'How long it stays on screen after the car is back on the track.', 'Time standing still': 'Also says how long the car stood in its box at this stop.',
    'Each for': 'How long each column that is "in turns" stays on screen.', 'Then none for': 'How long none of them shows, before they start again. 0 = no pause.', 'Column titles': 'A line at the top that names each column.',
    'Highlight the car on camera': 'The line of that car gets another background.', 'Always show the car on camera': 'Shows its line even when it is too far down the order to fit.',
    'Keep cars that left (dimmed, at the bottom)': 'Cars that are out of the race stay in the list, in grey.',
    # overlay: names in front of a setting
    'Position': 'Where the box is on the screen: from the left, and from the top.', 'Size': 'How wide and how high the box is.', 'Text size': 'How big the letters are.',
    'Show': 'When this is on screen: always, or only before or after the green light.', 'Text': 'What it says, or the colour of the letters.',
    'Total laps': 'The race length in laps. 0 = show only the current lap.', 'Decimals': 'How many digits after the seconds.', 'Name': 'The track\'s name as viewers see it. Empty = the name in the replay.',
    'Range': 'How far ahead and behind other cars are shown.', 'To the side': 'How far to the left and right other cars are shown.',
    'Show from': 'How long before the event its card appears, and how long after it stays.', 'At least': 'Each card stays at least this long, so it can be read.',
    'How often': 'How many of the comments become jokes.', 'Language': 'The language of the second line under a joke.',
    'Lines': 'How many events the list shows.', 'Laps shown': 'How many laps fit on the timeline.', 'Track line': 'How thick the track is drawn.', 'Car dots': 'How big the cars are on the map.',
    'In the dot': 'What is written in each car\'s dot.', 'Turn': 'Turns the map, in degrees.', 'Cars shown': 'How many lines the timing tower has.', 'Row height': 'How high each line is.',
    'Gaps are': 'Live gaps move all along the lap. The others are exact, but only change when a car passes a sector line.',
    'Gaps': 'How exact the gaps are written: tenths, hundredths or thousandths of a second.', 'Lap times': 'The same for the last and the best lap.',
    'Names': 'How drivers\' names are written. The three letters can be changed under Cars….', 'Order': 'Each class on its own, or all cars in one list.',
    'Background': 'The colour behind it, and how solid it is: 0 % = see-through.', 'Title colour': 'The colour of the title.', 'Track colour': 'The colour of the track line.',
    'Number colour': 'The colour of the numbers.', 'Visibility': 'How solid the whole thing is: 100 % = fully there.', 'Round corners': 'How round the corners of the box are. 0 = square.',
    'Picture': 'The picture of this logo.',
}
COLUMN = {     # the timing tower's columns
    'Position': 'Place in the race, or in the class', 'Colour bar': 'A bar in the colour of the car\'s class', 'Car number': 'The number on the car', 'Driver': 'The driver\'s name', 'Class': 'The car\'s class',
    'Gap to leader': 'Time behind the leader', 'Gap to car ahead': 'Time behind the next car', 'Last lap': 'Time of the last lap', 'Best lap': 'The driver\'s fastest lap so far', 'Lap': 'Laps done',
    'Places gained': 'Places won or lost since the start', 'Pit stops': 'How many stops so far', 'Last stop: time stopped': 'How long the car stood still at its last stop',
    'Last stop: time in pit lane': 'How long it was in the pit lane at its last stop', 'In pit': 'A mark while the car is in the pits', 'Front wheel lost': 'A mark when a front wheel is gone',
    'Tyre type': 'The type of tyre on the car', 'Laps since stop': 'Laps since its last stop', 'Damage (from a recording)': 'A drawing of the car with its damage. Empty = no damage, or no recording of the same race',
    'Car intact % (as TinyPedal)': 'How much of the car is still whole, worked out as TinyPedal does', 
    'Tyres changed at each stop': 'Which tyres were changed at each stop',
}
# What counts as a control that needs a pop-up
KINDS = (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QPlainTextEdit, QSlider, QListWidget)


def put(w, tip):
    """A tip for a control that has none."""
    if tip and not w.toolTip():
        w.setToolTip(tip)
    return w


def name(w):
    """The text on a button without the sign in front of it; nothing for other controls."""
    return re.sub(r'^[^\w#]+', '', w.text()).strip() if isinstance(w, QAbstractButton) else ''


def missing(root):
    """The controls that still have no pop-up (for the test)."""
    # the text box inside a number box or a list box belongs to that box
    inner = lambda w: isinstance(w, QLineEdit) and isinstance(w.parentWidget(), (QAbstractSpinBox, QComboBox))
    return [w for w in root.findChildren(QWidget) if isinstance(w, KINDS) and not w.toolTip() and not inner(w) and not w.objectName().startswith(('qt_', 'Scroll'))
            and type(w).__name__ != 'QToolButton']


def sweep(root):
    """Give every control under root its pop-up. Once made it is left alone (it then begins with a tag), so this may run
    again and again. It goes over all widgets: with thousands of them that takes long, so call it for the new part only."""
    for w in root.findChildren(QWidget):
        if not isinstance(w, KINDS):
            continue
        tip, n = w.toolTip(), name(w)
        if not tip:
            tip = TIPS.get(w.text() if isinstance(w, QAbstractButton) else '') or TIPS.get(n) or ''
        if tip and not tip.startswith('<'):
            title = '<b>%s</b><br>' % html.escape(n) if len(n) > 2 and not n.startswith('#') else ''
            w.setToolTip('<qt>%s%s</qt>' % (title, html.escape(tip, False).replace('\n', '<br>')))


class Quick(QProxyStyle):
    """Pop-ups after a third of a second, and they stay until you have read them."""

    def styleHint(self, hint, option=None, widget=None, data=None):
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return 300
        if hint == QStyle.SH_ToolTip_FallAsleepDelay:
            return 0
        return super().styleHint(hint, option, widget, data)
