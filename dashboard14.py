#!/usr/bin/env python3
# Python 3.7; uses the tested SmartCar 1.3.1 modules.
import os, sys, json, time, secrets, hashlib, hmac, threading, subprocess, re, getpass
from pathlib import Path
from datetime import timedelta
from functools import wraps
from collections import deque
from flask import request, session, jsonify, redirect, Response, send_file

HERE = Path(__file__).resolve().parent
CONFIG = HERE / '.smartcar14-auth.json'

def digest(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), 250000).hex()

def setup():
    pw = getpass.getpass('Dashboard-Passwort (mind. 12 Zeichen): ')
    if len(pw) < 12 or pw != getpass.getpass('Passwort wiederholen: '):
        raise SystemExit('Passwort zu kurz oder unterschiedlich.')
    salt = secrets.token_hex(16)
    cfg = dict(salt=salt, digest=digest(pw,salt), secret=secrets.token_hex(32))
    tmp = CONFIG.with_name(CONFIG.name + '.new')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f: json.dump(cfg, f)
    os.replace(str(tmp), str(CONFIG))
    print('Passwort gespeichert. Bei laufendem Dienst: sudo systemctl restart smartcar')

if __name__ == '__main__' and sys.argv[1:] == ['--set-password']:
    setup(); sys.exit(0)

cfg = json.loads(CONFIG.read_text())
import cv2
import app as base
import extras, upgrade, ledtext, matrix
from flask import Flask
app = base.app
app.secret_key = cfg['secret']
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict', PERMANENT_SESSION_LIFETIME=timedelta(hours=2), SESSION_REFRESH_EACH_REQUEST=False, MAX_CONTENT_LENGTH=4096)
failures = deque(maxlen=100)
auth_lock = threading.Lock()

@app.before_request
def protect():
    if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('X-SmartCar') != '1':
        return jsonify(ok=False,error='Ungueltige Anfrage'), 403
    if request.endpoint == 'login14': return
    if not session.get('ok'):
        if request.path == '/': return redirect('/login')
        return jsonify(ok=False,error='Bitte anmelden'), 401
    if request.method == 'POST':
        if request.path.startswith('/matrix/') or request.path == '/matrix_text':
            with base.matrix_lock: animation['mode'] = None
        if request.path == '/oled':
            with oled_lock:
                boot_cancelled.set()
                oled_auto[0] = False

@app.after_request
def headers(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/login',methods=['GET','POST'])
def login14():
    if request.method == 'GET':
        return (HERE/'login14.html').read_text(encoding='utf-8')
    data = request.get_json(silent=True) or {}
    pw = data.get('password','') if isinstance(data,dict) else ''
    if not isinstance(pw,str) or len(pw)>512: return jsonify(ok=False),400
    with auth_lock:
        now=time.monotonic()
        while failures and now-failures[0]>60: failures.popleft()
        if len(failures)>=8: return jsonify(ok=False,error='Zu viele Versuche. 60 Sekunden warten.'),429
        if not hmac.compare_digest(digest(pw,cfg['salt']), cfg['digest']):
            failures.append(now); return jsonify(ok=False,error='Passwort falsch'),401
        session.clear(); session['ok']=True; session.permanent=True
    return jsonify(ok=True)

@app.route('/logout',methods=['POST'])
def logout14():
    session.clear(); return jsonify(ok=True)

def index14(): return (HERE/'dashboard14.html').read_text(encoding='utf-8')
app.view_functions['index'] = index14

# Color modes: use the already working pipeline, replacing only its color branch.
import numpy as np
original_process = upgrade.process_frame
colors = {
 'red': [((0,100,80),(10,255,255)),((170,100,80),(179,255,255))],
 'green': [((35,75,60),(85,255,255))],
 'blue': [((95,80,60),(135,255,255))],
 'yellow': [((20,100,80),(35,255,255))]
}
color_name = 'red'
color_labels = dict(red='Rot',green='Gruen',blue='Blau',yellow='Gelb')

def vision14(frame):
    if extras.mode != 'color': return original_process(frame)
    name=color_name
    hsv=cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
    mask=np.zeros(hsv.shape[:2],dtype=np.uint8)
    for low,high in colors[name]:
        mask=cv2.bitwise_or(mask,cv2.inRange(hsv,low,high))
    mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
    count=0
    for c in cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[-2]:
        if cv2.contourArea(c)<500: continue
        x,y,w,h=cv2.boundingRect(c); count+=1
        cv2.rectangle(frame,(x,y),(x+w,y+h),(0,255,0),2)
        cv2.putText(frame,color_labels[name],(x,max(16,y-5)),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,255,0),2)
    extras.vision_info='{}: {} Objekte'.format(color_labels[name],count)
    return frame
