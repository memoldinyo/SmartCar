"""Explore the room without a map: look, turn to the most room, drive a little, repeat.

Runs only after an explicit start, slowly and for a limited time. It ends as soon
as someone stops it or drives manually, or when no browser is watching any more.

While looking around it searches for people, drives up to one and says hello.
"""
import threading
import time

from flask import jsonify, request

import battery_monitor
import drive_guard
import look_around
import motor_bench as motors
import people

SPEED = 28           # Percent. The stopping distance is measured at this speed.
CM_PER_SECOND = 20   # Measured on laminate at that speed.
LEG = 80             # Longest way without looking around again, in centimetres.
ROOM = 60            # A direction needs this much room.
RANGE = look_around.RANGE
NO_ECHO = 100        # Room assumed without an echo: possible, but a wall far away is better.
KEEP = 35            # Stay this far away from what was measured ahead,
KEEP_SIDE = 20       # and this far from what was measured beside the way.
SIDES = (124, 56)    # Slanted walls reflect too little straight ahead, so look beside it, too.
SHORTEST = 20        # Shorter legs are not worth it: look around again instead.
TURN_SPEED = 40      # Percent
TURN_MS, TURN_DEGREES = 120, 16   # One turning pulse, measured on laminate.
BACK_MS = 700        # About 14 cm, only over ground just driven.
MAX_BLOCKED = 3      # Turns without finding a way before giving up.
MINUTES = (1, 10)
LOW_BATTERY = 7.2    # Volts
WATCHER = 6          # Seconds without a status request before the car stops.
PROGRESS_AFTER, PROGRESS_CM = 1.5, 8
PERSON_KEEP = 80     # Stay this far away from people.
PERSON_LEG = 50      # Look for the person again after this way at the latest.
PERSON_AHEAD = 12    # Degrees the person may be beside the way.
PERSON_STEPS = 14    # Turns and legs to one person before giving up.
HELLO = 5            # Seconds to stand in front of the person.
IGNORE, IGNORE_LOST = 60, 20   # Seconds without searching after a greeting or a lost person.
UP = 15              # Camera height for the face of someone standing close.


class Finished(Exception):
    pass


state_lock = threading.Lock()
state = dict(running=False, action='', legs=0, cm=0, greeted=0, result='')
ends = watched = 0.0


def update(**values):
    with state_lock:
        state.update(values)


def snapshot():
    with state_lock:
        result = dict(state)
    result['remaining'] = max(0, round(ends-time.monotonic())) if result['running'] else 0
    return result


def alive():
    if motors.STOP.is_set():
        raise Finished('Erkunden gestoppt.')
    if time.monotonic()-watched > WATCHER:
        raise Finished('Erkunden beendet, weil keine Verbindung zum Dashboard mehr bestand.')


class LegWatch(drive_guard.Watch):
    """The automatic stop, plus: is anybody watching, and does the car get ahead?"""

    def __init__(self, direction, speed):
        super().__init__(direction, speed)
        self.begin = None
        self.seen = []

    def check(self):
        reason = super().check()
        if reason:
            return reason
        if time.monotonic()-watched > WATCHER:
            self.cause = 'alone'
            return 'Keine Verbindung zum Dashboard.'
        echo = drive_guard.echo
        if self.ahead and echo and time.monotonic()-echo[0] < .3:
            self.begin = self.begin or echo[0]
            self.seen.append(echo[1])
            # Something the ultrasonic sensor cannot see may hold the car. Slanted
            # surfaces make the distance jump, so only an unchanged one counts.
            if echo[0]-self.begin >= PROGRESS_AFTER:
                if max(self.seen)-min(self.seen) < PROGRESS_CM:
                    self.cause = 'stuck'
                    return 'Das Auto kommt nicht voran.'
                self.begin, self.seen = None, []
        return None


def go(direction, speed, duration):
    """Drive once. Returns the cause of an automatic stop, or ''."""
    alive()
    watch = LegWatch(direction, speed)
    motors.last_drive = time.monotonic()
    reason = motors.run_pulse(motors.drive_commands(direction, speed), duration, None, watch)
    alive()
    if watch.cause == 'sensor':
        raise Finished('Erkunden beendet. '+reason)
    return watch.cause if reason else ''


def pause(seconds):
    motors.STOP.wait(seconds)
    alive()


def turn(degrees):
    """Turn on the spot in short pulses, to the right for positive values."""
    left = abs(degrees)
    while left >= 6:
        step = min(left, TURN_DEGREES)
        duration = max(50, round(TURN_MS*step/TURN_DEGREES/10)*10)
        if go('rechts' if degrees > 0 else 'links', TURN_SPEED, duration):
            raise Finished('Erkunden beendet: Kein Boden beim Drehen. Bitte das Auto umsetzen.')
        left -= step
        pause(.2)


