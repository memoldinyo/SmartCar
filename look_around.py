"""Look around while standing: ultrasonic distances and people in a half circle.

Angles run from 0 (left) over 90 (ahead) to 180 (right), like in the dashboard.
"""
import json
import math
import threading
import time

from flask import jsonify, request

import drive_guard
import extras
import motor_bench as motors
import radar_servo as servo
import wave_gesture

# Camera direction and the ultrasonic directions measured meanwhile.
STOPS = ((0, (0, 22.5)), (45, (45, 67.5)), (90, (90,)), (135, (112.5, 135)), (180, (157.5, 180)))
ANGLES = [angle for _, radar in STOPS for angle in radar]
TILT = 40            # Between "Hoch" (0) and "Mitte" (90): sees standing people from the floor.
SETTLE = .3          # Seconds until a servo stands still after its last pulse.
WATCH = 2.5          # Seconds to watch each camera direction, long enough for three waves.
GLANCE = 1.2         # While exploring: long enough to see a person.
MODEL_WAIT = 8       # Seconds the pose model may take for its first answer.
RANGE = 400
FOCAL = 550/640      # Focal length in picture widths, measured with the calibration tape.
SAME_PERSON = 12     # Degrees


class Cancelled(Exception):
    pass


recognise = features = None  # Set by rooms.py.
on_search = on_found = lambda *a: None  # Set by greeting.py: what the display shows.


state_lock = threading.Lock()
state = dict(running=False, step=0, total=len(STOPS), points=[], people=[], best=None,
             several=False, room=None, camera='', error='', finished=None)


def update(**values):
    with state_lock:
        state.update(values)


def snapshot():
    with state_lock:
        result = dict(state)
    done = result.pop('finished')
    # Once the car has moved, the picture no longer fits its position.
    result['outdated'] = done is not None and motors.last_drive > done
    return result


def load(axis):
    path = servo.AXES[axis][1]
    points = json.loads(path.read_text()) if path.exists() else {}
    names = servo.AXES[axis][2]
    if not isinstance(points, dict) or any(type(points.get(name)) is not int for name in names):
        raise ValueError('Zuerst Links, Mitte und Rechts für Ultraschall und Kamera speichern.')
    return points


def pulse_at(points, names, angle):
    start, center, end = (points[name] for name in names)
    if angle <= 90:
        return round(start+(center-start)*angle/90)
    return round(center+(end-center)*(angle-90)/90)


def picture_angle(camera, x):
    """Direction of a horizontal picture position (0 to 1)."""
    return camera + math.degrees(math.atan((x-.5)/FOCAL))


def add_person(people, angle, waving, by=None):
    for person in people:
        if abs(person['angle']-angle) < SAME_PERSON:
            person['waving'] |= waving
            break
    else:
        person = dict(angle=round(angle), waving=waving)
        people.append(person)
    if by and by not in person.setdefault('by', []):
        person['by'].append(by)


def find_people(frames, camera):
    """People in at least half of the frames. Frames are (target, poses)."""
    groups = []
    for _, poses in frames:
        for pose in poses:
            angle = picture_angle(camera, pose.x)
            for group in groups:
                if abs(sum(group)/len(group)-angle) < SAME_PERSON:
                    group.append(angle)
                    break
            else:
                groups.append([angle])
    people = []
    for group in groups:
        if len(group) >= max(3, len(frames)/2):
            add_person(people, sum(group)/len(group), False)
    for target, _ in frames:
        if target:
            left, _, right, _ = target[1]
            add_person(people, picture_angle(camera, (left+right)/2), True)
    return people


def widest(points, no_echo=RANGE):
    """Direction with the most room, counting the neighbours because the car is wide."""
    room = [None if p['state'] == 'fehler' else p['cm'] or no_echo for p in points]
    choices = []
    for i, point in enumerate(points):
        near = room[max(0, i-1):i+2]
        if None not in near:
            choices.append((min(near), -abs(point['angle']-90), point['angle']))
    if not choices:
        return None
    cm, _, angle = max(choices)
    return dict(angle=angle, cm=cm)