upgrade.process_frame=vision14

@app.route('/v14/color/<name>',methods=['POST'])
def color14(name):
    global color_name
    if name not in colors: return jsonify(ok=False),400
    color_name=name; extras.color_name=name; extras.mode='color'; return jsonify(ok=True)

# Matrix: coordinate conversion matches the user's tested FLIP_X / FLIP_Y.
animation={'mode':None,'on':False,'next':0}
HEART=['0000000000000000','0000110011000000','0001111111100000','0001111111100000','0000111111000000','0000011110000000','0000001100000000','0000000000000000']

def matrix_rows(rows):
    cols=[]
    for x in range(16):
        v=0
        for y in range(8):
            if rows[y][x]=='1': v |= 1 << (7-y if ledtext.FLIP_Y else y)
        cols.append(v)
    return tuple(reversed(cols)) if ledtext.FLIP_X else tuple(cols)

@app.route('/v14/matrix',methods=['POST'])
def matrix14():
    d=request.get_json(silent=True) or {}
    if not isinstance(d,dict): return jsonify(ok=False),400
    mode=d.get('mode')
    if mode not in ('heart','blink','pixels'): return jsonify(ok=False),400
    rows=d.get('rows') if mode=='pixels' else HEART
    if not isinstance(rows,list) or len(rows)!=8 or any(not isinstance(r,str) or len(r)!=16 or set(r)-set('01') for r in rows):
        return jsonify(ok=False,error='8 x 16 Pixel erforderlich'),400
    with base.matrix_lock:
        ledtext.cancel(); animation['mode']=None
        pattern=matrix_rows(rows)
        matrix.matrix_display(pattern)
        if mode=='blink': animation.update(mode='blink',on=True,next=time.monotonic()+.5)
    return jsonify(ok=True)

# OLED automatic status uses the tested direct-I2C implementation.
oled_auto=[False]; oled_lock=threading.Lock()
boot_cancelled = threading.Event()

def boot_oled_text():
    addresses = {}
    try:
        data = subprocess.check_output(['ip', '-j', '-4', 'addr', 'show', 'scope', 'global'], timeout=1)
        for link in json.loads(data):
            if 'LOWER_UP' in link.get('flags', []):
                for addr in link.get('addr_info', []):
                    if addr.get('family') == 'inet':
                        addresses[link['ifname']] = addr['local']
                        break
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    online = any(k in addresses for k in ('eth0', 'wlan0'))
    return '\n'.join(('SmartCar V2', 'Netz: online' if online else 'Netz: wartet',
                      'LAN  ' + addresses.get('eth0', '--'), 'WLAN ' + addresses.get('wlan0', '--')))

def local_ip():
    try:
        out=subprocess.check_output(['ip','-4','route','show','default'],timeout=2).decode()
        m=re.search(r'\bsrc\s+([\d.]+)',out)
        if m: return m.group(1)
        out=subprocess.check_output(['ip','-4','-o','addr','show','scope','global'],timeout=2).decode()
        ips=re.findall(r'\binet ([\d.]+)/',out)
        return next((ip for ip in ips if not ip.startswith('169.254.')), 'Offline')
    except Exception: return 'Offline'

