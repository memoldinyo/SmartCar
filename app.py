from flask import Flask, Response, jsonify
import RPi.GPIO as GPIO
import cv2
import time
import threading
from collections import Counter, deque
from statistics import median
from pathlib import Path
from performance142 import Settings, Camera, PiCameraSource
import matrix
import ledtext
import extras
import upgrade
import wave_gesture
import drive_guard
from flask import request

app = Flask(__name__)

TRIGGER = 14
ECHO = 4
TRACKING = [17, 18, 19]

GPIO.setmode(GPIO.BCM)
GPIO.setup(TRIGGER, GPIO.OUT, initial=GPIO.LOW)

for pin in TRACKING:
    GPIO.setup(pin, GPIO.IN)

drive_guard.tracking = lambda: [GPIO.input(pin) for pin in TRACKING]

running = threading.Event()
running.set()

matrix_lock = threading.Lock()

sensor_data = {}
near_latched = False
sensor_lock = threading.Lock()

def open_echo():
    # One owner for GPIO4. Kernel timestamps keep short pulses intact even
    # if Python wakes after both edges. Import lazily for GPIO-free API tests.
    import gpiod
    from gpiod.line import Clock, Direction, Edge
    settings = gpiod.LineSettings(direction=Direction.INPUT,
                                  edge_detection=Edge.BOTH,
                                  event_clock=Clock.MONOTONIC)
    return gpiod.request_lines('/dev/gpiochip0', consumer='smartcar-echo',
                               config={ECHO: settings})


def settle_echo(echo):
    """Wait once for an active pulse left over at service startup."""
    from gpiod.line import Value
    if echo.get_value(ECHO) != Value.ACTIVE:
        return
    deadline = time.monotonic() + .16
    while echo.get_value(ECHO) == Value.ACTIVE:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not echo.wait_edge_events(remaining):
            return
        echo.read_edge_events()
    time.sleep(.01)


def distance(echo, details=None):
    from gpiod import EdgeEvent
    from gpiod.line import Value

    def invalid(reason):
        if details is not None:
            details['reason'] = reason
        return None

    if echo.get_value(ECHO) == Value.ACTIVE:
        return invalid('Eingang bereits aktiv')

    # Discard late edges from a previous timeout. Bound work under noise.
    if echo.wait_edge_events(0):
        echo.read_edge_events()
    sent = time.monotonic_ns()
    GPIO.output(TRIGGER, True)
    try:
        time.sleep(0.00001)
    finally:
        GPIO.output(TRIGGER, False)

    deadline = sent + 30_000_000
    rise = None
    while True:
        remaining = max(0, deadline - time.monotonic_ns())
        if not echo.wait_edge_events(remaining / 1e9):
            if rise is None:
                return invalid('Kein Impulsbeginn')
            if details is not None:
                details['pending'] = rise
            return invalid('Echo länger als 30 ms')
        for edge in echo.read_edge_events():
            if edge.timestamp_ns < sent:
                continue
            if edge.timestamp_ns > deadline:
                return invalid('Impulsbeginn zu spät' if rise is None else 'Echo länger als 30 ms')
            if edge.event_type == EdgeEvent.Type.RISING_EDGE:
                if rise is not None:
                    return invalid('Doppelte Startflanke')
                rise = edge
                deadline = rise.timestamp_ns + 30_000_000
            elif rise is not None:
                width = edge.timestamp_ns - rise.timestamp_ns
                if width <= 0 or edge.line_seqno != rise.line_seqno + 1:
                    return invalid('Ungültige Flankenfolge')
                cm = round(width * 17000 / 1e9, 1)
                return cm if cm <= 400 else invalid('Über 400 cm')

def temperature():
    try:
        with open('/sys/class/thermal/thermal_zone0/temp') as f:
            return round(float(f.read()) / 1000, 1)
    except (OSError, ValueError):
        return None

def sensor_worker():
    with open_echo() as echo:
        settle_echo(echo)
        sample_sensors(echo)


