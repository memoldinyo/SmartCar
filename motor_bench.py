"""Single-wheel bench pulses for the KS0223, using BCM numbering."""
import json
import secrets
import threading
import time
from pathlib import Path

from flask import jsonify, request

import drive_guard

PINS = {'M1': (22, 23, 1), 'M2': (20, 21, 0),
        'M3': (24, 25, 12), 'M4': (26, 27, 13)}
POSITIONS = ('offen', 'vorne links', 'vorne rechts', 'hinten links', 'hinten rechts')
PROFILE = Path(__file__).with_name('.smartcar-motors.json')
BALANCE = Path(__file__).with_name('.smartcar-drive-balance.json')
MAX_BALANCE = 30
MAX_POINTS = 10
LOCK = threading.Lock()
busy = ''  # Why somebody else holds the lock.
yields = False  # The holder gives way to a manual drive command.
last_drive = 0.0
last_run = 0.0  # Seconds the motors were on in the last drive.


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


def number(value, limit=MAX_BALANCE):
    if type(value) not in (int, float) or not -limit <= value <= limit:
        raise ValueError(f'Ausgleich zwischen -{limit} und {limit} % wählen.')
    return value


def balance_points():
    """Saved balance per direction and speed: {'vor': {28: 20}, 'zurück': {}}.

    Positive slows the right side, negative the left.
    """
    data = json.loads(BALANCE.read_text()) if BALANCE.exists() else {'vor': {}, 'zurück': {}}
    if not isinstance(data, dict) or set(data) != {'vor', 'zurück'}:
        raise ValueError('Geradeauslauf-Profil prüfen.')
    return {direction: {int(speed): number(value) for speed, value in sorted(points.items(), key=lambda p: int(p[0]))}
            for direction, points in data.items()}


def balance_for(points, speed):
    # Straight lines between the saved speeds, the nearest point outside them.
    if not points:
        return 0
    speeds = sorted(points)
    below = max((s for s in speeds if s <= speed), default=speeds[0])
    above = min((s for s in speeds if s >= speed), default=speeds[-1])
    if above <= below:
        return points[below]
    share = (speed-below)/(above-below)
    return points[below] + share*(points[above]-points[below])


def wheel_commands(data, direction, speed, trim=0):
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
            duty = speed * settings['pwm'] / peak
            if trim and side == (trim > 0):
                duty *= 1 - abs(trim)/100
            duty = max(1, duty)
            commands.append((motor, settings['invert'], sign < 0, duty))
    return commands


def drive_commands(direction, speed, balance=None):
    """Wheel commands including the saved balance for straight driving."""
    trim = 0
    if direction in ('vor', 'zurück'):
        if balance is not None:
            trim = number(balance)
        elif type(speed) is int:
            trim = balance_for(balance_points()[direction], speed)
    return wheel_commands(profiles(), direction, speed, trim)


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


