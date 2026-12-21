"""Single-wheel bench pulses for the KS0223, using BCM numbering."""
import json
import secrets
import threading
import time
from pathlib import Path

from flask import jsonify, request

PINS = {'M1': (22, 23, 1), 'M2': (20, 21, 0),
        'M3': (24, 25, 12), 'M4': (26, 27, 13)}
POSITIONS = ('offen', 'vorne links', 'vorne rechts', 'hinten links', 'hinten rechts')
PROFILE = Path(__file__).with_name('.smartcar-motors.json')
LOCK = threading.Lock()


def validate(item):
    if (not isinstance(item, dict) or set(item) != {'position', 'invert', 'pwm'}
            or item['position'] not in POSITIONS or type(item['invert']) is not bool
            or type(item['pwm']) is not int or not 1 <= item['pwm'] <= 100):
        raise ValueError('Radposition, Richtung und PWM (1 bis 100 %) prüfen.')
    return item


def profiles():
    if PROFILE.exists():
        data = json.loads(PROFILE.read_text())
        if not isinstance(data, dict) or set(data) != set(PINS):
            raise ValueError('Motorprofil prüfen.')
        return {motor: validate(data[motor]) for motor in PINS}
    return {motor: dict(position='offen', invert=False, pwm=25) for motor in PINS}


STOP = threading.Event()
DIRECTIONS = {'vor': (1, 1), 'zurück': (-1, -1), 'links': (-1, 1),
              'rechts': (1, -1), 'vor-links': (0, 1), 'vor-rechts': (1, 0),
              'zurück-links': (0, -1), 'zurück-rechts': (-1, 0)}


def wheel_commands(data, direction, speed):
    if {p['position'] for p in data.values()} != set(POSITIONS[1:]):
        raise ValueError('Zuerst alle vier Radpositionen kalibrieren.')
    if direction not in DIRECTIONS or type(speed) is not int or not 1 <= speed <= 100:
        raise ValueError('Fahrtrichtung und Geschwindigkeit prüfen.')
    peak = max(p['pwm'] for p in data.values())
    commands = []
    for motor, settings in data.items():
        side = 0 if settings['position'].endswith('links') else 1
        sign = DIRECTIONS[direction][side]
        if sign:
            duty = max(1, round(speed * settings['pwm'] / peak))
            commands.append((motor, settings['invert'], sign < 0, duty))
    return commands


LEASE_LOCK = threading.Lock()
lease_token = None
lease_until = 0.0
LEASE_SECONDS = .6


def lease_alive(token):
    with LEASE_LOCK:
        return token == lease_token and time.monotonic() < lease_until


def duration_ms(body):
    value = body.get('duration', 250)
    if type(value) is not int or not 10 <= value <= 5000 or value % 10:
        raise ValueError('Impulsdauer 10–5000 ms in 10-ms-Schritten wählen.')
    return value