def sample_sensors(echo):
    global sensor_data, near_latched

    recent = deque(maxlen=30)
    first = []
    failures = Counter()
    late_ms = []
    missing = good = 0
    degraded = False
    last_report = float('-inf')
    while running.is_set():
        details = {}
        raw = distance(echo, details)
        reason = details.get('reason', '')
        drive_guard.note(raw, reason)
        recent.append(raw is not None)
        missing = missing+1 if raw is None else 0
        good = good+1 if raw is not None else 0
        if missing >= 5 and not degraded and time.monotonic()-last_report >= 60:
            degraded = True
            last_report = time.monotonic()
            print('Ultraschall: fünf Messungen ohne gültiges Echo · '+reason, flush=True)
        if degraded and good >= 3:
            degraded = False
            print('Ultraschall: wieder drei gültige Echos in Folge', flush=True)
        with sensor_lock:
            if raw is not None and raw <= 5:
                near_latched = True
            locked = near_latched
        sensor_data = {
            'distance': raw,
            'echo_reason': reason,
            'echo_valid': sum(recent),
            'echo_total': len(recent),
            'near_latched': locked,
            'temperature': temperature(),
            **extras.system_stats(),
            'tracking': [GPIO.input(p) for p in TRACKING]
        }
        time.sleep(drive_guard.pause())
        # Read late falling edges during the normal idle interval for diagnosis
        # only. Never publish a distance computed from a timed-out pulse.
        if len(first) < 30:
            first.append(raw)
            if reason:
                failures[reason] += 1
            rise = details.get('pending')
            if rise is not None and echo.wait_edge_events(0):
                from gpiod import EdgeEvent
                for event in echo.read_edge_events():
                    if (event.event_type == EdgeEvent.Type.FALLING_EDGE
                            and event.line_seqno == rise.line_seqno+1):
                        late_ms.append((event.timestamp_ns-rise.timestamp_ns)/1e6)
            if len(first) == 30:
                values = [v for v in first if v is not None]
                summary = f'Ultraschall: {len(values)}/30 gültige Echos beim Start'
                if values:
                    summary += f' · Median {median(values):.1f} cm ({min(values)}–{max(values)})'
                if failures:
                    summary += ' · '+', '.join(f'{n}× {why}' for why,n in failures.items())
                if late_ms:
                    summary += f' · späte Impulse {len(late_ms)}×, Median {median(late_ms):.2f} ms'
                print(summary, flush=True)

settings = Settings(Path(__file__).with_name('.smartcar142-performance.json'))


def vision_status():
    if extras.mode == 'wave':
        if camera.status()['state'] != 'Live':
            return 'Keine aktive Kamera'
        return wave_gesture.viewer.status()[0]
    return extras.vision_info


def process_camera(frame, interval):
    if extras.mode == 'wave':
        frame, extras.vision_info = wave_gesture.viewer.process(frame)
        return frame
    upgrade.ai_interval = interval
    return upgrade.process_frame(frame)


camera = Camera(running, cv2, process_camera,
                lambda: (extras.mode, getattr(extras, 'color_name', None)), settings, source=PiCameraSource)


@app.route('/vision/<mode>', methods=['POST'])
def set_vision(mode):
    if mode not in ('normal', 'face', 'color', 'qr', 'object', 'wave'):
        return jsonify(ok=False), 400
    if mode == 'wave' or extras.mode == 'wave':
        wave_gesture.viewer.reset()
        extras.vision_info = ''
    extras.mode = mode
    return jsonify(ok=True)

@app.route('/oled', methods=['POST'])
def update_oled():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error='Ungueltige Daten'), 400

    text = data.get('text')
    if not isinstance(text, str) or len(text) > 120:
        return jsonify(ok=False, error='Text ungueltig'), 400

    try:
        upgrade.write_oled(text)
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400

@app.route('/video')
def video():
    if settings.get()['paused']:
        return jsonify(ok=False, error='Kamera pausiert'), 409
    return Response(
        camera.stream(),
        mimetype='multipart/x-mixed-replace; boundary=frame'
    )

@app.route('/reset_near', methods=['POST'])
def reset_near():
    global near_latched
    with sensor_lock:
        near_latched = False
    return jsonify(ok=True)

@app.route('/sensors')
def sensors():
    return jsonify(dict(sensor_data, vision_info=vision_status()))

patterns = {
    'smile': matrix.smile,
    'forward': matrix.matrix_forward,
    'back': matrix.matrix_back,
    'left': matrix.matrix_left,
    'right': matrix.matrix_right,
    'off': (0,) * 16
}

