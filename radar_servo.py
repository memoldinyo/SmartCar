"""Calibration of the ultrasonic sensor pan servo on BCM 5."""
import json
import threading
import time
from pathlib import Path
from flask import jsonify, request

PROFILE = Path(__file__).with_name('.smartcar-radar.json')
NAMES = ('Links', 'Mitte', 'Rechts')
LOCK = threading.Lock()
AXES = {'radar': (5, PROFILE, NAMES),
        'pan': (7, PROFILE.with_name('.smartcar-camera-pan.json'), NAMES),
        'tilt': (6, PROFILE.with_name('.smartcar-camera-tilt.json'), ('Hoch','Mitte','Runter'))}
last_commands = {}


def valid(value):
    return type(value) is int and 1000 <= value <= 2000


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


def register(app):
    @app.route('/radar-servo', methods=['GET', 'POST'])
    @app.route('/camera-servo/<axis>', methods=['GET', 'POST'])
    def radar_servo(axis='radar'):
        if axis not in AXES:
            return jsonify(ok=False,error='Achse unbekannt.'),404
        pin, profile, names = AXES[axis]
        if not LOCK.acquire(False):
            return jsonify(ok=False,error='Servo beschäftigt.'),409
        try:
            points = json.loads(profile.read_text()) if profile.exists() else {}
            if not isinstance(points,dict) or any(k not in names or not valid(v) for k,v in points.items()):
                raise ValueError('Servoprofil prüfen.')
            if request.method == 'POST':
                b = request.get_json(silent=True)
                if not isinstance(b,dict):
                    raise ValueError('Eingabe prüfen.')
                op, value, name = b.get('op'), b.get('value'), b.get('name')
                if op == 'recall' and name in names:
                    value = points.get(name)
                if not valid(value):
                    raise ValueError('Position fehlt oder liegt außerhalb von 1000–2000 µs.')
                if op in ('move','recall'):
                    move(value, pin)
                    last_commands[axis] = value
                elif op == 'save' and name in names and value == last_commands.get(axis):
                    points[name] = value
                    if len(set(points.values())) != len(points):
                        raise ValueError('Die Positionen müssen unterschiedlich sein.')
                    if len(points)==3 and not min(points[names[0]],points[names[2]]) < points['Mitte'] < max(points[names[0]],points[names[2]]):
                        raise ValueError('Mitte muss zwischen den Endpositionen liegen.')
                    tmp=profile.with_suffix('.tmp')
                    tmp.write_text(json.dumps(points))
                    tmp.replace(profile)
                else:
                    raise ValueError('Position zuerst anfahren und am Fahrzeug prüfen.')
            return jsonify(ok=True,points=points,last=last_commands.get(axis))
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),400
        except Exception:
            app.logger.exception('Radarservo')
            return jsonify(ok=False,error='Servo oder Profilspeicher prüfen.'),503
        finally:
            LOCK.release()