class Scan:
    def __init__(self, camera):
        self.camera = camera
        self.points = {axis: load(axis) for axis in ('radar', 'pan')}
        try:
            self.points['tilt'] = load('tilt')
        except ValueError:
            pass  # Without calibration the camera keeps its height.
        self.sent = {}
        self.frames = None  # New results of the pose model while the camera stands still.

    def wait(self, seconds):
        """Pause, but collect camera results meanwhile and end on a stop command."""
        end = time.monotonic()+seconds
        while True:
            if motors.STOP.wait(max(0, min(.03, end-time.monotonic()))):
                raise Cancelled('Rundumblick abgebrochen.')
            if self.frames is not None:
                result = wave_gesture.viewer.latest()
                if result and (not self.frames or self.frames[-1][0] != result[0]):
                    self.frames.append(result)
            if time.monotonic() >= end:
                return

    def check(self):
        self.wait(0)
        if any(servo.last_commands.get(axis) != value for axis, value in self.sent.items()):
            raise Cancelled('Rundumblick beendet, weil ein Servo verstellt wurde.')

    def turn(self, axis, value):
        pin = servo.AXES[axis][0]
        with servo.LOCK:
            self.check()
            servo.move_axis(axis, value, pin, self.points[axis])
            self.sent[axis] = value

    def turn_to(self, axis, angle):
        self.turn(axis, pulse_at(self.points[axis], servo.AXES[axis][2], angle))

    def measure(self, angle):
        """Median of three measurements. The first may have begun while turning."""
        values, last, end = [], drive_guard.measured, time.monotonic()+2
        while len(values) < 4 and time.monotonic() < end:
            self.wait(.01)
            now, echo = drive_guard.measured, drive_guard.echo
            if now != last:
                last = now
                values.append(echo[1] if echo and echo[0] == now else None)
        values = values[1:]
        found = sorted(v for v in values if v is not None)
        if len(values) < 3:
            return dict(angle=angle, cm=None, state='fehler')
        if len(found) < 2:
            return dict(angle=angle, cm=None, state='kein echo')
        return dict(angle=angle, cm=round(found[len(found)//2]), state='ok')

    def distances(self):
        """Only the ultrasonic half circle, without the camera."""
        points = []
        for angle in ANGLES:
            self.turn_to('radar', angle)
            self.wait(SETTLE)
            points.append(self.measure(angle))
            update(points=list(points))
            if points[-1]['state'] == 'fehler':
                break  # No need to wait for the same failure in every direction.
        return points

    def found(self, frames, direction, finder):
        """People in one camera direction by pose, face and object model."""
        people = []
        for person in find_people([(target, poses) for _, _, target, poses in frames], direction):
            add_person(people, person['angle'], person['waving'], 'Winken' if person['waving'] else 'Körper')
        hits = finder.look(self.camera)
        for x, by, _ in hits:
            add_person(people, picture_angle(direction, x), False, by)
        self.wait(0)
        return people, hits

    def glance(self, direction, tilt, finder):
        """One short look. Returns the people there and the pose results and hits behind it."""
        old_mode, extras.mode = extras.mode, 'wave'
        try:
            self.frames = None
            if 'tilt' in self.points and self.sent.get('tilt') != pulse_at(self.points['tilt'], servo.AXES['tilt'][2], tilt):
                self.turn_to('tilt', tilt)
            if self.sent.get('pan') != pulse_at(self.points['pan'], servo.AXES['pan'][2], direction):
                self.turn_to('pan', direction)
            self.wait(SETTLE)
            wave_gesture.viewer.reset()
            self.frames = frames = []
            begin = time.monotonic()
            while not frames and time.monotonic() < begin+MODEL_WAIT/2:
                self.wait(.05)
            self.wait(GLANCE)
            self.check()
            return (*self.found(list(frames), direction, finder), list(frames))
        finally:
            self.frames = None
            if extras.mode == 'wave':
                extras.mode = old_mode
                extras.vision_info = ''

    def run(self, exploring=False, finder=None):
        """With a finder: end as soon as a person is found."""
        watch = GLANCE if exploring else WATCH
        points, people, several, seen, views = [], [], False, 0, []
        old_tilt = servo.last_commands.get('tilt')
        old_mode = extras.mode
        paused = self.camera.settings.get()['paused']
        if not paused:
            self.camera.acquire()
            extras.mode = 'wave'
        try:
            if 'tilt' in self.points and not paused:
                self.turn_to('tilt', TILT)
            for step, (direction, radar) in enumerate(STOPS, 1):
                update(step=step)
                if not paused:
                    self.frames = None
                    self.turn_to('pan', direction)
                    self.wait(SETTLE)
                    wave_gesture.viewer.reset()
                    self.frames = frames = []
                    begin = time.monotonic()
                for angle in radar:
                    self.turn_to('radar', angle)
                    self.wait(SETTLE)
                    points.append(self.measure(angle))
                    update(points=list(points))
                    if exploring and points[-1]['state'] == 'fehler':
                        raise Cancelled('Rundumblick beendet. Ultraschall liefert keine Messwerte.')
                if not paused:
                    # The ultrasonic sensor has used part of the time: count from the first picture.
                    while not frames and time.monotonic() < begin+(MODEL_WAIT if step == 1 else watch):
                        self.wait(.05)
                    if frames:
                        self.wait(max(0, frames[0][0]+watch-time.monotonic()))
                    seen += len(frames)
                    picture = self.camera.photo() if features else None
                    if picture:
                        views.append(features(picture))
                    several |= any(info.startswith('Mehrere winken') for _, info, _, _ in frames)
                    if finder:
                        people = self.found(list(frames), direction, finder)[0]
                    else:
                        for person in find_people([(target, poses) for _, _, target, poses in frames], direction):
                            add_person(people, person['angle'], person['waving'])
                    people.sort(key=lambda p: p['angle'])
                    update(people=[dict(p) for p in people],
                           several=several or sum(p['waving'] for p in people) > 1)
                self.check()
                if finder and people:
                    return points
            if views:
                update(room=recognise(views, self.check))
            update(best=widest(points), camera='Kamera pausiert, nur Abstände gemessen.' if paused
                   else '' if seen else 'Kein Ergebnis der Personenerkennung.')
        finally:
            if not paused:
                self.camera.release()
                if extras.mode == 'wave':
                    extras.mode = old_mode
                    wave_gesture.viewer.reset()
                    extras.vision_info = ''
            self.back(old_tilt)
        return points

    def back(self, old_tilt):
        """Look ahead again, except for a servo someone else has moved meanwhile."""
        for axis in ('radar', 'pan', 'tilt'):
            if axis not in self.sent:
                continue
            target = self.points[axis]['Mitte']
            if axis == 'tilt' and old_tilt is not None:
                target = old_tilt
            with servo.LOCK:
                if servo.last_commands.get(axis) in (None, self.sent[axis]):
                    servo.move_axis(axis, target, servo.AXES[axis][0], self.points[axis])


def work(scan, log):
    error = ''
    on_search(True)
    try:
        scan.run()
    except Cancelled as exc:
        error = str(exc)
    except Exception:
        log.exception('Rundumblick')
        error = 'Rundumblick fehlgeschlagen. Dienstprotokoll prüfen.'
    finally:
        on_search(False)
        # Before the release: afterwards the next start may already have set its state.
        update(running=False, error=error, finished=time.monotonic())
        drive_guard.moving.clear()
        motors.busy = ''
        motors.LOCK.release()


def register(app, camera, recording):
    @app.route('/look-around', methods=['GET', 'POST'])
    def look_around():
        if request.method == 'GET':
            return jsonify(ok=True, **snapshot())
        body = request.get_json(silent=True)
        op = body.get('op') if isinstance(body, dict) else None
        if op == 'stop':
            if snapshot()['running']:
                motors.STOP.set()
            return jsonify(ok=True, **snapshot())
        if op != 'start':
            return jsonify(ok=False, error='Unbekannter Befehl'), 400
        if recording['active']:
            return jsonify(ok=False, error='Zuerst Aufnahme stoppen.'), 409
        # Holding the drive lock keeps the car standing until the scan is over.
        if not motors.LOCK.acquire(False):
            return jsonify(ok=False, error=motors.busy or 'Fahrbefehl läuft.'), 409
        try:
            scan = Scan(camera)
            motors.STOP.clear()
            motors.busy = 'Rundumblick läuft. Zuerst abbrechen.'
            drive_guard.moving.set()  # Measure at the faster rate.
            update(running=True, step=0, points=[], people=[], best=None, several=False,
                   room=None, camera='', error='', finished=None)
            threading.Thread(target=work, args=(scan, app.logger), name='look-around', daemon=True).start()
        except Exception as exc:
            drive_guard.moving.clear()
            motors.busy = ''
            motors.LOCK.release()
            update(running=False)
            if isinstance(exc, ValueError):
                return jsonify(ok=False, error=str(exc)), 400
            raise
        return jsonify(ok=True, **snapshot())
