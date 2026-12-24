"""Rough room outlines and recognising a room by its pictures.

Only picture features (points and descriptors) and distances are stored, no pictures.
The outline is measured from one place. It has no position of the car in it.
"""
import json
import re
import secrets
import threading
import time
from pathlib import Path

import cv2
from flask import jsonify, request
import numpy as np

import drive_guard
import extras
import look_around
import motor_bench as motors

FOLDER = Path(__file__).with_name('.smartcar-rooms')
MAX_ROOMS, MAX_CAPTURES = 10, 3   # Several captures help with day and night.
WIDTH = 640
FEATURES = 500
# Measured in a dim room from two places: views of the same
# thing share 11 to 65 points, views of different things up to 8.
MATCH = 10
CONTRAST = 6         # Dim room at least 19, camera noise alone at most 3.
SURE_VIEWS, SURE_POINTS = 2, 30
TURN_SPEED, TURN_MS, TURN_GUESS = 40, 120, 14
TURN_PULSES = 20

state_lock = threading.Lock()
files_lock = threading.Lock()
state = dict(running=False, action='', step=0, total=2*len(look_around.STOPS), error='', done='')


def update(**values):
    with state_lock:
        state.update(values)


def snapshot():
    with state_lock:
        return dict(state)


# Pictures

def features(jpeg):
    """(points, descriptors) of one picture, scaled to the same width."""
    grey = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    height, width = grey.shape
    if width != WIDTH:
        grey = cv2.resize(grey, (WIDTH, round(height*WIDTH/width)))
    # The room is dark and the picture noisy: smooth first, then raise the contrast.
    grey = cv2.GaussianBlur(grey, (0, 0), 1.2)
    points = found = None
    if grey.std() >= CONTRAST:  # Otherwise the noise would be taken for features.
        grey = cv2.createCLAHE(4, (8, 8)).apply(grey)
        points, found = cv2.ORB_create(FEATURES, fastThreshold=7).detectAndCompute(grey, None)
    if found is None:
        return np.zeros((0, 2), np.float32), np.zeros((0, 32), np.uint8)
    return np.float32([p.pt for p in points]), found


def common(first, second):
    """Points of both pictures that fit one common change of view."""
    (points, found), (others, wanted) = first, second
    if len(found) < 8 or len(wanted) < 8:
        return None
    pairs = {}
    for match in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(found, wanted, k=2):
        if len(match) == 2 and match[0].distance < .8*match[1].distance:
            best = pairs.get(match[0].trainIdx)
            if best is None or match[0].distance < best.distance:
                pairs[match[0].trainIdx] = match[0]
    if len(pairs) < 6:
        return None
    a = points[[m.queryIdx for m in pairs.values()]]
    b = others[[m.trainIdx for m in pairs.values()]]
    change, fits = cv2.findHomography(a, b, cv2.RANSAC, 8)
    if change is None or not .2 < np.linalg.det(change[:2, :2]) < 5:
        return None
    fits = fits.ravel().astype(bool)
    return a[fits], b[fits]


def turned(first, second, least=8):
    """Degrees the camera has turned to the right between two pictures, or None."""
    both = common(first, second)
    if both is None or len(both[0]) < least:
        return None
    a, b = (np.degrees(np.arctan((p[:, 0]/WIDTH-.5)/look_around.FOCAL)) for p in both)
    return float(np.median(a-b))


def score(views, capture, check=lambda: None):
    """(pictures that match, matching points) of some views against one capture."""
    hits = points = 0
    for view in views:
        check()
        best = 0
        for stored in capture['views']:
            both = common(view, stored)
            best = max(best, len(both[0]) if both else 0)
        if best >= MATCH:
            hits += 1
            points += best
    return hits, points


def recognise(views, check=lambda: None):
    """Name of the room and whether that is certain. None without any room to compare."""
    ranking = []
    for room in load_all():
        ranking.append((*max((score(views, capture, check) for capture in room['captures']),
                             key=lambda s: s[1]), room['name']))
    if not ranking:
        return None
    ranking.sort(key=lambda r: r[1], reverse=True)
    hits, points, name = ranking[0]
    second = ranking[1][1] if len(ranking) > 1 else 0
    if not hits or points < 1.5*second:
        return dict(name='', sure=False)
    return dict(name=name, sure=hits >= SURE_VIEWS and points >= SURE_POINTS and points >= 2*second)


