"""The limits of the Race director tab. This is a Python file and yours to change: the numbers in SETTINGS and the function notes().

Studio finds the incidents and measures them (core/incidents.py). This file says what is worth pointing out. It blames nobody and gives no verdict: that is up
to the race director. Keep your own copy under another name; Standard.py is replaced by a new version of Studio as long as you have not changed it. After
a change press "Search again".

None of the numbers is from a rule book. Leagues differ: put yours here."""

SETTINGS = {
    # --- the piece of the race that is shown
    'BEFORE': 5.0,           # s shown before the incident
    'AFTER': 5.0,            # s shown after it
    'JOIN': 2.0,             # s: contacts that share a car, and passes of the same cars, this close together are one incident

    # --- contacts
    'OVERLAP': 0.5,          # share of the other car's length: with less than this alongside when the other turns in, it is pointed out.
                             # 0 = nose at its tail, 0.5 = nose at its middle (about where the driver sits), 1 = nose level with its nose
    'TURN_IN': 30.0,         # % of the most a driver steers in a bend: the first moment above this is the turn-in
    'TURN_SECS': 3.0,        # s after that turn-in in which a contact still has to do with it. Later both have been in the bend for long (an oval)
    'BEST_SECS': 1.0,        # s before the turn-in: who was alongside by OVERLAP in this time and fell back: that is said too
    'APART': 1.0,            # m between the boxes at a recorded contact: from this on the positions do not carry it, and nothing is pointed out
    'WHEELBASE': 2.6,        # m, assumed: front axle past the other's rear axle = alongside

    # --- overtakes
    'NEAR': 5.0,             # m between the boxes: past on the inside after the turn-in is only pointed out when they came this close
    'SLOW': 40.0,            # km/h: a car that is passed with this much more speed was in trouble, it was no fight

    # --- contacts that rF2 did not record ("possible"): the boxes overlap by this much AND a car changes speed or direction this suddenly.
    # Measured in 4 races, away from every hit: 99.9 % of all readings are below 18 m/s2 and 44 degrees/s
    'OVERLAP_M': 0.3,        # m
    'JOLT_SPEED': 20.0,      # m/s2
    'JOLT_TURN': 45.0,       # degrees/s

    # --- weaving: moves to one side and the other on a straight, measured from the driver's own usual line
    'WEAVE_BEHIND': 25.0,    # m: a car this close behind (from middle to middle)
    'WEAVE_MOVE': 2.0,       # m: a move sideways counts from this on
    'WEAVE_SECS': 6.0,       # s: all the moves within this time. Slower than that is how anybody drifts along a straight
    'WEAVE_ALONE': 5.0,      # times an hour: a driver who does the same this often with nobody behind just drives like that, it says nothing
    'WEAVE_TURNS': 2,        # changes of direction that are pointed out. One move and back to the racing line is 1
    'WEAVE_KMH': 80.0,       # km/h: slower than this nothing is weaving

    # --- off the racing line: where the cars of this race drive when they have room. Alone on the road 90 % of all readings are within 1.3 to 2.4 m of it,
    # 99 % within 3 to 4.3 m on most tracks
    'LINE_OFF': 4.0,         # m beside it, as long as the bar on the page was never moved
    'LINE_SECS': 0.6,        # s it lasts at least
    'LINE_BEHIND': 25.0,     # m: a car this close behind (from middle to middle). With nobody near it is not listed

    # --- moving over while braking
    'BRAKE_PCT': 20.0,       # % brake
    'BRAKE_MOVE': 1.0,       # m
    'BRAKE_BEHIND': 12.0,    # m: a car this close behind

    # --- the size of cars, m: word in the car's class or name: (width, length). No file has the real size. A word that is not here: Studio's table
    # by class (GT3 2.0 x 4.6, touring car 1.8 x 4.3, formula 1.8 x 5.0 ...), else 2.0 x 4.6
    'SIZES': {
        'FORMULA FORD': (1.7, 3.9),
        'GP3': (1.85, 4.55),
    },
}


