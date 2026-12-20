"""Performance settings and single-camera worker. Compatible with Python 3.7."""
import json
import os
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

PROFILES = {
    'eco': dict(width=320, height=240, fps=10, quality=50, ai_ms=1000),
    'standard': dict(width=640, height=480, fps=20, quality=75, ai_ms=500),
    'quality': dict(width=1280, height=720, fps=30, quality=90, ai_ms=250),
}
RESOLUTIONS = ((320,240),(640,480),(1280,720))
FIELDS = set(PROFILES['standard']) | {'paused'}

def validate(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise ValueError('Ungueltige Einstellungsfelder')
    for k in FIELDS - {'paused'}:
        if type(value[k]) is not int: raise ValueError('Ganzzahl erwartet: '+k)
    if (value['width'],value['height']) not in RESOLUTIONS: raise ValueError('Ungueltige Aufloesung')
    if not 5<=value['fps']<=30: raise ValueError('FPS: 5 bis 30')
    if not 30<=value['quality']<=95: raise ValueError('JPEG: 30 bis 95')
    if not 100<=value['ai_ms']<=5000: raise ValueError('KI: 100 bis 5000 ms')
    if type(value['paused']) is not bool: raise ValueError('paused muss bool sein')
    return dict(value)

def profile_name(value):
    return next((name for name,p in PROFILES.items() if all(value[k]==v for k,v in p.items())), 'custom')

class Settings:
    def __init__(self,path):
        self.path=Path(path); self.lock=threading.RLock(); self.value=dict(PROFILES['standard'],paused=False); self.error=''; self.revision=0
        if self.path.exists():
            try: self.value=validate(json.loads(self.path.read_text()))
            except (OSError,ValueError,TypeError) as e: self.error='Einstellungen nicht lesbar; Standard aktiv: '+str(e)
    def get(self):
        with self.lock: return dict(self.value)
    def proposed(self,data):
        if not isinstance(data,dict) or not data: raise ValueError('JSON-Objekt erwartet')
        if set(data)-FIELDS-{'profile'}: raise ValueError('Unbekannte Einstellung')
        with self.lock:
            value=dict(self.value)
            if 'profile' in data:
                name=data['profile']
                if not isinstance(name,str) or name not in PROFILES: raise ValueError('Unbekanntes Profil')
                value.update(PROFILES[name])
            value.update({k:v for k,v in data.items() if k!='profile'})
            return validate(value)
    def save(self,value):
        value=validate(value)
        with self.lock:
            fd,tmp=tempfile.mkstemp(prefix='.perf142-',dir=str(self.path.parent))
            try:
                with os.fdopen(fd,'w') as f:
                    json.dump(value,f); f.flush(); os.fsync(f.fileno())
                os.replace(tmp,str(self.path))
                self.value=value; self.error=''; self.revision+=1
            finally:
                if os.path.exists(tmp): os.unlink(tmp)

class PiCameraSource:
    """CSI capture for Trixie. Picamera2's RGB888 array has BGR byte order."""
    def __init__(self, width, height, fps):
        from picamera2 import Picamera2
        device = Picamera2()
        try:
            config = device.create_video_configuration(
                main={"size": (width, height), "format": "RGB888"},
                controls={"FrameRate": float(fps)}, buffer_count=4, queue=False)
            device.configure(config)
            device.start()
        except BaseException:
            device.close()
            raise
        self.device = device

    def read(self):
        return True, self.device.capture_array("main")

    def release(self):
        device, self.device = self.device, None
        if device is not None:
            device.close()


class Camera:
    """One capture device, one JPEG per frame, shared by all consumers."""
    idle_seconds = 3.0

    def __init__(self, running, cv, process, mode, settings, source=None):
        self.source = source
        self.running, self.cv = running, cv
        self.process, self.mode, self.settings = process, mode, settings
        self.changed = threading.Condition(settings.lock)
        self.users = 0
        self.until = 0.0
        self.latest = (0, None)
        self.frames = deque(maxlen=65)
        self.state, self.error, self.actual = 'Bereit', '', None
        self.ai_count, self.ai_last_ms = 0, None

    def acquire(self):
        with self.changed:
            self.users += 1
            self.changed.notify_all()

    def release(self):
        with self.changed:
            self.users -= 1
            if not self.users:
                self.until = time.monotonic() + self.idle_seconds
            self.changed.notify_all()

    def clear(self, state, error=''):
        with self.changed:
            self.state, self.error, self.actual = state, error, None
            self.latest = (self.latest[0], None)
            self.frames.clear()
            self.changed.notify_all()

    def configure(self, data):
        with self.changed:
            value = self.settings.proposed(data)
            if value != self.settings.value or self.settings.error:
                self.settings.save(value)
                self.clear('Pausiert' if value['paused'] else 'Bereit')
            return value

    def status(self):
        with self.changed:
            now = time.monotonic()
            times = [t for t in self.frames if now-t <= 2]
            fps = 0.0
            if len(times) > 1 and times[-1] > times[0]:
                fps = round((len(times)-1)/(times[-1]-times[0]), 1)
            cfg = self.settings.get()
            return dict(settings=cfg, revision=self.settings.revision,
                        profile=profile_name(cfg), config_error=self.settings.error,
                        state=self.state, error=self.error, actual=self.actual,
                        fps=fps, ai_count=self.ai_count, ai_last_ms=self.ai_last_ms)

    def photo(self, timeout=4):
        # Wait for a newly captured frame, including after waking from idle.
        with self.changed:
            if self.settings.value['paused']:
                return None
            previous = self.latest[0]
            self.acquire()
            try:
                self.changed.wait_for(lambda: self.latest[0] != previous or
                                      self.settings.value['paused'] or
                                      not self.running.is_set(), timeout)
                return self.latest[1] if self.latest[0] != previous else None
            finally:
                self.release()

    def stream(self):
        self.acquire()
        try:
            last = -1
            deadline = time.monotonic() + 60
            while self.running.is_set() and time.monotonic() < deadline:
                with self.changed:
                    if self.settings.value['paused']:
                        return
                    number, jpg = self.latest
                    if not jpg or number == last:
                        self.changed.wait(.5)
                        continue
                    last = number
                yield (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                       str(len(jpg)).encode('ascii') + b'\r\n\r\n' + jpg + b'\r\n')
        finally:
            self.release()

    def run(self):
        cap = key = last_mode = overlay = None
        next_frame = last_ai = 0
        try:
            while self.running.is_set():
                with self.changed:
                    cfg = self.settings.get()
                    rev = self.settings.revision
                    idle = not self.users and time.monotonic() >= self.until
                if cfg['paused'] or idle:
                    if cap is not None:
                        cap.release()
                        cap = None
                    key = last_mode = overlay = None
                    self.clear('Pausiert' if cfg['paused'] else 'Bereit')
                    with self.changed:
                        if self.settings.value['paused'] or not self.users:
                            self.changed.wait(.4)
                    continue
                want = cfg['width'], cfg['height'], cfg['fps']
                try:
                    if cap is None or key != want:
                        if cap is not None:
                            cap.release()
                        self.clear('Kamera startet')
                        cap = None
                        if self.source is not None:
                            cap = self.source(*want)
                        else:
                            cap = self.cv.VideoCapture(0)
                            if not cap.isOpened():
                                raise RuntimeError('Kamera nicht verfügbar')
                            cap.set(self.cv.CAP_PROP_FRAME_WIDTH, cfg['width'])
                            cap.set(self.cv.CAP_PROP_FRAME_HEIGHT, cfg['height'])
                            cap.set(self.cv.CAP_PROP_FPS, cfg['fps'])
                            if hasattr(self.cv, 'CAP_PROP_BUFFERSIZE'):
                                cap.set(self.cv.CAP_PROP_BUFFERSIZE, 1)
                        key, next_frame = want, 0
                        last_mode = overlay = None
                    now = time.monotonic()
                    if now < next_frame:
                        time.sleep(min(.05, next_frame-now))
                        continue
                    next_frame = now + 1.0/cfg['fps']
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        raise RuntimeError('Kein Kamerabild')
                    mode = self.mode()
                    now = time.monotonic()
                    interval = cfg['ai_ms']/1000.0
                    if mode != last_mode:
                        overlay = None
                    # Asynchronous detectors run at their own cadence and draw on each frame.
                    # Only reuse sparse annotation pixels for synchronous detectors.
                    if mode[0] in ('object','wave') or mode != last_mode or now-last_ai >= interval:
                        last_ai, last_mode = now, mode
                        before = frame.copy() if mode[0] in ('face','color','qr') else None
                        try:
                            frame = self.process(frame, interval)
                            if before is not None:
                                pixels = (before != frame).any(axis=2).nonzero()
                                overlay = (frame.shape, pixels, frame[pixels].copy())
                            if mode[0] != 'normal':
                                with self.changed:
                                    self.ai_count += 1
                                    self.ai_last_ms = round((time.monotonic()-now)*1000, 1)
                        except Exception as exc:
                            overlay = None
                            print('Vision:', exc, flush=True)
                            if before is not None:
                                frame = before
                    elif overlay is not None and overlay[0] == frame.shape:
                        frame[overlay[1]] = overlay[2]
                    ok, jpeg = self.cv.imencode('.jpg', frame, [
                        int(self.cv.IMWRITE_JPEG_QUALITY), cfg['quality']])
                    if not ok:
                        raise RuntimeError('JPEG-Kodierung fehlgeschlagen')
                    with self.changed:
                        if rev != self.settings.revision:
                            continue
                        self.latest = (self.latest[0]+1, jpeg.tobytes())
                        self.frames.append(time.monotonic())
                        self.actual = [int(frame.shape[1]), int(frame.shape[0])]
                        self.state, self.error = 'Live', ''
                        self.changed.notify_all()
                except Exception as exc:
                    if cap is not None:
                        cap.release()
                        cap = None
                    self.clear('Kamerafehler', str(exc))
                    time.sleep(.8)
        finally:
            if cap is not None:
                cap.release()
            self.clear('Beendet')