def run_pulse(commands, duration=250, token=None, watch=None):
    """Drive, and return the reason if the watch prevented or ended it."""
    global last_run
    import lgpio
    last_run = 0.0
    reason = watch.ready() if watch else None
    if reason:
        return reason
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
            on = round(duty*100)
            lgpio.tx_pulse(h, enable, on, 10000-on, 0, 0 if token else duration//10)
        begin = time.monotonic()
        end = begin+duration/1000+.01
        while lease_alive(token) if token else time.monotonic() < end:
            reason = watch.check() if watch else None
            if reason or STOP.wait(.005):
                break
        last_run = time.monotonic()-begin
    finally:
        failures = []

        def attempt(call, *args):
            # One failing pin must not keep the remaining motors switched on.
            try:
                call(h, *args)
            except Exception as exc:
                # lgpio rejects stopping a pulse that has already ended by itself.
                if call != lgpio.tx_pulse or 'bad PWM micros' not in str(exc):
                    failures.append(exc)

        try:
            # Drop all direction lines first, including on an interrupted pulse.
            enables = [PINS[motor][2] for motor, _, _, _ in commands]
            for pin in claimed:
                if pin not in enables:
                    attempt(lgpio.gpio_write, pin, 0)
            for pin in claimed:
                if pin in enables:
                    attempt(lgpio.tx_pulse, pin, 0, 0)
                    attempt(lgpio.gpio_write, pin, 0)
        finally:
            lgpio.gpiochip_close(h)
        if failures:
            raise failures[0]
    return reason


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
                if LOCK.locked() and yields:
                    STOP.set()
                    return jsonify(ok=False,error='Erkunden wird beendet. Danach kannst du selbst fahren.'),409
                if LOCK.locked() or now < lease_until:
                    return jsonify(ok=False,error=busy or 'Fahrsteuerung belegt.'),409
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
        global lease_token, lease_until, last_drive
        if body['direction'] == 'stopp':
            with LEASE_LOCK:
                lease_token=None
                lease_until=0
                STOP.set()
            return jsonify(ok=True)
        if not LOCK.acquire(False):
            if yields:
                STOP.set()
                return jsonify(ok=False,error='Erkunden wird beendet. Danach kannst du selbst fahren.'),409
            return jsonify(ok=False,error=busy or 'Fahrbefehl läuft.'),409
        try:
            STOP.clear()
            token=body.get('token')
            with LEASE_LOCK:
                if token is not None or time.monotonic()<lease_until:
                    if not token or token!=lease_token or time.monotonic()>=lease_until:
                        raise ValueError('Haltemodus abgelaufen oder belegt.')
            if 'balance' in body and body['balance'] is None:
                raise ValueError('Ausgleich prüfen.')
            commands = drive_commands(body['direction'],body.get('speed'),body.get('balance'))
            duration = duration_ms(body)
            drive_guard.moving.set()
            watch = drive_guard.Watch(body['direction'],body['speed']) if drive_guard.enabled else None
            last_drive = time.monotonic()
            reason = run_pulse(commands,duration,token,watch)
            if reason:
                with LEASE_LOCK:
                    if token and token==lease_token:
                        lease_token=None
                        lease_until=0
                return jsonify(ok=False,stopped=True,error='Automatischer Stopp: '+reason),409
            return jsonify(ok=True)
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),400
        except Exception:
            app.logger.exception('Fahrsteuerung')
            return jsonify(ok=False,error='Motorsteuerung prüfen.'),503
        finally:
            drive_guard.moving.clear()
            LOCK.release()

    @app.post('/drive/guard')
    def guard():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('enabled')) is not bool:
            return jsonify(ok=False, error='Ungültige Anfrage'), 400
        drive_guard.enabled = body['enabled']
        return jsonify(ok=True, enabled=drive_guard.enabled)

    @app.route('/drive/balance', methods=['GET', 'POST'])
    def drive_balance():
        if not LOCK.acquire(False):
            return jsonify(ok=False, error=busy or 'Fahrbefehl läuft.'), 409
        try:
            if request.method == 'POST':
                body = request.get_json(silent=True)
                if (not isinstance(body, dict) or body.get('direction') not in ('vor', 'zurück')
                        or type(body.get('speed')) is not int or not 1 <= body['speed'] <= 100):
                    raise ValueError('Fahrtrichtung und Geschwindigkeit prüfen.')
                data = balance_points()
                points = data[body['direction']]
                if body.get('value') is None:
                    points.pop(body['speed'], None)
                else:
                    points[body['speed']] = number(body['value'])
                if len(points) > MAX_POINTS:
                    raise ValueError(f'Höchstens {MAX_POINTS} Punkte je Richtung speichern.')
                tmp = BALANCE.with_suffix('.tmp')
                tmp.write_text(json.dumps(data))
                tmp.replace(BALANCE)
            return jsonify(ok=True, points=balance_points())
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception:
            app.logger.exception('Geradeauslauf')
            return jsonify(ok=False, error='Geradeauslauf nicht gespeichert. Dienstprotokoll prüfen.'), 503
        finally:
            LOCK.release()

    @app.route('/motor-bench', methods=['GET', 'POST'])
    def motor_bench():
        if not LOCK.acquire(False):
            return jsonify(ok=False, error=busy or 'Motortest läuft.'), 409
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