@app.route('/v14/oled-auto',methods=['POST'])
def oled14():
    d=request.get_json(silent=True) or {}
    if not isinstance(d,dict) or type(d.get('enabled')) is not bool: return jsonify(ok=False),400
    with oled_lock:
        boot_cancelled.set()
        oled_auto[0]=d['enabled']
        if not oled_auto[0]:
            upgrade.write_oled('')
    return jsonify(ok=True)

# A single camera reader is retained. Snapshot and video consume its JPEGs.
media=HERE/'media14'; media.mkdir(mode=0o700,exist_ok=True)
record_lock=threading.Lock(); recording={'active':False,'stop':False,'error':'','elapsed':0,'ready':False}
record_thread=None

@app.route('/v14/photo')
def photo14():
    jpg=base.camera.photo()
    if not jpg: return jsonify(ok=False,error='Noch kein Kamerabild'),503
    return Response(jpg,mimetype='image/jpeg',headers={'Content-Disposition':'attachment; filename=smartcar.jpg'})

def record_worker():
    tmp=media/'recording.tmp.avi'; final=media/'recording.avi'; writer=None; frames=0; error=''; start=time.monotonic()
    try:
        base.camera.acquire()
        if os.statvfs(str(media)).f_bavail*os.statvfs(str(media)).f_frsize < 200*1024**2: raise RuntimeError('Zu wenig Speicherplatz')
        next_frame=time.monotonic()
        last_number=-1; last_new=time.monotonic()
        while base.running.is_set():
            with record_lock:
                if recording['stop']: break
            elapsed=time.monotonic()-start
            if elapsed>=120: break
            number,jpg=base.camera.latest
            if number!=last_number:
                last_number=number; last_new=time.monotonic()
            if time.monotonic()-last_new>5:
                raise RuntimeError('Kamerastream liefert keine neuen Bilder')
            if jpg:
                frame=cv2.imdecode(np.frombuffer(jpg,np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    if writer is None:
                        writer=cv2.VideoWriter(str(tmp),cv2.VideoWriter_fourcc(*'MJPG'),10,(frame.shape[1],frame.shape[0]))
                        if not writer.isOpened(): raise RuntimeError('MJPG-VideoWriter nicht verfuegbar')
                    writer.write(frame); frames+=1
            elif elapsed>5: raise RuntimeError('Kein Kamerabild')
            if tmp.exists() and tmp.stat().st_size>100*1024**2: break
            with record_lock: recording['elapsed']=round(elapsed,1)
            next_frame+=.1
            if next_frame < time.monotonic()-.1: next_frame=time.monotonic()
            time.sleep(max(0,next_frame-time.monotonic()))
    except Exception as e: error=str(e)
    finally:
        base.camera.release()
        if writer is not None: writer.release()
        if frames and not error and tmp.exists(): os.replace(str(tmp),str(final))
        elif tmp.exists(): tmp.unlink()
        with record_lock: recording.update(active=False,ready=final.exists(),error=error)

@app.route('/v14/record/<action>',methods=['POST'])
def record14(action):
    global record_thread
    with record_lock:
        if action=='start' and time.monotonic() < power_until:
            return jsonify(ok=False,error='Systemaktion läuft'),409
        if action=='start' and not recording['active']:
            if base.settings.get()['paused']:
                return jsonify(ok=False,error='Kamera pausiert'),409
            recording.update(active=True,stop=False,error='',elapsed=0)
            record_thread=threading.Thread(target=record_worker,daemon=True); record_thread.start()
        elif action=='stop': recording['stop']=True
        elif action!='start': return jsonify(ok=False),400
    return jsonify(ok=True)

@app.route('/v14/video-file')
def download14():
    with record_lock:
        p=media/'recording.avi'
        if recording['active'] or not p.is_file(): return jsonify(ok=False,error='Keine fertige Aufnahme'),409
        return send_file(str(p),as_attachment=True,download_name='smartcar.avi')

@app.route('/v14/status')
def status14():
    return jsonify(system_snapshot())

def system_snapshot():
    with record_lock:
        r = dict(recording)
    return dict(record=r, oled_auto=oled_auto[0], mode=extras.mode, color=color_name)

POWER_METHODS = {'reboot': 'Reboot', 'poweroff': 'PowerOff'}
power_until = 0

@app.route('/v14/power/<action>', methods=['POST'])
def power14(action):
    global power_until
    method = POWER_METHODS.get(action)
    data = request.get_json(silent=True)
    if not method or data != {'confirm': action}:
        return jsonify(ok=False, error='Bestätigung fehlt'), 400
    with record_lock:
        if recording['active']:
            return jsonify(ok=False, error='Zuerst Aufnahme stoppen'), 409
        if time.monotonic() < power_until:
            return jsonify(ok=False, error='Systemaktion läuft bereits'), 409
        try:
            subprocess.run(['/usr/bin/busctl', '--system', '--timeout=4s', 'call',
                            'org.freedesktop.login1', '/org/freedesktop/login1',
                            'org.freedesktop.login1.Manager', method, 'b', 'false'],
                           check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return jsonify(ok=False, error='Systemaktion nicht bestätigt. Bitte Pi-Status prüfen.'), 503
        power_until = time.monotonic() + 60
    return jsonify(ok=True)

def extra_worker():
    boot_end=time.monotonic()+60
    boot_visible=False
    previous=None
    next_oled=0
    while base.running.is_set():
        now=time.monotonic()
        with base.matrix_lock:
            if animation['mode']=='blink' and now>=animation['next']:
                animation['on']=not animation['on']; animation['next']=now+.5
                try: matrix.matrix_display(matrix_rows(HEART) if animation['on'] else (0,)*16)
                except Exception as e: print('Matrix:',e); animation['mode']=None
        with oled_lock:
            if not boot_cancelled.is_set() and now < boot_end:
                if now >= next_oled:
                    next_oled = now + 2
                    try:
                        text = boot_oled_text()
                        if text != previous:
                            upgrade.write_oled(text, font_size=10)
                            previous = text
                            boot_visible = True
                            print('OLED Start:', text.replace('\n', ' | '), flush=True)
                    except (OSError, ValueError) as exc:
                        print('OLED Start:', exc, flush=True)
            elif boot_visible:
                if not boot_cancelled.is_set():
                    try:
                        upgrade.write_oled('')
                        print('OLED Startanzeige beendet', flush=True)
                    except (OSError, ValueError) as exc:
                        print('OLED:', exc, flush=True)
                boot_visible = False
                next_oled = 0
            elif oled_auto[0] and now>=next_oled:
                next_oled=now+3
                try:
                    d=base.sensor_data; dist=d.get('distance'); t=d.get('temperature')
                    text='SmartCar V2\n{}\nCPU: {} C\n{}'.format(local_ip(),t if t is not None else '--','Dist: unsicher' if d.get('near_latched') or dist is None or not 2.5<=dist<=400 else 'Dist: {} cm'.format(dist))
                    upgrade.write_oled(text)
                except Exception as e: print('OLED Auto:',e); oled_auto[0]=False
        time.sleep(.1)

if __name__=='__main__':
    import signal
    def shutdown(signum,frame): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,shutdown)
    workers=list(base.workers)+[threading.Thread(target=extra_worker,daemon=True)]
    recording['ready']=(media/'recording.avi').exists()
    try:
        for w in workers: w.start()
        app.run(host='0.0.0.0',port=8080,threaded=True,use_reloader=False)
    finally:
        base.running.clear()
        if record_thread: record_thread.join(timeout=8)
        for w in workers: w.join(timeout=3)
        base.GPIO.cleanup()
