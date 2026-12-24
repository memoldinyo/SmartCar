#!/usr/bin/env python3
import smartchat
from remotes import Remotes
import signal, threading, os, tempfile
from datetime import datetime
from pathlib import Path
from flask import request, jsonify, send_file
import dashboard14 as d
import drive_guard
from ir141 import Receiver
app=d.app
from motor_bench import register as register_motor_bench
register_motor_bench(app)
from radar_servo import register as register_radar_servo
register_radar_servo(app)
from look_around import register as register_look_around
register_look_around(app, d.base.camera, d.recording)
from explore import register as register_explore
register_explore(app, d.base.camera, d.recording)
import greeting
greeting.register()
from rooms import register as register_rooms
register_rooms(app, d.base.camera, d.recording)
HERE=Path(__file__).resolve().parent
PHOTO=d.media/'ir-photo.jpg'

def internal(path,payload=None):
    # Only fixed, internal, allowlisted paths from execute(); not a public proxy.
    with app.test_request_context(path,method='POST',json=payload or {}):
        response=app.make_response(app.dispatch_request())
        data=response.get_json(silent=True) or {}
        if response.status_code>=400 or data.get('ok') is False:
            raise RuntimeError(data.get('error','HTTP '+str(response.status_code)))

def execute(action):
    if action in ('smile','off'):
        with d.base.matrix_lock: d.animation['mode']=None
        internal('/matrix/'+action)
    elif action in ('heart','blink'): internal('/v14/matrix',{'mode':action})
    elif action in ('normal','face','object','qr'): internal('/vision/'+action)
    elif action=='color': internal('/v14/color/'+d.color_name)
    elif action=='oled': internal('/v14/oled-auto',{'enabled':True})
    elif action=='video':
        with d.record_lock: active=d.recording['active']
        internal('/v14/record/'+('stop' if active else 'start'))
        return 'Aufnahme beendet angefordert' if active else 'Aufnahme gestartet angefordert'
    elif action=='photo':
        jpg=d.base.camera.photo()
        if not jpg: raise RuntimeError('Noch kein Kamerabild')
        fd,tmp=tempfile.mkstemp(dir=str(d.media),prefix='.ir-photo-')
        try:
            with os.fdopen(fd,'wb') as f: f.write(jpg)
            os.replace(tmp,str(PHOTO))
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        return 'Foto gespeichert'
    else: return 'Gesperrt / keine Aktion'
    return 'Ausgefuehrt'

ir=Receiver(HERE/'.smartcar141-ir.json',d.base.running,execute)
devices=Remotes(HERE/'.smartcar171-devices.json')
ir.remote=devices


@app.route('/v171/remote',methods=['GET','POST'])
def remote_api():
    if request.method=='GET':
        return jsonify(devices.snapshot())
    b=request.get_json(silent=True)
    if not isinstance(b,dict):
        return jsonify(ok=False,error='JSON erwartet'),400
    op=b.get('op')
    try:
        if op=='pin_remote':
            return jsonify(ok=True,pending=devices.apps(b.get('id'),b.get('key'),pin=True))
        if op=='apps':
            return jsonify(ok=True,apps=devices.apps(b.get('id')))
        if op=='launch':
            return jsonify(ok=True,reply=devices.apps(b.get('id'),b.get('package','')))
        if op=='play':
            reply=devices.play(b.get('id'),b.get('key'),b.get('name'))
        else:
            with ir.lock:
                if op=='learn' and not ir.ready:
                    raise ValueError('IR-Empfänger nicht bereit.')
                reply=devices.edit(op,b)
        return jsonify(ok=True,reply=reply,state=devices.snapshot())
    except ValueError as exc:
        return jsonify(ok=False,error=str(exc)),400
    except OSError:
        return jsonify(ok=False,error='Geräteprofil konnte nicht gespeichert werden.'),503


app.view_functions['index']=lambda: (HERE/'dashboard141.html').read_text(encoding='utf-8')
@app.route('/v141/ir')
def ir_status():
    return jsonify(ir_snapshot())

def ir_snapshot():
    return dict(ir.status(), photo_ready=PHOTO.is_file())
@app.route('/v141/ir/<operation>',methods=['POST'])
def ir_config(operation):
    data=request.get_json(silent=True)
    if not isinstance(data,dict): return jsonify(ok=False,error='JSON erwartet'),400
    try: ir.config(operation,data)
    except (ValueError,TypeError) as e: return jsonify(ok=False,error=str(e)),400
    except OSError as e: return jsonify(ok=False,error='Speichern fehlgeschlagen: '+str(e)),500
    return jsonify(ok=True)
@app.route('/v141/photo')
def ir_photo():
    if not PHOTO.is_file(): return jsonify(ok=False,error='Noch kein IR-Foto'),404
    return send_file(str(PHOTO),as_attachment=True,download_name='smartcar-ir.jpg')

import environment_monitor as env
import battery_monitor

@app.route('/v141/environment')
def environment_status():
    return jsonify(env.snapshot())

