"""Calibration of the ultrasonic sensor and camera servos."""
import json
import threading
import time
from pathlib import Path
from flask import jsonify, request

PROFILE = Path(__file__).with_name('.smartcar-radar.json')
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
    import lgpio
    h = lgpio.gpiochip_open(0)
    try:
        lgpio.gpio_claim_output(h, pin, 0)
        lgpio.tx_pulse(h, pin, value, 20000-value, 0, 40)
        time.sleep(.82)
        lgpio.gpio_write(h, pin, 0)
    finally:
        lgpio.gpiochip_close(h)


def move_axis(axis, value, pin, points):
    center = points.get('Mitte')
    previous = last_commands.get(axis)
    if (axis == 'pan' and center is not None and value != center
            and (previous is None or (previous - center) * (value - center) < 0)):
        move(center, pin)
        last_commands[axis] = center
    move(value, pin)
    last_commands[axis] = value


def register(app):
    @app.route('/radar-servo', methods=['GET', 'POST'])
    @app.route('/camera-servo/<axis>', methods=['GET', 'POST'])
    def radar_servo(axis='radar'):
        if axis not in AXES:
            return jsonify(ok=False,error='Achse unbekannt.'),404
        pin, profile, names = AXES[axis]
        pulse_range = RADAR_PULSE_RANGE if axis == 'radar' else CAMERA_PULSE_RANGE
        limits_profile = profile.with_name(f'{profile.stem}-limits.json')
        if not LOCK.acquire(False):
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
