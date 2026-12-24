"""Calibration of the ultrasonic sensor and camera servos."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from flask import jsonify, request

PROFILE = Path(__file__).with_name('.smartcar-radar.json')
PULSE = Path(__file__).with_name('servo_pulse.py')
DEFAULT_LIMITS = (1000, 2000)
RADAR_PULSE_RANGE = (250, 2750)
CAMERA_PULSE_RANGE = (200, 4000)
NAMES = ('Links', 'Mitte', 'Rechts')
LOCK = threading.Lock()
AXES = {'radar': (5, PROFILE, NAMES),
        'pan': (7, PROFILE.with_name('.smartcar-camera-pan.json'), NAMES),
        'tilt': (6, PROFILE.with_name('.smartcar-camera-tilt.json'), ('Hoch','Mitte','Runter'))}
last_commands = {}


def valid(value, limits=DEFAULT_LIMITS):
    return type(value) is int and limits[0] <= value <= limits[1]


def parse_limits(data, pulse_range):
    if not isinstance(data, dict):
        raise ValueError('Pulsgrenzen prüfen.')
    lower, upper = data.get('min'), data.get('max')
    if not (valid(lower, pulse_range) and valid(upper, pulse_range)
            and lower < upper):
        raise ValueError(f'Grenzen zwischen {pulse_range[0]} und {pulse_range[1]} µs wählen. Die obere Grenze muss größer sein.')
    return lower, upper


def save_profile(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def move(value, pin=5):
    # A process of its own keeps the pulse timing free from the camera threads.
    subprocess.run([sys.executable, str(PULSE), str(pin), str(value)], check=True, timeout=8)


def move_axis(axis, value, pin, points):
    center = points.get('Mitte')
    previous = last_commands.get(axis)
    if (axis == 'pan' and center is not None and value != center
            and (previous is None or (previous - center) * (value - center) < 0)):
        move(center, pin)
        last_commands[axis] = center
    # While it turns, and after a failed movement, the position is unknown.
    last_commands.pop(axis, None)
    move(value, pin)
    last_commands[axis] = value


def face_front():
    """Turn the ultrasonic sensor to its saved centre unless it is there, return the centre."""
    pin, profile, _ = AXES['radar']
    with LOCK:
        points = json.loads(profile.read_text()) if profile.exists() else {}
        center = points.get('Mitte') if isinstance(points, dict) else None
        if not valid(center, RADAR_PULSE_RANGE):
            raise ValueError('Zuerst die Mitte des Ultraschallservos speichern.')
        if last_commands.get('radar') != center:
            move_axis('radar', center, pin, points)
        return center


def register(app):
    @app.route('/radar-servo', methods=['GET', 'POST'])
    @app.route('/camera-servo/<axis>', methods=['GET', 'POST'])
    def radar_servo(axis='radar'):
        if axis not in AXES:
            return jsonify(ok=False,error='Achse unbekannt.'),404
        pin, profile, names = AXES[axis]
        pulse_range = RADAR_PULSE_RANGE if axis == 'radar' else CAMERA_PULSE_RANGE
        limits_profile = profile.with_name(f'{profile.stem}-limits.json')
        # Reads wait for a running movement, a second movement is refused.
        if not LOCK.acquire(timeout=3 if request.method == 'GET' else 0):
            return jsonify(ok=False,error='Servo beschäftigt.'),409
        try:
            limits = DEFAULT_LIMITS
            if limits_profile.exists():
                limits = parse_limits(json.loads(limits_profile.read_text()), pulse_range)
            points = json.loads(profile.read_text()) if profile.exists() else {}
            if not isinstance(points,dict) or any(k not in names or not valid(v, limits) for k,v in points.items()):
                raise ValueError('Servoprofil prüfen.')
            if request.method == 'POST':
                b = request.get_json(silent=True)
                if not isinstance(b,dict):
                    raise ValueError('Eingabe prüfen.')
                op, value, name = b.get('op'), b.get('value'), b.get('name')
                if op == 'limits':
                    limits = parse_limits(b, pulse_range)
                    if any(not valid(saved, limits) for saved in points.values()):
                        raise ValueError('Gespeicherte Positionen zuerst in den neuen Bereich verschieben.')
                    data = dict(min=limits[0], max=limits[1])
                    save_profile(limits_profile, data)
                    return jsonify(ok=True, points=points, last=last_commands.get(axis), limits=data)
                if op == 'recall' and name in names:
                    value = points.get(name)
                if not valid(value, limits):
                    raise ValueError(f'Position fehlt oder liegt außerhalb von {limits[0]}–{limits[1]} µs.')
                if op in ('move','recall'):
                    move_axis(axis, value, pin, points)
                elif op == 'save' and name in names and value == last_commands.get(axis):
                    points[name] = value
                    if len(set(points.values())) != len(points):
                        raise ValueError('Die Positionen müssen unterschiedlich sein.')
                    if len(points)==3 and not min(points[names[0]],points[names[2]]) < points['Mitte'] < max(points[names[0]],points[names[2]]):
                        raise ValueError('Mitte muss zwischen den Endpositionen liegen.')
                    save_profile(profile, points)
                else:
                    raise ValueError('Position zuerst anfahren und am Fahrzeug prüfen.')
            result = dict(ok=True, points=points, last=last_commands.get(axis))
            result['limits'] = dict(min=limits[0], max=limits[1])
            return jsonify(result)
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),400
        except Exception:
            app.logger.exception('Radarservo')
            return jsonify(ok=False,error='Servo oder Profilspeicher prüfen.'),503
        finally:
            LOCK.release()