def choose(points, refused=False):
    """Direction with enough room, or None. A slight preference for straight ahead,
    unless the last check has just refused that way."""
    if any(p['state'] == 'fehler' for p in points):
        raise Finished('Erkunden beendet. Ultraschall liefert keine Messwerte.')
    best = None
    for point in points:
        if refused and abs(point['angle']-90) < 23:
            continue
        near = [p['cm'] or NO_ECHO for p in points if abs(p['angle']-point['angle']) < 23]
        beside = [p['cm'] or NO_ECHO for p in points if 23 < abs(p['angle']-point['angle']) < 46]
        room = min(near)
        # leg_length() would refuse a way with something close beside it.
        if room >= ROOM and min(beside) >= KEEP_SIDE+SHORTEST:
            score = min(room, 200)-abs(point['angle']-90)/3
            if best is None or score > best[0]:
                best = (score, point['angle'], room)
    return best and best[1:]


def leg_length(person=None):
    """Centimetres that are free ahead after turning, checked again from the new direction.

    With a person ahead: keep more distance. Clothes often give no echo, so the
    distance by the size in the picture counts as well.
    """
    scan = look_around.Scan(None)
    free = LEG
    for angle in (SIDES[0], 90, SIDES[1]):
        scan.turn_to('radar', angle)
        scan.wait(look_around.SETTLE)
        point = scan.measure(angle)
        if point['state'] == 'fehler':
            raise Finished('Erkunden beendet. Ultraschall liefert keine Messwerte.')
        if angle == 90 and person:
            person['cm'] = min(point['cm'] or RANGE, person['cm'])
            free = min(free, PERSON_LEG, person['cm']-PERSON_KEEP)
        else:
            free = min(free, (point['cm'] or NO_ECHO)-(KEEP if angle == 90 else KEEP_SIDE))
    return free


def back_off(degrees):
    update(action='Setzt zurück')
    go('zurück', SPEED, BACK_MS)
    pause(.3)
    if any(drive_guard.tracking()):
        raise Finished('Erkunden beendet: Kein Boden unter dem Auto. Bitte das Auto umsetzen.')
    update(action='Dreht um')
    turn(degrees)


def drive(length):
    """Drive ahead. Returns the cause of an automatic stop and the seconds driven."""
    cause = go('vor', SPEED, round(length/CM_PER_SECOND*100)*10)
    driven = motors.last_run
    with state_lock:
        state['legs'] += driven > .3
        state['cm'] += round(driven*CM_PER_SECOND)
    if cause in ('edge', 'stuck'):
        if driven < BACK_MS/1000:
            raise Finished('Erkunden beendet: '+('Kein Boden' if cause == 'edge' else 'Das Auto steckt fest')
                           + '. Bitte das Auto umsetzen.')
        back_off(135)
    return cause, driven


def in_time():
    alive()
    if time.monotonic() >= ends:
        raise Finished('Zeit abgelaufen.')


def find_again(scan, finder, side, close):
    """The person after a turn or a leg: ahead, then where the turn may have fallen short."""
    views = [(90, look_around.TILT), (90+side*40, look_around.TILT), (90, UP), (90-side*40, look_around.TILT)]
    if close:
        views = [views[2], views[0], *views[1::2]]
    for direction, tilt in views:
        in_time()
        found, hits, frames = scan.glance(direction, tilt, finder)
        if found:
            person = min(found, key=lambda p: (not p['waving'], abs(p['angle']-90)))
            return dict(person, cm=people.distance(frames, hits, tilt))
    return None


def approach(person, camera, finder):
    """Turn and drive to a person in short legs. True after a greeting, False if lost."""
    scan = look_around.Scan(camera)
    close = False
    camera.acquire()
    try:
        for _ in range(PERSON_STEPS):
            look_around.on_found()
            side = 1 if person['angle'] >= 90 else -1
            if abs(person['angle']-90) > PERSON_AHEAD:
                update(action='Dreht sich zu einem Menschen')
                turn(person['angle']-90)
            elif person.get('cm'):  # Only known after a look straight ahead.
                update(action='Fährt zu einem Menschen')
                length = leg_length(person)
                close = person['cm'] < 2*PERSON_KEEP
                if length < SHORTEST:
                    return hello()
                if drive(length)[0] == 'obstacle':
                    return hello()
            update(action='Sucht den Menschen')
            person = find_again(scan, finder, side, close)
            if person is None:
                # Too close for the camera, or gone: greet only in the first case.
                return hello() if close else False
        return hello()
    finally:
        camera.release()
        scan.back(None)


def hello():
    update(action='Sagt Hallo')
    look_around.on_found()
    with state_lock:
        state['greeted'] += 1
    pause(HELLO)
    return True


def look(camera, recording, finder=None):
    """Distances and, unless the camera is needed otherwise, people in the half circle."""
    look_around.update(step=0, points=[], people=[], best=None, several=False, room=None, camera='', error='', finished=None)
    if camera is None or recording['active'] or camera.settings.get()['paused']:
        points = look_around.Scan(None).distances()
        look_around.update(best=look_around.widest(points))
    else:
        points = look_around.Scan(camera).run(exploring=True, finder=finder)
    look_around.update(finished=time.monotonic())
    return points