# Files

def load(path):
    with np.load(path, allow_pickle=False) as data:
        info = json.loads(str(data['info']))
        for i, capture in enumerate(info['captures']):
            capture['views'] = [(data[f'points_{i}_{k}'], data[f'found_{i}_{k}'])
                                for k in range(capture.pop('count'))]
    return dict(info, id=path.stem)


def load_all():
    with files_lock:
        rooms = []
        for path in sorted(FOLDER.glob('*.npz')) if FOLDER.is_dir() else ():
            try:
                rooms.append(load(path))
            except Exception as exc:
                print('Raum nicht lesbar:', path.name, type(exc).__name__, flush=True)
        return rooms


def save(room):
    arrays, captures = {}, []
    for i, capture in enumerate(room['captures']):
        captures.append(dict(when=capture['when'], points=capture['points'], count=len(capture['views'])))
        for k, (points, found) in enumerate(capture['views']):
            arrays[f'points_{i}_{k}'], arrays[f'found_{i}_{k}'] = points, found
    info = json.dumps(dict(name=room['name'], captures=captures))
    with files_lock:
        FOLDER.mkdir(mode=0o700, exist_ok=True)
        path = FOLDER/(room['id']+'.npz')
        tmp = path.with_suffix('.tmp')
        with tmp.open('wb') as file:
            np.savez_compressed(file, info=np.array(info), **arrays)
        tmp.replace(path)


def listing():
    return [dict(id=room['id'], name=room['name'], captures=len(room['captures']),
                 when=room['captures'][-1]['when'], points=room['captures'][-1]['points'])
            for room in load_all()]


# Capture

def outline(front, back, turn):
    """Both half circles in one: angle 0 is ahead at the start, clockwise."""
    found = {}
    for points, base in ((front, -90), (back, turn-90)):
        for point in points:
            if point['state'] == 'fehler':
                continue
            angle = round(base+point['angle']) % 360
            near = next((a for a in found if min((a-angle) % 360, (angle-a) % 360) < 8), None)
            if near is None:
                found[angle] = point['cm']
            elif point['cm'] is not None:
                found[near] = min(point['cm'], found[near] or point['cm'])
    return [dict(angle=angle, cm=found[angle]) for angle in sorted(found)]


class Capture:
    def __init__(self, camera):
        self.camera = camera
        self.scan = look_around.Scan(None)

    def picture(self):
        jpeg = self.camera.photo()
        self.scan.wait(0)
        if jpeg is None:
            raise look_around.Cancelled('Kein Kamerabild. Kamera prüfen.')
        return features(jpeg)

    def half_circle(self, first_step):
        views, points = [], []
        for step, (direction, radar) in enumerate(look_around.STOPS, first_step):
            update(step=step)
            self.scan.turn_to('pan', direction)
            for angle in radar:
                self.scan.turn_to('radar', angle)
                self.scan.wait(look_around.SETTLE)
                points.append(self.scan.measure(angle))
            views.append(self.picture())
        return views, points

    def turn_round(self):
        """Turn by 180 degrees, following the pictures. Returns the measured degrees."""
        self.scan.turn_to('pan', 90)
        self.scan.wait(look_around.SETTLE)
        before, total, steps = self.picture(), 0, []
        for _ in range(TURN_PULSES):
            watch = drive_guard.Watch('rechts', TURN_SPEED)
            motors.last_drive = time.monotonic()
            reason = motors.run_pulse(motors.drive_commands('rechts', TURN_SPEED), TURN_MS, None, watch)
            if reason:
                raise look_around.Cancelled('Drehen gestoppt. '+reason)
            self.scan.wait(.3)
            after = self.picture()
            step = turned(before, after)
            if step is not None and 2 < step < 40:
                steps.append(step)
            else:
                step = float(np.median(steps)) if steps else TURN_GUESS
            total += step
            before = after
            if total > 172:
                break
        return total

    def run(self):
        """One capture: views and outline."""
        mode = extras.mode
        extras.mode = 'normal'  # No markings in the pictures.
        self.camera.acquire()
        try:
            if 'tilt' in self.scan.points:
                self.scan.turn_to('tilt', look_around.TILT)
            update(action='Erfasst die erste Hälfte')
            views, front = self.half_circle(1)
            update(action='Dreht sich um')
            turn = self.turn_round()
            update(action='Erfasst die zweite Hälfte')
            others, back = self.half_circle(1+len(look_around.STOPS))
            return views+others, outline(front, back, self.correct(views, others, turn))
        finally:
            self.camera.release()
            if extras.mode == 'normal':
                extras.mode = mode
            self.scan.back(None)

    def correct(self, views, others, turn):
        """Both half circles overlap at their ends: measure the turn there once more."""
        angles = [direction for direction, _ in look_around.STOPS]
        found = []
        for a, first in zip(angles, views):
            for b, second in zip(angles, others):
                step = turned(first, second, 2*MATCH)
                if step is not None:
                    found.append((step+a-b) % 360)
        found = [f for f in found if abs(f-turn) < 60]
        return float(np.median(found)) if found else turn