def run_pulse(commands, duration=250, token=None):
    import lgpio
    h = lgpio.gpiochip_open(0)
    claimed = []
    try:
        # Claim all selected channels at zero before enabling any motor.
        for motor, _, _, _ in commands:
            a, b, enable = PINS[motor]
            for pin in (enable, a, b):
                lgpio.gpio_claim_output(h, pin, 0)
                claimed.append(pin)
        for motor, invert, reverse, duty in commands:
            if STOP.is_set() or (token and not lease_alive(token)):
                break
            a, b, enable = PINS[motor]
            high = (motor in ('M1','M3')) ^ invert ^ reverse
            lgpio.gpio_write(h, a if high else b, 1)
            lgpio.tx_pulse(h, enable, duty*100, 10000-duty*100, 0, 0 if token else duration//10)
        if token:
            while lease_alive(token) and not STOP.wait(.015):
                pass
        else:
            STOP.wait(duration/1000+.01)
    finally:
        try:
            # Drop direction lines first, including on an interrupted pulse.
            for motor, _, _, _ in commands:
                a, b, enable = PINS[motor]
                for pin in (a, b):
                    if pin in claimed:
                        lgpio.gpio_write(h, pin, 0)
                if enable in claimed:
                    lgpio.tx_pulse(h, enable, 0, 0)
                    lgpio.gpio_write(h, enable, 0)
        finally:
            lgpio.gpiochip_close(h)


def pulse(motor, settings, reverse, duration=250):
    run_pulse([(motor, settings['invert'], reverse, settings['pwm'])],duration)


def register(app):
    @app.post('/drive/hold')
    def hold():
        global lease_token, lease_until
        b = request.get_json(silent=True) or {}
        if not isinstance(b,dict):
            return jsonify(ok=False,error='Ungültige Anfrage'),400
        token = b.get('token')
        with LEASE_LOCK:
            now=time.monotonic()
            if b.get('op')=='prepare':
                if LOCK.locked() or now < lease_until:
                    return jsonify(ok=False,error='Fahrsteuerung belegt.'),409
                lease_token=secrets.token_hex(16)
                lease_until=now+LEASE_SECONDS
                return jsonify(ok=True,token=lease_token)
            if not token or token!=lease_token or now>=lease_until:
                return jsonify(ok=False,error='Haltemodus beendet.'),409
            if b.get('op')=='release':
                lease_token=None
                lease_until=0
            elif b.get('op')=='refresh':
                lease_until=now+LEASE_SECONDS
            else:
                return jsonify(ok=False,error='Unbekannter Befehl'),400
        return jsonify(ok=True)

    @app.post('/drive')
    def drive():
        body = request.get_json(silent=True)
        if not isinstance(body,dict) or not isinstance(body.get('direction'),str):
            return jsonify(ok=False,error='Richtung fehlt.'),400
        global lease_token, lease_until
        if body['direction'] == 'stopp':
            with LEASE_LOCK:
                lease_token=None
                lease_until=0
                STOP.set()
            return jsonify(ok=True)
        if not LOCK.acquire(False):
            return jsonify(ok=False,error='Fahrbefehl läuft.'),409
        try:
            STOP.clear()
            token=body.get('token')
            with LEASE_LOCK:
                if token is not None or time.monotonic()<lease_until:
                    if not token or token!=lease_token or time.monotonic()>=lease_until:
                        raise ValueError('Haltemodus abgelaufen oder belegt.')
            run_pulse(wheel_commands(profiles(),body['direction'],body.get('speed')),duration_ms(body),token)
            return jsonify(ok=True)
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),400
        except Exception:
            app.logger.exception('Fahrsteuerung')
            return jsonify(ok=False,error='Motorsteuerung prüfen.'),503
        finally:
            LOCK.release()

    @app.route('/motor-bench', methods=['GET', 'POST'])
    def motor_bench():
        if not LOCK.acquire(False):
            return jsonify(ok=False, error='Motortest läuft.'), 409
        try:
            data = profiles()
            if request.method == 'GET':
                return jsonify(ok=True, profiles=data)
            body = request.get_json(silent=True)
            if not isinstance(body, dict) or body.get('motor') not in tuple(PINS):
                raise ValueError('Motor auswählen.')
            motor = body['motor']
            settings = validate(body.get('settings'))
            if body.get('op') == 'save':
                if settings['position'] != 'offen' and any(
                        k != motor and v['position'] == settings['position'] for k,v in data.items()):
                    raise ValueError('Radposition bereits zugeordnet.')
                data[motor] = settings
                tmp = PROFILE.with_suffix('.tmp')
                tmp.write_text(json.dumps(data))
                tmp.replace(PROFILE)
            elif (body.get('op') == 'pulse' and body.get('bench') is True
                  and body.get('direction') in ('vor', 'zurück')):
                STOP.clear()
                pulse(motor, settings, body['direction'] == 'zurück',duration_ms(body))
            else:
                raise ValueError('Prüfstand bestätigen und Richtung auswählen.')
            return jsonify(ok=True, profiles=data)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception:
            app.logger.exception('Motorprüfstand')
            return jsonify(ok=False, error='Motorprüfung fehlgeschlagen. Dienstprotokoll prüfen.'), 503
        finally:
            LOCK.release()