def pi_clock():
    now = datetime.now().astimezone()
    return dict(local=now.isoformat(timespec='milliseconds'), zone=now.tzname())


def chat_data():
    s = d.base.sensor_data
    e = env.snapshot()
    def number(v):
        return str(v).replace('.',',')
    room = ('Umgebungssensor nicht verfügbar.' if not e.get('online') else
            f"Umgebung {number(e['temperature'])} °C, {number(e['humidity'])} % Luftfeuchte, {number(e['pressure'])} hPa.")
    cm = s.get('distance')
    if s.get('near_latched'):
        distance = 'Nahbereichswarnung aktiv. Abstand unsicher.'
    elif cm is None or not 2.5 <= cm <= 400:
        distance = 'Kein gültiger Abstand. '+s.get('echo_reason','')
    else:
        distance = f'Abstand laut Ultraschall {number(cm)} cm.'
    camera = d.base.camera.status()['state']
    mode = d.extras.mode
    vision = str(d.base.vision_status() or '')[:350] if camera=='Live' else ''
    safe = f'Kamera {camera} · {mode}.'
    if mode=='wave':
        safe += ' '+vision
    return dict(zeit=datetime.now().astimezone().strftime('%d.%m.%Y um %H:%M:%S Uhr'),
                umgebung=room,abstand=distance,kamera=f'Kamera {camera} · {mode}. '+vision,
                kamerastatus=safe,antrieb='Motoren und Servos sind gesperrt.')


@app.route('/v170/chat',methods=['POST'])
def chat():
    body = request.get_json(silent=True)
    if not isinstance(body,dict):
        return jsonify(ok=False,error='JSON erwartet'),400
    mode = body.get('mode')
    text = body.get('text')
    history = body.get('history',[])
    if (mode not in ('local','openai') or not isinstance(text,str) or not text.strip()
            or len(text)>500 or not isinstance(history,list) or len(history)>4 or len(history)%2
            or any(not isinstance(v,str) or len(v)>600 for v in history)):
        return jsonify(ok=False,error='Bitte eine Nachricht mit 1 bis 500 Zeichen senden.'),400
    data = chat_data()
    if mode=='local':
        try:
            answer = devices.chat(text) or smartchat.local(text,data,execute)
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),400
        except Exception:
            return jsonify(ok=False,error='LED-Matrix konnte nicht angesteuert werden.'),503
    else:
        answer,error = smartchat.ask(text,history,data)
        if error:
            return jsonify(ok=False,error=error),503
    return jsonify(ok=True,reply=answer,mode=mode)


@app.route('/v142/status')
def combined_status():
    # Always read the worker caches. An HTTP request never touches the sensors.
    return jsonify(clock=pi_clock(), remote=devices.progress(), chat_ready=bool(smartchat.key()),
                   sensors=dict(d.base.sensor_data, vision_info=d.base.vision_status()),
                   system=d.system_snapshot(), ir=ir_snapshot(), guard=drive_guard.enabled,
                   battery=battery_monitor.snapshot(), environment=env.snapshot(), performance=d.base.camera.status())


@app.route('/v142/performance', methods=['POST'])
def set_performance():
    camera = d.base.camera
    try:
        # Keep a recording's dimensions and frame source fixed until finalization.
        with d.record_lock:
            if d.recording['active']:
                return jsonify(ok=False, error='Zuerst Aufnahme stoppen'), 409
            value = camera.configure(request.get_json(silent=True))
        return jsonify(ok=True, settings=value)
    except (ValueError, TypeError) as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except OSError:
        return jsonify(ok=False, error='Speichern fehlgeschlagen'), 500


def report_startup():
    # One diagnostic line without credentials, camera data or IR key codes.
    print('INA226:', battery_monitor.snapshot(), flush=True)
    print('SmartCar 1.8.0 | BME280={} IR={} sensors={} camera={}'.format(
        env.snapshot()['online'], ir.status()['ready'],
        bool(d.base.sensor_data), d.base.camera.status()['state']), flush=True)


if __name__=='__main__':
    def shutdown(signum,frame): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,shutdown)
    workers=list(d.base.workers)+[threading.Thread(target=d.extra_worker,daemon=True),threading.Thread(target=ir.run,daemon=True),threading.Thread(target=env.run,args=(d.base.running,),daemon=True)]
    workers.append(threading.Thread(target=battery_monitor.run, args=(d.base.running,), daemon=True))
    d.recording['ready']=(d.media/'recording.avi').exists()
    try:
        for w in workers: w.start()
        check = threading.Timer(8, report_startup)
        check.daemon = True
        check.start()
        from waitress import serve
        serve(app, host=os.getenv('SMARTCAR_BIND', '127.0.0.1'), port=8080,
              threads=12, channel_timeout=90, max_request_body_size=8192,
              channel_request_lookahead=1, expose_tracebacks=False)
    finally:
        d.base.running.clear()
        if d.record_thread: d.record_thread.join(timeout=8)
        for w in workers: w.join(timeout=3)
        d.base.GPIO.cleanup()
