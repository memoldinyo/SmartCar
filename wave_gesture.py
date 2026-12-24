"""Local, display-only wave recognition. No audio, network or actuator API."""
from collections import deque
from dataclasses import dataclass
import hashlib
from pathlib import Path
import queue
import socket
import sys
import threading
import time

import cv2
import numpy as np

MODEL_DIR = Path.home()/'.local/share/smartcar/movenet'
SHA256 = 'd4489f89e6bd6777a8b9a1a16189832131f84ff90d82fae729e670b84d7948dd'
WIDTH, HEIGHT = 256, 192
FRESH = 0.55


@dataclass
class Pose:
    x: float
    y: float
    span: float
    hands: tuple
    box: tuple
    # In order: shoulders, elbows, wrists. Absent landmarks are never drawn.
    joints: tuple = ()


def decode(rows, rect):
    """Undo letterboxing. Keep shoulder centers, raised wrists and body boxes."""
    left, top, w, h = rect
    poses = []
    for row in rows:
        if not np.isfinite(row).all() or row[55] < .25:
            continue
        k = row[:51].reshape(17, 3).copy()
        k[:, 0] = (k[:, 0]*HEIGHT - top)/h
        k[:, 1] = (k[:, 1]*WIDTH - left)/w
        if min(k[5, 2], k[6, 2]) < .3:
            continue
        y, x = (k[5,:2] + k[6,:2])/2
        span = abs(float(k[5,1]-k[6,1]))
        if span < .055 or not (0 <= x <= 1 and 0 <= y <= 1):
            continue
        joints = tuple(
            (float(px), float(py)) if conf >= threshold and 0 <= px <= 1 and 0 <= py <= 1 else None
            for (py, px, conf), threshold in zip(k[5:11], (.30, .30, .20, .20, .23, .23)))
        hands = []
        scale_y = span*w/h
        for i in (0,1):
            shoulder, elbow, wrist = joints[i::2]
            offset = None
            if shoulder and wrist:
                sx, sy = shoulder
                wx, wy = wrist
                # Allow a gesture level with the shoulder. Require a bent arm
                # below that line, or a confident high wrist if the elbow is lost.
                bent = elbow and wy < elbow[1] - .07*scale_y
                high = wy < sy - .08*scale_y and k[9+i,2] >= .38
                if abs(wx-sx) < 2.2*span and wy <= sy + .20*scale_y and (bent or high):
                    offset = (wx-sx)/span
            hands.append(offset)
        ymin, xmin, ymax, xmax = row[51:55]
        box = ((xmin*WIDTH-left)/w,(ymin*HEIGHT-top)/h,
               (xmax*WIDTH-left)/w,(ymax*HEIGHT-top)/h)
        poses.append(Pose(float(x),float(y),span,tuple(hands),tuple(np.clip(box,0,1)),joints))
    return poses


class PoseModel:
    def __init__(self):
        raw = (MODEL_DIR/'movenet.tflite').read_bytes()
        if hashlib.sha256(raw).hexdigest() != SHA256:
            raise ValueError('MoveNet checksum')
        runtime = str(MODEL_DIR/'runtime')
        if runtime not in sys.path:
            sys.path.append(runtime)
        from ai_edge_litert.interpreter import Interpreter
        self.model = Interpreter(model_content=raw, num_threads=2)
        self.input = self.model.get_input_details()[0]['index']
        self.model.resize_tensor_input(self.input, [1, HEIGHT, WIDTH, 3])
        self.model.allocate_tensors()
        self.output = self.model.get_output_details()[0]['index']

    def detect(self, rgb, rect):
        self.model.set_tensor(self.input, rgb[None])
        self.model.invoke()
        return decode(self.model.get_tensor(self.output)[0], rect)


def prepare(frame):
    h,w = frame.shape[:2]
    s = min(WIDTH/w, HEIGHT/h)
    a,b = round(w*s),round(h*s)
    x,y = (WIDTH-a)//2,(HEIGHT-b)//2
    rgb = np.zeros((HEIGHT,WIDTH,3),np.uint8)
    rgb[y:y+b,x:x+a] = cv2.cvtColor(cv2.resize(frame,(a,b)),cv2.COLOR_BGR2RGB)
    return rgb,(x,y,a,b)


