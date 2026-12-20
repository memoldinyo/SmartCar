# Python 3.7, no external packages. Kernel MODE2 or burst-only GPIO fallback.
import os, time, struct, select, fcntl, json, threading, tempfile
from pathlib import Path
from collections import deque
KEYS = [(0x46,'▲','forward'),(0x15,'▼','back'),(0x44,'◀','left'),(0x43,'▶','right'),(0x40,'OK','stop'),(0x16,'1','smile'),(0x19,'2','heart'),(0x0D,'3','blink'),(0x0C,'4','photo'),(0x18,'5','video'),(0x5E,'6','oled'),(0x08,'7','face'),(0x1C,'8','object'),(0x5A,'9','color'),(0x52,'0','off'),(0x42,'*','normal'),(0x4A,'#','qr')]
ACTIONS = dict([('none','Keine Funktion'),('forward','Vorwärts (gesperrt)'),('back','Rückwärts (gesperrt)'),('left','Links (gesperrt)'),('right','Rechts (gesperrt)'),('stop','Fahrzeugstopp (gesperrt)'),('smile','LED-Matrix Smiley'),('heart','LED-Matrix Herz'),('blink','LED-Matrix Blinkanimation'),('photo','Foto aufnehmen'),('video','Videoaufnahme Start/Stopp'),('oled','OLED-Systemanzeige'),('face','Gesichtserkennung'),('object','Objekterkennung'),('color','Farberkennung'),('off','LED-Matrix ausschalten'),('normal','Kamera Normalmodus'),('qr','QR-Code-Erkennung')])
def keyid(address, command): return '%02X:%02X' % (address, command)
DEFAULT = {keyid(0,c): dict(label=l, action=a) for c,l,a in KEYS}
def valid_id(s):
    return isinstance(s,str) and len(s)==5 and s[2]==':' and all(c in '0123456789ABCDEF' for c in s[:2]+s[3:])