def work(capture, name, log):
    error = done = ''
    try:
        views, points = capture.run()
        if sum(len(found) >= 50 for _, found in views) < 3:
            raise look_around.Cancelled('Zu wenig zu erkennen. Bei mehr Licht noch einmal erfassen.')
        update(action='Speichert')
        room = next((r for r in load_all() if r['name'].casefold() == name.casefold()), None)
        room = room or dict(id=secrets.token_hex(6), name=name, captures=[])
        room['captures'].append(dict(when=time.strftime('%d.%m.%Y %H:%M'), points=points, views=views))
        room['captures'] = room['captures'][-MAX_CAPTURES:]
        save(room)
        done = f'„{room["name"]}“ gespeichert.'
    except look_around.Cancelled as exc:
        error = str(exc).replace('Rundumblick', 'Erfassen')
    except Exception:
        log.exception('Raum erfassen')
        error = 'Erfassen fehlgeschlagen. Dienstprotokoll prüfen.'
    finally:
        update(running=False, action='', error=error, done=done)
        drive_guard.moving.clear()
        motors.busy = ''
        motors.LOCK.release()


def register(app, camera, recording):
    look_around.recognise, look_around.features = recognise, features

    @app.route('/rooms', methods=['GET', 'POST'])
    def rooms():
        if request.method == 'GET':
            return jsonify(ok=True, **snapshot(), rooms=listing())
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        op, name = body.get('op'), body.get('name')
        if op == 'stop':
            if snapshot()['running']:
                motors.STOP.set()
            return jsonify(ok=True, **snapshot(), rooms=listing())
        if op == 'delete':
            room = body.get('id')
            if not isinstance(room, str) or not re.fullmatch('[0-9a-f]{12}', room):
                return jsonify(ok=False, error='Raum auswählen.'), 400
            with files_lock:
                (FOLDER/(room+'.npz')).unlink(missing_ok=True)
            update(error='', done='')
            return jsonify(ok=True, **snapshot(), rooms=listing())
        if op != 'capture':
            return jsonify(ok=False, error='Unbekannter Befehl'), 400
        name = ' '.join(name.split()) if isinstance(name, str) else ''
        if not 1 <= len(name) <= 30 or not name.isprintable():
            return jsonify(ok=False, error='Raumnamen mit 1 bis 30 Zeichen eingeben.'), 400
        known = [r['name'].casefold() for r in listing()]
        if name.casefold() not in known and len(known) >= MAX_ROOMS:
            return jsonify(ok=False, error=f'Höchstens {MAX_ROOMS} Räume speichern.'), 409
        if camera.settings.get()['paused']:
            return jsonify(ok=False, error='Zuerst die Kamera fortsetzen.'), 409
        if recording['active']:
            return jsonify(ok=False, error='Zuerst Aufnahme stoppen.'), 409
        if not motors.LOCK.acquire(False):
            return jsonify(ok=False, error=motors.busy or 'Fahrbefehl läuft.'), 409
        try:
            capture = Capture(camera)
            motors.drive_commands('rechts', TURN_SPEED)
            motors.STOP.clear()
            motors.busy = 'Ein Raum wird erfasst. Zuerst abbrechen.'
            drive_guard.moving.set()
            update(running=True, action='Startet', step=0, error='', done='')
            threading.Thread(target=work, args=(capture, name, app.logger), name='rooms', daemon=True).start()
        except Exception as exc:
            drive_guard.moving.clear()
            motors.busy = ''
            motors.LOCK.release()
            update(running=False)
            if isinstance(exc, ValueError):
                return jsonify(ok=False, error=str(exc)), 400
            raise
        return jsonify(ok=True, **snapshot(), rooms=listing())