@app.route('/matrix_text', methods=['POST'])
def matrix_text():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify(ok=False), 400

    text = data.get('text', '')
    speed = data.get('speed', 5)

    if not isinstance(text, str) or len(text) > 80:
        return jsonify(ok=False, error='Text zu lang'), 400

    if type(speed) is not int or not 1 <= speed <= 10:
        return jsonify(ok=False, error='Tempo ungueltig'), 400

    with matrix_lock:
        if text.strip():
            ledtext.start(text, speed)
        else:
            ledtext.cancel()
            matrix.matrix_display((0,) * 16)

    return jsonify(ok=True)

@app.route('/matrix/<name>', methods=['POST'])
def set_matrix(name):
    if name not in patterns:
        return jsonify(ok=False), 400

    with matrix_lock:
        ledtext.cancel()
        matrix.matrix_display(patterns[name])

    return jsonify(ok=True)

@app.route('/')
def index():
    return '''
<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SmartCar V2</title>
<style>
* { box-sizing: border-box; }
body {
    background: #10151e;
    color: #ffffff;
    font-family: Arial, sans-serif;
    max-width: 850px;
    margin: auto;
    padding: 20px;
}
h1 { color: #4ade80; }
.panel {
    background: #202936;
    border-radius: 12px;
    padding: 20px;
    margin-bottom: 15px;
}
img {
    width: 100%;
    border-radius: 10px;
}
.grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 12px;
}
.value {
    font-size: 30px;
    color: #4ade80;
}
button {
    background: #36475c;
    color: white;
    border: none;
    padding: 15px;
    margin: 4px;
    border-radius: 8px;
    font-size: 18px;
    cursor: pointer;
}
button:hover { background: #526984; }
.sensor {
    display: inline-block;
    padding: 15px;
    margin: 5px;
    border-radius: 8px;
    background: #36475c;
}
.active { background: #15803d; }
</style>
</head>
<body>

<h1>SmartCar V2</h1>
<p id="status">Verbindung wird aufgebaut...</p>

<div class="panel">
    <h2>Live-Kamera</h2>
<button onclick="vision('normal')">Normal</button>
<button onclick="vision('face')">Gesichter</button>
<button onclick="vision('color')">Farberkennung</button>
<button onclick="vision('qr')">QR-Code</button>
<button onclick="vision('object')">KI-Objekte</button>
<p id="vision_info"></p>
    <img src="/video">
</div>

<div class="grid">
    <div class="panel">
        Hindernisabstand
        <p class="value" id="distance">--</p>
<p id="distance_warning"></p>
<button onclick="fetch('/reset_near', {method:'POST'})">
Warnung zuruecksetzen
</button>
    </div>
    <div class="panel">
        CPU-Temperatur
        <p class="value" id="temperature">--</p>
    </div>
</div>

<div class="panel">
    <h2>Systemauslastung</h2>
CPU: <span id="cpu">--</span>
<br><br>
RAM: <span id="ram">--</span>
<h2>Linienverfolgung</h2>
    <span class="sensor" id="s0">Sensor 1</span>
    <span class="sensor" id="s1">Sensor 2</span>
    <span class="sensor" id="s2">Sensor 3</span>
</div>

<div class="panel">
    <h2>OLED-Display</h2>

<textarea id="oledtext" rows="4" maxlength="64"
style="width:100%;font-size:20px;padding:10px;"
placeholder="Maximal 4 kurze Zeilen"></textarea>

<p>
<button onclick="oledSend()">Text anzeigen</button>
<button onclick="oledStatus()">IP / Status</button>
<button onclick="oledClear()">Display AUS</button>
</p>

<p id="oledstatus"></p>

<h2>LED-Matrix</h2>

<input id="matrixtext" type="text" maxlength="80"
placeholder="Deinen LED-Text eingeben..."
style="width:100%;padding:12px;font-size:18px;
border-radius:8px;">

<p>Scrollgeschwindigkeit:
<span id="matrixspeedvalue">5</span>/10</p>

<input id="matrixspeed" type="range"
min="1" max="10" value="5"
style="width:100%;"
oninput="document.getElementById(
'matrixspeedvalue').textContent=this.value">

<p>
<button onclick="matrixText()">Text anzeigen</button>
<button onclick="led('off')">Laufschrift stoppen</button>
</p>

<p id="matrixtextstatus"></p>

<hr>
<p>Vordefinierte Symbole:</p>
    <button onclick="led('smile')">Smile</button>
    <button onclick="led('forward')">↑</button>
    <button onclick="led('back')">↓</button>
    <button onclick="led('left')">←</button>
    <button onclick="led('right')">→</button>
    <button onclick="led('off')">AUS</button>
    <p id="ledstatus"></p>
</div>

<div class="panel">
    Fahrmotoren und Servos deaktiviert
</div>

<script>
async function update() {
    try {
        const response = await fetch('/sensors', {
            cache: 'no-store'
        });
        if (!response.ok) throw new Error();
        const d = await response.json();

        document.getElementById('distance').textContent =
            d.distance != null ? d.distance + ' cm' : '--';

        const warning =
            document.getElementById('distance_warning');

        warning.style.color = '#ff5555';

        if (d.near_latched) {
            warning.textContent =
                'ACHTUNG: Nahbereich / Messwert unsicher!';
        } else if (d.distance == null ||
                   d.distance < 2.5 || d.distance > 400) {
            warning.textContent = 'Messung ungueltig';
        } else {
            warning.textContent = '';
        }

        document.getElementById('temperature').textContent =
            d.temperature != null ? d.temperature + ' °C' : '--';

        document.getElementById('cpu').textContent =
            d.cpu != null ? d.cpu + ' %' : '--';

        document.getElementById('ram').textContent =
            d.ram != null ? d.ram + ' %' : '--';

        document.getElementById('vision_info').textContent =
            d.vision_info || '';

        if (d.tracking) {
            d.tracking.forEach((v, i) => {
                const e = document.getElementById('s' + i);
                e.textContent = 'Sensor ' + (i + 1) + ': ' + v;
                e.className = v ? 'sensor active' : 'sensor';
            });
        }
        document.getElementById('status').textContent =
            'SmartCar verbunden';
    } catch (e) {
        document.getElementById('status').textContent =
            'Verbindung unterbrochen';
    }
    setTimeout(update, 500);
}

async function vision(mode) {
    try {
        const r = await fetch('/vision/' + mode, {
            method: 'POST'
        });
        if (!r.ok) throw new Error();
    } catch(e) {
        alert('Kameramodus konnte nicht gewechselt werden');
    }
}

async function oledSend() {
    const text = document.getElementById('oledtext').value;
    const status = document.getElementById('oledstatus');

    try {
        const response = await fetch('/oled', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({text: text})
        });

        const data = await response.json();

        status.textContent = data.ok
            ? 'OLED aktualisiert'
            : data.error;

    } catch(e) {
        status.textContent = 'Verbindungsfehler';
    }
}

function oledClear() {
    document.getElementById('oledtext').value = '';
    oledSend();
}

function oledStatus() {
    document.getElementById('oledtext').value =
        ['SmartCar V2', location.hostname, 'Online']
        .join(String.fromCharCode(10));
    oledSend();
}

async function matrixText() {
    const text =
        document.getElementById('matrixtext').value;

    const speed = Number(
        document.getElementById('matrixspeed').value
    );

    const status =
        document.getElementById('matrixtextstatus');

    try {
        const response = await fetch('/matrix_text', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                text: text,
                speed: speed
            })
        });

        const data = await response.json();

        status.textContent = data.ok
            ? 'LED-Text aktualisiert'
            : (data.error || 'Fehler');

    } catch(e) {
        status.textContent = 'Verbindungsfehler';
    }
}

async function led(name) {
    const status = document.getElementById('ledstatus');
    try {
        const r = await fetch('/matrix/' + name, {method: 'POST'});
        status.textContent = r.ok ? 'Befehl gesendet' : 'Fehler';
    } catch (e) {
        status.textContent = 'Verbindungsfehler';
    }
}

update();
</script>
</body>
</html>
'''

workers = [
    threading.Thread(
        target=ledtext.run,
        args=(running, matrix_lock),
        daemon=True
    ),
    threading.Thread(target=camera.run, name="camera142", daemon=True),
    threading.Thread(target=sensor_worker, daemon=True)
]

if __name__ == '__main__':
    try:
        for worker in workers:
            worker.start()

        app.run(
            host='0.0.0.0',
            port=8080,
            threaded=True,
            use_reloader=False
        )
    finally:
        running.clear()
        for worker in workers:
            worker.join(timeout=2)
        GPIO.cleanup()