def notes(p, i, S):
    """What is worth pointing out in one finding: [(a few words for the list, the fact in one sentence with its numbers)]. No verdict, and no word about who is to
    blame: the same kind of sentence whoever it is about. p: the finding, a dictionary; all its names are explained at measure() in core/incidents.py. A value
    that cannot be told is None. p['names']: {car: driver}. i: the whole incident. An empty list = nothing to point out; it is still in the list under "All"."""
    out = []
    say = lambda words, text: out.append((words, text))
    back, front = p['attacker'], p['defender']                  # who was behind 1.5 s before (a pass: who goes by), and the other
    who = lambda c: p['names'].get(c, 'a car')
    beside = lambda v: 'was not alongside' if v < .005 else 'was alongside %.0f %% of' % (100 * min(v, 1))
    room = lambda c: '%.1f m of road' % p['room'][c] if p['room'][c] >= 0 else 'no road'

    if p['kind'] == 'contact':
        v = p['closing']
        fast = 'at a speed that cannot be told' if v is None else 'not closing' if v < -.5 else 'closing at %.0f km/h' % abs(v)
        if p['hitter'] is not None:
            say('Front to rear', 'the front of %s touched the rear of %s, by rF2\'s record, %s' % (who(p['hitter']), who(p['b'] if p['hitter'] == p['a'] else p['a']), fast))
        elif p['tail']:
            say('In line', '%s was in line behind %s, by the positions, %s' % (who(back), who(front), fast))
        for _, words, text in p['state']:                       # sliding, nearly standing still ...: either car, in the same words
            say(words, text)
        if p.get('guess'):
            say('Other car not recorded', 'rF2 recorded only %s; %s was the nearest car' % (who(p['a']), who(p['b'])))
        if p['bend'] and p['overlap'] is not None and p['overlap'] < S['OVERLAP'] and 0 <= p['t'] - p['turn_t'] <= S['TURN_SECS']:
            say('Overlap at the turn-in', '%s %s %s when %s turned in, %.1f s before the contact%s' % (who(back), beside(p['overlap']), who(front), who(front), p['t'] - p['turn_t'],
                '; it had been %.0f %% shortly before' % (100 * min(p['best'], 1)) if p['best'] is not None and p['best'] >= S['OVERLAP'] else ''))
        for c in p['room']:
            if p['room'][c] < p['width'][c]:
                say('Little room', '%s beside %s at the contact, a car about %.1f m wide' % (room(c), who(c), p['width'][c]))

    elif p['kind'] == 'possible':
        say('Not in rF2\'s record', 'the boxes overlap by %s and a car jolts (limits %.1f m; %.0f m/s2 or %.0f degrees/s). rF2 recorded no contact'
            % ('%.1f m' % -p['gap'] if p['gap'] is not None else 'some', S['OVERLAP_M'], S['JOLT_SPEED'], S['JOLT_TURN']))

    elif p['kind'] in ('pass', 'lapping', 'side by side'):
        # past a car that was not racing any more (it had spun ...) none of this says anything; the summary tells what had happened to it
        if p['trouble']:
            return out
        if back in p['off'] and p['off'][back][0] <= p['t'] and not p['wild'] and p['kind'] != 'side by side':
            say('Off the track', '%s had all four wheels up to %.1f m past the edge from %+.1f to %+.1f s (0 = level)%s' % (who(back), p['off'][back][2], p['off'][back][0] - p['t'], p['off'][back][1] - p['t'],
                '; %s had the place back after %.1f s' % (who(front), p['back']) if p['back'] is not None else ''))
        if front in p['off'] and p['along'] is not None and p['off'][front][0] >= p['along'] and front in p['room'] and p['room'][front] < p['width'][front]:
            say('Off beside the other', '%s went off the track at %+.1f s with %s alongside; the least room before that was %s, a car about %.1f m wide' % (who(front), p['off'][front][0] - p['t'], who(back), room(front), p['width'][front]))
        # it only got alongside after the other had turned in, on the inside
        if (not p['wild'] and p['bend'] and p['side'] == 'inside' and p['overlap'] is not None and p['overlap'] < S['OVERLAP'] and p['turn_t'] < p['t'] < p['turn_t'] + 1.5
                and (p['best'] is None or p['best'] < S['OVERLAP']) and p['gap'] is not None and p['gap'] <= S['NEAR']):
            say('Alongside after the turn-in', '%s went by on the inside, and %s %s when %s turned in' % (who(back), beside(p['overlap']), who(front), who(front)))
        if p['touched'] is not None and p['kind'] == 'pass':
            say('Contact before', 'these two %s a contact %.1f s before' % ('probably had' if p['touched_guess'] else 'had', p['touched']))

    elif p['kind'] == 'offline':
        say('Off the racing line', '%s was up to %.1f m to the %s of the racing line, with %s %.0f m behind%s' % (who(p['a']), abs(p['metres']), 'right' if p['metres'] > 0 else 'left', who(p['b']), p['behind'],
            '; it left the line to the side on which %s was' % who(p['b']) if p['towards'] else ''))
        if p['lift']:
            say('Lift behind', '%s went from %.0f to %.0f %% throttle %.1f s after %s left the line' % (who(p['b']), p['lift'][1], p['lift'][2], p['lift'][0] - p['left'], who(p['a'])))

    elif p['kind'] == 'weave':
        if p.get('moves') and (p.get('alone') or 0) >= S['WEAVE_ALONE']:
            pass                                 # as often with nobody behind: the summary says how often
        elif p.get('moves'):
            say('Changes of direction', '%s changed direction %d times on a straight, each move %.1f m or more, with %s %.0f m behind' % (who(p['a']), len(p['moves']) - 1, S['WEAVE_MOVE'], who(p['b']), p['behind']))
        else:
            say('Move while braking', '%s moved %.1f m to the side of %s behind it, with the brake on' % (who(p['a']), p['braking'], who(p['b'])))
    return out