def waving(history):
    """Three alternating sweeps over at least 0.45 seconds."""
    if len(history)<5:
        return False
    start, extreme = history[0]
    direction = strokes = 0
    for stamp, value in list(history)[1:]:
        delta = value - extreme
        if delta * direction > 0:
            extreme = value
        elif abs(delta) >= .30:
            direction = 1 if delta>0 else -1
            strokes += 1
            extreme = value
            if strokes >= 3 and stamp-start >= .45:
                return True
    return False


class Track:
    def __init__(self, pose):
        self.pose = pose
        self.trails = [deque(),deque()]
        self.until = 0
        self.direction = 'links' if pose.x < .4 else 'rechts' if pose.x > .6 else 'mittig'


    def update(self, pose, t):
        self.pose = pose
        # A small dead band at each boundary keeps a stationary torso stable.
        if pose.x < .375 or (self.direction == 'links' and pose.x < .425):
            self.direction = 'links'
        elif pose.x > .625 or (self.direction == 'rechts' and pose.x > .575):
            self.direction = 'rechts'
        else:
            self.direction = 'mittig'
        for trail, offset in zip(self.trails, pose.hands):
            if offset is None:
                if trail and t-trail[-1][0]>.42:
                    trail.clear()
                continue
            if trail and t-trail[-1][0]>.42:
                trail.clear()
            while trail and t-trail[0][0]>2.3:
                trail.popleft()
            trail.append((t,offset))
            if waving(trail):
                self.until = t+1.6
                trail.clear()


class Tracker:
    def __init__(self):
        self.tracks = []
        self.last = None
        self.ambiguous_until = 0

    def update(self, poses, t):
        if self.last is None or t-self.last>FRESH or t<=self.last:
            self.tracks = []
            self.ambiguous_until = 0
        self.last = t
        # Never combine hands from two possible matches or from lost tracks.
        matches = [[q for q in self.tracks
                    if .55 < p.span/q.pose.span < 1.8
                    and abs(p.x-q.pose.x)<max(.055, .65*q.pose.span)
                    and abs(p.y-q.pose.y)<max(.07, .8*q.pose.span)] for p in poses]
        new = []
        for p, choices in zip(poses,matches):
            if len(choices)==1 and sum(choices[0] in group for group in matches)==1:
                track=choices[0]
            else:
                track=Track(p)
            track.update(p,t)
            new.append(track)
        self.tracks=new
        active=[q for q in new if q.until>t]
        if len(active)>1:
            self.ambiguous_until=max(q.until for q in active)
        if not new:
            return 'Keine eindeutige Person im Bild',None
        if self.ambiguous_until>t:
            return 'Mehrere winken · keine Auswahl',None
        if not active:
            if any(v is not None for p in poses for v in p.hands):
                return 'Hand bereit · seitlich hin und her winken',None
            if not any(j for p in poses for j in p.joints[4:]):
                return 'Person sichtbar · Handgelenk fehlt im Bild',None
            return 'Person sichtbar · Hand bis zur Schulter heben',None
        p=active[0].pose
        direction=active[0].direction
        return 'Winken erkannt · '+direction,(direction,p.box)


# BGR colors match the dashboard legend. Outline against any background.
COLORS = ((255,211,57), (57,193,255), (190,99,255))