class Decoder:
    def __init__(self, callback): self.callback=callback; self.p=[]
    def feed(self, level, us):
        # level 0 = pulse, 1 = space. Resync on NEC leader.
        if level==0 and 6500<=us<=11500:
            self.p=[(level,us)]; return
        if not self.p: return
        if level != len(self.p)%2: self.p=[]; return
        self.p.append((level,us))
        if len(self.p)==2 and not (1700<=us<=3000 or 3300<=us<=5800): self.p=[]; return
        if len(self.p)==3 and 1700<=self.p[1][1]<=3000:
            if 250<=us<=1100: self.callback(None,True)
            self.p=[]; return
        if len(self.p)==67:
            p=self.p; self.p=[]
            if not 250<=p[66][1]<=1100: return
            data=[0]*4
            for i in range(32):
                lo,hi=p[2+2*i][1],p[3+2*i][1]
                if not 250<=lo<=1100: return
                if 250<=hi<=1100: bit=0
                elif 1200<=hi<=2400: bit=1
                else: return
                data[i//8] |= bit << (i%8)
            if data[0]^data[1]==255 and data[2]^data[3]==255:
                self.callback(keyid(data[0],data[2]),False)

class Receiver:
    def __init__(self, path, running, execute):
        self.remote=None; self.burst=[]; self.capture_until=0
        self.path=Path(path); self.running=running; self.execute=execute
        self.lock=threading.RLock(); self.mapping={k:dict(v) for k,v in DEFAULT.items()}
        self.last=None; self.history=deque(maxlen=20); self.count=0; self.repeats=0; self.last_time=0
        self.revision=0
        self.backend='Start'; self.error=''; self.ready=False; self.enabled=False
        if self.path.exists():
            try:
                d=json.loads(self.path.read_text()); m=d['mapping']
                if not isinstance(m,dict) or len(m)>64: raise ValueError('mapping')
                for k,v in m.items():
                    if not valid_id(k) or not isinstance(v,dict) or v.get('action') not in ACTIONS or not isinstance(v.get('label'),str) or not 1<=len(v['label'])<=32: raise ValueError('entry')
                self.mapping=m; self.enabled=d.get('enabled') is True
            except Exception as e: self.error='Konfiguration ungueltig; Aktionen gesperrt: '+str(e)
    def save(self):
        fd,tmp=tempfile.mkstemp(prefix='.ir141-',dir=str(self.path.parent))
        try:
            with os.fdopen(fd,'w') as f: json.dump(dict(mapping=self.mapping,enabled=self.enabled),f,ensure_ascii=False); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,str(self.path)); self.revision+=1
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    def config(self, operation, data):
        with self.lock:
            old={k:dict(v) for k,v in self.mapping.items()}; was=self.enabled
            if operation=='set':
                k=data.get('id'); a=data.get('action')
                if k not in self.mapping or a not in ACTIONS: raise ValueError('Unbekannte Taste oder Aktion')
                self.mapping[k]['action']=a
            elif operation=='delete':
                k=data.get('id')
                if k not in self.mapping: raise ValueError('Unbekannte Taste')
                del self.mapping[k]
            elif operation=='reset': self.mapping={k:dict(v) for k,v in DEFAULT.items()}; self.enabled=False
            elif operation=='enable':
                if type(data.get('enabled')) is not bool: raise ValueError('enabled')
                self.enabled=data['enabled']
            else: raise ValueError('Unbekannter Vorgang')
            try: self.save()
            except Exception: self.mapping=old; self.enabled=was; raise
    def status(self):
        with self.lock:
            return dict(ready=self.ready,backend=self.backend,error=self.error,enabled=self.enabled,count=self.count,repeats=self.repeats,last=self.last,history=list(self.history),mapping={k:dict(v) for k,v in self.mapping.items()},actions=ACTIONS,revision=self.revision)
    def receive(self,k,repeat):
        now=time.monotonic()
        with self.lock:
            if self.remote and self.remote.learning():
                if not repeat:
                    self.remote.capture([],k)
                    self.capture_until=now+.45
                return
            if now<self.capture_until: return
            if repeat:
                if self.last and now-self.last_time<.35: self.repeats+=1; self.last_time=now
                return # never trigger toggles from repeat frames
            self.count+=1; self.last_time=now
            entry=self.mapping.get(k); action=entry['action'] if entry else 'none'
            result='Unbekannt' if not entry else 'Nur Empfang'
            do=False
            if self.remote and self.remote.is_tv_key(k):
                result='TV-Taste · keine Fahrzeugaktion'
            elif action in ('forward','back','left','right','stop'): result='Fahrfunktion gesperrt'
            elif self.enabled and action!='none': do=True
            event=dict(id=k,label=entry['label'] if entry else k,action=action,result=result,time=time.strftime('%H:%M:%S'))
        if do:
            try: event['result']=self.execute(action)
            except Exception as e: event['result']='Fehler: '+str(e)
        with self.lock:
            self.last=event; self.history.appendleft(event)
            if action in ('forward','back','left','right','stop') and not do:
                print('IR: Fahrfunktion gesperrt', flush=True)
    def run(self):
        native=Path('/etc/smartcar141-native').exists() or os.path.exists('/dev/smartcar-ir')
        with self.lock: self.backend='Linux gpio-ir / MODE2' if native else 'GPIO 15 / Burst-Decoder'
        try:
            if native: self.native()
            else: self.gpio()
        except Exception as e:
            with self.lock: self.error=str(e); self.ready=False
            print('IR:',e,flush=True)
        finally:
            with self.lock: self.ready=False
    def finish_burst(self):
        burst,self.burst=self.burst,[]
        if burst and self.remote and self.remote.learning():
            if len(burst)%2==0:
                burst=burst[:-1]
            code=[]
            decoder=Decoder(lambda key,repeat: code.append(key) if not repeat else None)
            for i,us in enumerate(burst):
                decoder.feed(i%2,us)
            self.remote.capture(burst,code[0] if code else None)
            self.capture_until=time.monotonic()+.45

    def feed_remote(self,dec,kind,us):
        if kind in (3,4) or (kind==0 and us>=16000):
            self.finish_burst()
            dec.p=[]
        elif kind in (0,1):
            if self.remote and self.remote.learning():
                dec.p=[]
                if len(self.burst)<513 and (kind==1 or self.burst):
                    self.burst.append(us)
            elif time.monotonic()>=self.capture_until:
                self.burst=[]
                dec.feed(0 if kind==1 else 1,us)

    def native(self):
        # Open only the dedicated receiver, not an unrelated /dev/lirc0.
        deadline=time.monotonic()+12
        while self.running.is_set() and not os.path.exists('/dev/smartcar-ir') and time.monotonic()<deadline:
            time.sleep(.25)
        if not self.running.is_set(): return
        fd=os.open('/dev/smartcar-ir',os.O_RDONLY|os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd,0x40046912,struct.pack('=I',4)) # LIRC_SET_REC_MODE, MODE2
            dec=Decoder(self.receive)
            with self.lock: self.ready=True
            while self.running.is_set():
                if not select.select([fd],[],[],.05 if self.burst else .25)[0]:
                    self.finish_burst()
                    continue
                try: raw=os.read(fd,4096)
                except BlockingIOError: continue
                if not raw: raise OSError('IR-Geraet getrennt')
                for (v,) in struct.iter_unpack('=I',raw):
                    kind=v>>24; us=v&0xffffff
                    self.feed_remote(dec,kind,us)
        finally: os.close(fd)
    def gpio(self):
        import RPi.GPIO as GPIO
        GPIO.setmode(GPIO.BCM); GPIO.setup(15,GPIO.IN,pull_up_down=GPIO.PUD_UP)
        dec=Decoder(self.receive)
        with self.lock: self.ready=True
        try:
            while self.running.is_set():
                # Idle sleeps in the kernel; busy sampling only during a short IR burst.
                if GPIO.wait_for_edge(15,GPIO.FALLING,timeout=250) is None: continue
                prev=0; last=time.monotonic_ns(); until=last+120000000; dec.p=[]
                if GPIO.input(15)!=0: continue
                while self.running.is_set():
                    curr=GPIO.input(15); now=time.monotonic_ns()
                    if now>=until or now-last>15000000: break
                    if curr!=prev:
                        dec.feed(prev,(now-last)/1000); prev=curr; last=now
        finally: GPIO.cleanup(15)