def run(camera, recording, finder):
    blocked, refused = 0, False
    search_from = 0
    while True:
        in_time()
        battery = battery_monitor.snapshot()
        if not battery['online']:
            raise Finished('Erkunden beendet, weil die Akkuspannung nicht gemessen wird.')
        if battery['voltage'] < LOW_BATTERY:
            raise Finished('Erkunden beendet, der Akku ist schwach.')
        update(action='Sieht sich um')
        search = finder if time.monotonic() >= search_from else None
        points = look(camera, recording, search)
        found = look_around.snapshot()['people'] if search else []
        if found:
            greeted = approach(min(found, key=lambda p: (not p['waving'], abs(p['angle']-90))), camera, finder)
            search_from = time.monotonic()+(IGNORE if greeted else IGNORE_LOST)
            blocked, refused = 0, False
            if greeted:
                update(action='Dreht um')
                turn(120)
            continue
        way = choose(points, refused)
        refused = False
        if not way:
            blocked += 1
            if blocked > MAX_BLOCKED:
                raise Finished('Erkunden beendet: Kein freier Weg gefunden.')
            left, right = (sum(p['cm'] or NO_ECHO for p in side) for side in (points[:4], points[5:]))
            update(action='Dreht um')
            turn(120 if right >= left else -120)
            continue
        angle, _ = way
        update(action='Dreht sich')
        turn(angle-90)
        update(action='Prüft den Weg')
        length, driven = leg_length(), 0
        refused = length < SHORTEST
        if not refused:
            update(action='Fährt')
            driven = drive(length)[1]
        # An obstacle at once means the turn missed the gap: count it like a blocked look.
        blocked = 0 if driven > .3 else blocked+1
        if blocked > MAX_BLOCKED:
            raise Finished('Erkunden beendet: Kein freier Weg gefunden.')
        pause(.2)


def work(log, camera, recording):
    global ends
    result = ''
    finder = people.Finder() if camera else None
    look_around.on_search(True)
    try:
        run(camera, recording, finder)
    except look_around.Cancelled as exc:
        result = ('Erkunden gestoppt.' if motors.STOP.is_set()
                  else str(exc).replace('Rundumblick', 'Erkunden'))
    except Finished as exc:
        result = str(exc)
    except Exception:
        log.exception('Erkunden')
        result = 'Erkunden fehlgeschlagen. Dienstprotokoll prüfen.'
    finally:
        try:
            # Look ahead again unless someone else has just taken the sensor.
            look_around.servo.face_front()
        except Exception:
            log.exception('Ultraschallservo')
        look_around.on_search(False)
        if finder:
            finder.close()
        # Before the release: afterwards the next start may already have set its state.
        update(running=False, action='', result=result)
        drive_guard.moving.clear()
        motors.busy, motors.yields = '', False
        motors.LOCK.release()


def register(app, camera=None, recording=None):
    @app.route('/explore', methods=['GET', 'POST'])
    def explore():
        global ends, watched
        if request.method == 'GET':
            watched = time.monotonic()
            return jsonify(ok=True, **snapshot(), look=look_around.snapshot())
        body = request.get_json(silent=True)
        op = body.get('op') if isinstance(body, dict) else None
        if op == 'stop':
            if snapshot()['running']:
                motors.STOP.set()
            return jsonify(ok=True, **snapshot(), look=look_around.snapshot())
        minutes = body.get('minutes') if op == 'start' else None
        if type(minutes) is not int or not MINUTES[0] <= minutes <= MINUTES[1]:
            return jsonify(ok=False, error=f'Dauer von {MINUTES[0]} bis {MINUTES[1]} Minuten wählen.'), 400
        if not drive_guard.enabled:
            return jsonify(ok=False, error='Zuerst den automatischen Stopp einschalten.'), 409
        if not motors.LOCK.acquire(False):
            return jsonify(ok=False, error=motors.busy or 'Fahrbefehl läuft.'), 409
        try:
            look_around.load('radar')
            motors.drive_commands('vor', SPEED)
            motors.STOP.clear()
            motors.busy, motors.yields = 'Das Auto erkundet gerade. Zuerst stoppen.', True
            drive_guard.moving.set()
            watched = time.monotonic()
            ends = watched+minutes*60
            update(running=True, action='Startet', legs=0, cm=0, greeted=0, result='')
            threading.Thread(target=work, args=(app.logger, camera, recording), name='explore', daemon=True).start()
        except Exception as exc:
            drive_guard.moving.clear()
            motors.busy, motors.yields = '', False
            motors.LOCK.release()
            update(running=False)
            if isinstance(exc, ValueError):
                return jsonify(ok=False, error=str(exc)), 400
            raise
        return jsonify(ok=True, **snapshot(), look=look_around.snapshot())