def draw_joints(frame, poses):
    h,w = frame.shape[:2]
    radius = max(4, round(min(w,h)*.012))
    thickness = max(1, radius//3)
    for pose in poses:
        if not pose.joints:
            continue
        points = [None if p is None else (round(p[0]*(w-1)),round(p[1]*(h-1)))
                  for p in pose.joints]
        for a,b in ((0,1),(0,2),(2,4),(1,3),(3,5)):
            if points[a] and points[b]:
                for color, thick in (((17,21,28),thickness+2),((230,238,244),thickness)):
                    cv2.line(frame,points[a],points[b],color,thick,cv2.LINE_AA)
        for i,point in enumerate(points):
            if point:
                cv2.circle(frame,point,radius+2,(17,21,28),-1,cv2.LINE_AA)
                cv2.circle(frame,point,radius,COLORS[i//2],-1,cv2.LINE_AA)
                if i>=4 and pose.hands[i-4] is not None:
                    cv2.circle(frame,point,radius+3,(0,235,150),2,cv2.LINE_AA)


def report_local(info, poses):
    """Only during a local test with an active SSH listener. No frames or log."""
    path = MODEL_DIR/'wave-test.sock'
    try:
        if not path.is_socket():
            return
        stats = ' '.join('x=%d%% S=%d E=%d H=%d bereit=%d' % (
            round(p.x*100), *(sum(j is not None for j in p.joints[i:i+2]) for i in (0,2,4)),
            sum(v is not None for v in p.hands)) for p in poses)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto((info+' '+stats).encode(), str(path))
    except OSError:
        pass


class WaveViewer:
    """One asynchronous worker, one waiting image. Only observations leave the worker."""
    def __init__(self):
        self.jobs=queue.Queue(maxsize=1)
        self.generation=0
        self.lock=threading.Lock()
        self.worker=None
        self.result=None
        self.last_submit=0
        self.retry=0

    def reset(self):
        with self.lock:
            self.generation+=1
            self.result=None
            self.last_submit=0
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                pass

    def run(self):
        model=None
        generation=None
        while True:
            try:
                token,t,rgb,rect=self.jobs.get(timeout=15 if model else None)
            except queue.Empty:
                model=None
                generation=None
                continue
            try:
                if model is None:
                    model=PoseModel()
                if token!=generation:
                    tracker=Tracker()
                    generation=token
                poses=model.detect(rgb,rect)
                info,target=tracker.update(poses,t)
                if on_poses:
                    on_poses(poses)
                with self.lock:
                    if token==self.generation:
                        self.result=(t,info,target,poses)
                        if time.monotonic()-t <= FRESH:
                            report_local(info,poses)
            except Exception as exc:
                print('Winktest:',type(exc).__name__,str(exc)[:120],flush=True)
                model=generation=None
                with self.lock:
                    self.retry=time.monotonic()+10
                    self.result=None
            finally:
                del rgb

    def status(self):
        return self.snapshot()[:2]

    def latest(self):
        """Newest result with its time: (time, info, target, poses), or None if too old."""
        with self.lock:
            if self.result and time.monotonic()-self.result[0] <= FRESH:
                return self.result
        return None

    def snapshot(self):
        with self.lock:
            now=time.monotonic()
            if now<self.retry:
                return 'Winkmodell nicht verfügbar',None,()
            if self.result is None or now-self.result[0]>FRESH:
                return 'Warte auf aktuelles Kamerabild',None,()
            return self.result[1:]

    def process(self, frame):
        t=time.monotonic()
        with self.lock:
            if self.worker is None:
                self.worker=threading.Thread(target=self.run, name='wave', daemon=True)
                self.worker.start()
            if t>=self.retry and t-self.last_submit>=.085:
                self.last_submit=t
                try:
                    self.jobs.get_nowait()
                except queue.Empty:
                    pass
                self.jobs.put_nowait((self.generation,t,*prepare(frame)))
        text,target,poses=self.snapshot()
        draw_joints(frame,poses)
        if target:
            direction,box=target
            h,w=frame.shape[:2]
            x,y,r,b=[int(a*s) for a,s in zip(box,(w-1,h-1,w-1,h-1))]
            cv2.rectangle(frame,(x,y),(r,b),(0,235,150),2)
            cv2.putText(frame,'Winken: '+direction,(max(0,min(x,w-200)),max(22,y-6)),
                        cv2.FONT_HERSHEY_SIMPLEX,.6,(0,235,150),2,cv2.LINE_AA)
        return frame,text


on_poses = None  # Set by greeting.py: gets the people of every result.
viewer = WaveViewer()
