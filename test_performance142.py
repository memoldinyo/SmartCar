import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from performance142 import Settings, Camera, PROFILES, profile_name

class DummyJPEG:
    def tobytes(self): return b'jpeg-test'
class DummyFrame:
    def __init__(self,w,h): self.shape=(h,w,3)
class FakeCapture:
    def __init__(self,owner): self.owner=owner; self.w=640; self.h=480; self.closed=False; owner.opened+=1
    def isOpened(self): return True
    def set(self,k,v):
        if k==1: self.w=v
        if k==2: self.h=v
        return True
    def read(self): return True,DummyFrame(self.w,self.h)
    def release(self):
        if not self.closed: self.closed=True; self.owner.released+=1
class FakeCV:
    CAP_PROP_FRAME_WIDTH=1; CAP_PROP_FRAME_HEIGHT=2; CAP_PROP_FPS=3; CAP_PROP_BUFFERSIZE=4; IMWRITE_JPEG_QUALITY=5
    def __init__(self): self.opened=0; self.released=0; self.quality=None
    def VideoCapture(self,n): return FakeCapture(self)
    def imencode(self,ext,frame,params): self.quality=params[1]; return True,DummyJPEG()

def until(predicate,timeout=2):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate(): return True
        time.sleep(.025)
    return False

class Tests(unittest.TestCase):
    def test_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'settings.json'; s=Settings(p)
            self.assertEqual(profile_name(s.get()),'standard')
            for name in PROFILES:
                value=s.proposed({'profile':name}); s.save(value)
                self.assertEqual(profile_name(Settings(p).get()),name)
            value=s.proposed({'fps':17,'quality':63,'ai_ms':800,'paused':True}); s.save(value)
            self.assertEqual(Settings(p).get(),value)
            self.assertEqual(profile_name(value),'custom')
            for invalid in [{'fps':0},{'fps':True},{'width':1024},{'quality':100},{'ai_ms':99},{'paused':'true'},{'profile':'bad'},{'other':1}]:
                with self.assertRaises(ValueError): s.proposed(invalid)
            self.assertEqual(s.get(),value)
            p.write_text('invalid'); self.assertTrue(Settings(p).error)
    def test_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Settings(Path(tmp)/'settings.json'); s.save(s.proposed({'profile':'eco'}))
            base=SimpleNamespace(running=threading.Event(),latest_frame=(0,None)); base.running.set()
            cv=FakeCV(); camera=Camera(base.running,cv,lambda frame,interval:frame,lambda:('normal',None),s)
            camera.acquire(); thread=threading.Thread(target=camera.run); thread.start()
            try:
                self.assertTrue(until(lambda:camera.status()['fps']>0))
                self.assertEqual(camera.status()['actual'],[320,240]); self.assertEqual(cv.quality,50)
                s.save(s.proposed({'paused':True}))
                self.assertTrue(until(lambda:camera.status()['state']=='Pausiert'))
                self.assertIsNone(camera.latest[1]); self.assertEqual(cv.opened,cv.released)
                s.save(s.proposed({'profile':'quality','paused':False}))
                self.assertTrue(until(lambda:camera.status()['actual']==[1280,720]))
                self.assertEqual(cv.quality,90); self.assertEqual(cv.opened,cv.released+1)
            finally:
                base.running.clear(); thread.join(3)
            self.assertFalse(thread.is_alive()); self.assertEqual(cv.opened,cv.released)

    def test_vision_interval(self):
        import numpy as np
        class ArrayCapture(FakeCapture):
            def read(self): return True,np.zeros((self.h,self.w,3),dtype=np.uint8)
        class ArrayCV(FakeCV):
            def VideoCapture(self,n): return ArrayCapture(self)
        with tempfile.TemporaryDirectory() as tmp:
            settings=Settings(Path(tmp)/'settings.json')
            settings.save(settings.proposed({'profile':'eco','ai_ms':250}))
            base=SimpleNamespace(running=threading.Event(),latest_frame=(0,None)); base.running.set()
            cv=ArrayCV(); calls=[]
            def process(frame,interval):
                calls.append(time.monotonic()); frame[0,0]=255; return frame
            camera=Camera(base.running,cv,process,lambda:('face',None),settings)
            camera.acquire(); thread=threading.Thread(target=camera.run); thread.start()
            try:
                self.assertTrue(until(lambda:len(calls)>=3))
                self.assertTrue(all(b-a>=.24 for a,b in zip(calls,calls[1:])))
                self.assertGreater(camera.latest[0],len(calls))
                self.assertGreaterEqual(camera.status()['ai_count'],2)
            finally:
                base.running.clear(); thread.join(3)
            self.assertFalse(thread.is_alive())

    def test_idle_wake_share_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(Path(tmp)/'settings.json')
            running = threading.Event()
            running.set()
            cv = FakeCV()
            camera = Camera(running, cv, lambda frame, dt: frame, lambda: ('normal',None), s)
            camera.idle_seconds = .1
            thread = threading.Thread(target=camera.run)
            thread.start()
            try:
                time.sleep(.15)
                self.assertEqual(cv.opened, 0)
                self.assertEqual(camera.photo(), b'jpeg-test')
                a, b = camera.stream(), camera.stream()
                self.assertIn(b'jpeg-test', next(a))
                self.assertIn(b'jpeg-test', next(b))
                self.assertEqual(cv.opened, 1)
                a.close()
                self.assertEqual(camera.users, 1)
                b.close()
                self.assertTrue(until(lambda: cv.released == 1))
                self.assertIsNone(camera.latest[1])
                camera.configure({'paused':True})
                self.assertIsNone(camera.photo())
                self.assertEqual(cv.opened, 1)
                self.assertEqual(list(camera.stream()), [])
                camera.configure({'paused':False})
                self.assertEqual(camera.photo(), b'jpeg-test')
                self.assertEqual(cv.opened, 2)
            finally:
                running.clear()
                thread.join(3)
            self.assertEqual(cv.opened, cv.released)

if __name__=='__main__': unittest.main()
