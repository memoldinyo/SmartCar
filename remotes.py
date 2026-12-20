"""Learned TV remote signals and Fire TV control."""
import copy
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import threading
import time

FIRE = {'Home':3,'Zurück':4,'Hoch':19,'Runter':20,'Links':21,'Rechts':22,'OK':23,
        'Menü':82,'Play/Pause':85,'Rücklauf':89,'Vorlauf':90}
KEYS = list('0123456789') + list(FIRE) + ['Ein/Aus','Lauter','Leiser','Stumm','Sender +','Sender −','Quelle']
ADB = '/usr/bin/adb'


def ip(value):
    try:
        addr = ipaddress.IPv4Address(str(value))
    except ValueError:
        raise ValueError('IPv4-Adresse prüfen.')
    allowed = {item.strip() for item in os.getenv('SMARTCAR_FIRE_TV_IPS', '').split(',')}
    if str(addr) not in allowed or addr.is_loopback or addr.is_multicast or addr.is_unspecified:
        raise ValueError('Fire-TV-Adresse in SMARTCAR_FIRE_TV_IPS freigeben.')
    return str(addr)


def adb(*args):
    try:
        r = subprocess.run([ADB,*args],capture_output=True,timeout=6,text=True)
    except FileNotFoundError:
        raise ValueError('ADB ist auf dem Pi noch nicht installiert.')
    except (OSError,subprocess.TimeoutExpired):
        raise ValueError('Fire TV antwortet nicht. Netzwerk und ADB prüfen.')
    if r.returncode:
        raise ValueError('ADB nicht verbunden. Freigabe am Fire TV prüfen und erneut verbinden.')
    return r.stdout.strip()


def fire(ipaddr, action):
    target = ip(ipaddr)+':5555'
    if action=='disconnect':
        adb('disconnect',target)
        return 'Verbindung getrennt.'
    if action=='connect':
        adb('connect',target)
    if adb('-s',target,'get-state')!='device':
        raise ValueError('Freigabe auf dem Fernseher bestätigen und erneut verbinden.')
    model = adb('-s',target,'shell','getprop','ro.product.model')
    if not re.fullmatch(r'AFT[A-Za-z0-9_-]{1,28}',model):
        raise ValueError('Kein bestätigtes Fire-TV-Modell. Keine Taste gesendet.')
    if action=='connect':
        return 'Verbunden · '+model
    if action not in FIRE:
        raise ValueError('Taste nicht unterstützt.')
    adb('-s',target,'shell','input','keyevent',str(FIRE[action]))
    return 'Fire TV · Taste gesendet · '+action


APP_NAMES = {
    'com.amazon.firetv.youtube':'YouTube', 'com.netflix.ninja':'Netflix',
    'com.disney.disneyplus':'Disney+', 'com.amazon.firebat':'Prime Video',
    'com.amazon.bueller.music':'Amazon Music','com.amazon.bueller.photos':'Amazon Photos',
    'com.amazon.cloud9':'Amazon Silk','com.amazon.venezia':'Amazon Appstore',
    'de.swr.ard.avp.mobile.android.amazon':'ARD Mediathek',
    'com.zdf.android.mediathek':'ZDF Mediathek','com.einsundeinstv.player':'1&1 TV',
    'com.crunchyroll.crunchyroid':'Crunchyroll','com.esaba.downloader':'Downloader',
    'com.estrongs.android.pop':'ES File Explorer','eu.siptv.video':'Smart IPTV',
    'com.surfshark.vpnclient.android':'Surfshark','com.yablio.sendfilestotv':'Send Files to TV',
    'com.amazon.gamehub':'Game Hub','com.amazon.tv.launcher':'Fire TV Home',
    'com.amazon.ftv.profilepicker':'Profilauswahl','com.amazon.ftv.screensaver':'Bildschirmschoner',
    'com.android.documentsui':'Dokumente','com.android.providers.downloads.ui':'Downloads',
    'com.amazon.tahoe':'Amazon Kids','com.amazon.shoptv.firetv.client':'Amazon Shopping',
}
APP_ALIASES = {'youtube':'youtube','yt':'youtube','disney plus':'disney+','ard':'ard mediathek',
               'zdf':'zdf mediathek','prime':'prime video','amazon prime':'prime video',
               '1 und 1 tv':'1&1 tv','silk':'amazon silk'}


def launchers(target):
    # Only use enabled, launchable components returned by this device.
    found = {}
    for category in ('LEANBACK_LAUNCHER','LAUNCHER'):
        output = adb('-s',target,'shell','cmd','package','query-activities','--brief',
                     '--components','-a','android.intent.action.MAIN','-c','android.intent.category.'+category)
        for line in output.splitlines():
            line=line.strip()
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+/\.?[a-zA-Z_][\w.]*',line,re.ASCII):
                continue
            package,activity=line.split('/')
            if 'stub' in activity.casefold():
                continue
            found.setdefault(package,line)
    if not found:
        raise ValueError('Keine startbaren Apps gemeldet. Fire TV erneut verbinden.')
    return found


PIN_HINT='PIN erforderlich · Verwende die PIN-Fernbedienung im Dashboard und folge der Anzeige am Fernseher.'
PIN_KEYS=('Hoch','Runter','Links','Rechts','OK','Menü','Zurück')


def pin_remote(address,key=None):
    if key is not None and key not in PIN_KEYS:
        raise ValueError('Nur Navigationstasten zulässig.')
    target=ip(address)+':5555'
    fire(address,'connect')
    def pending():
        current=adb('-s',target,'shell','dumpsys','window','windows')
        return any('mCurrentFocus=' in s and 'com.amazon.tv.parentalcontrols/' in s for s in current.splitlines())
    if not pending():
        return False
    if key is not None:
        adb('-s',target,'shell','input','keyevent',str(FIRE[key]))
        time.sleep(.28)
        return pending()
    return True


def fire_apps(address,query=None):
    target=ip(address)+':5555'
    fire(address,'connect')
    found=launchers(target)
    apps=sorted([dict(id=p,name=APP_NAMES.get(p,p)) for p in found],
                key=lambda a:(a['id'] not in APP_NAMES,a['name'].casefold()))
    if query is None:
        return apps
    if not isinstance(query,str) or not query.strip():
        raise ValueError('App auswählen.')
    wanted=query.casefold().strip()
    wanted=APP_ALIASES.get(wanted,wanted)
    matches=[a for a in apps if wanted in (a['name'].casefold(),a['id'].casefold())]
    if len(matches)!=1:
        raise ValueError('App nicht eindeutig gefunden. Bitte die App-Liste aktualisieren.')
    app=matches[0]
    # The user text never becomes a shell argument.
    component=found[app['id']]
    power=adb('-s',target,'shell','dumpsys','power')
    if re.search(r'mWakefulness=(Dreaming|Asleep|Dozing)',power):
        adb('-s',target,'shell','input','keyevent','224')
        time.sleep(.8)
    response=adb('-s',target,'shell','am','start','-a','android.intent.action.MAIN','-n',component)
    if any(v in response.lower() for v in ('error:', 'exception','permission denial','does not exist')):
        raise ValueError('Fire TV hat den App-Start abgelehnt.')
    for delay in (.45,.85,1.3,1.5):
        time.sleep(delay)
        focus=adb('-s',target,'shell','dumpsys','window','windows')
        active=next((x for x in focus.splitlines() if 'mCurrentFocus=' in x),'')
        if 'com.amazon.tv.parentalcontrols/' in active:
            return PIN_HINT
        if ' '+app['id']+'/' in active:
            return app['name']+' ist auf dem Fire TV geöffnet.'
    return 'Start von '+app['name']+' angefordert. Vordergrund noch nicht bestätigt.'


TV_ALIASES={'lauter':'Lauter','leiser':'Leiser','stumm':'Stumm','ton aus':'Stumm',
            'sender hoch':'Sender +','ein sender hoch':'Sender +','einen sender hoch':'Sender +',
            'sender runter':'Sender −','ein sender runter':'Sender −','einen sender runter':'Sender −',
            'nächster sender':'Sender +','vorheriger sender':'Sender −','ein/aus':'Ein/Aus','quelle':'Quelle'}


def name(value):
    if not isinstance(value,str) or not re.fullmatch(r'[\w .+&()/äöüß:–-]{1,40}',value.strip()):
        raise ValueError('Namen mit 1–40 Zeichen eingeben.')
    return ' '.join(value.split())


def ir_frame(key):
    pulses = key.get('us')
    if (not isinstance(pulses, list) or not 11 <= len(pulses) <= 511
            or len(pulses) % 2 == 0
            or any(type(us) is not int or not 60 <= us < 16000 for us in pulses)
            or sum(pulses) > 250000):
        raise ValueError('Keine sendbare Impulsfolge. Bitte Taste erneut anlernen.')
    return 'carrier 38000\n' + ''.join(
        f'{"space" if i % 2 else "pulse"} {us}\n' for i, us in enumerate(pulses))


def send_frame(frame):
    try:
        subprocess.run(['/usr/bin/ir-ctl', '-d', '/dev/smartcar-ir-tx', '-s', '/dev/stdin'],
                       input=frame, text=True, capture_output=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('IR-Ausgabe fehlgeschlagen. Sender an GPIO16 prüfen.') from exc


class Remotes:
    def __init__(self,path):
        self.path=Path(path)
        self.lock=threading.RLock()
        self.network=threading.Lock()
        self.devices={}
        self.pending=None
        self.result=''
        self.rev=0
        self.broken=False
        if self.path.exists():
            try:
                self.devices=json.loads(self.path.read_text())
                if not isinstance(self.devices,dict):
                    raise ValueError()
                for d in self.devices.values():
                    if not isinstance(d['keys'],dict) or not isinstance(d['channels'],dict):
                        raise ValueError()
                    if d['kind'] not in ('fire','ir') or not name(d['name']):
                        raise ValueError()
                    if d['kind']=='fire':
                        ip(d['ip'])
            except (OSError,ValueError,TypeError,KeyError):
                self.devices={}
                self.broken=True
                self.result='Profildatei beschädigt. Bitte Sicherung prüfen.'

    def save(self,devices):
        if self.broken:
            raise ValueError('Profildatei prüfen.')
        fd,tmp=tempfile.mkstemp(dir=self.path.parent,prefix='.remote-')
        try:
            with os.fdopen(fd,'w') as stream:
                json.dump(devices,stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp,self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self.devices=devices
        self.rev+=1

    def learning(self):
        with self.lock:
            if self.pending and self.pending[2]<=time.monotonic():
                self.pending=None
                self.result='Lernzeit abgelaufen. Taste erneut anlernen.'
            return self.pending

    def is_tv_key(self,code):
        with self.lock:
            return any(v.get('code')==code for d in self.devices.values()
                       if d['kind']=='ir' for v in d['keys'].values())

    def capture(self,pulses,code=None):
        with self.lock:
            active=self.learning()
            if not active:
                return False
            if not code and (not 11<=len(pulses)<=511 or len(pulses)%2==0
                             or any(not 60<=v<16000 for v in pulses) or sum(pulses)<8000):
                return True
            uid,key,_=active
            new=copy.deepcopy(self.devices)
            new[uid]['keys'][key]=dict(code=code,us=list(pulses))
            self.pending=None
            try:
                self.save(new)
                self.result=f'{new[uid]["name"]} · {key} gelernt · '+(code or f'{len(pulses)} Impulszeiten')
                print('Geräte-IR: Taste gespeichert',flush=True)
            except OSError:
                self.result='Speichern fehlgeschlagen.'
            return True

    def progress(self):
        with self.lock:
            active=self.learning()
            return dict(rev=self.rev,result=self.result,remaining=max(0,int(active[2]-time.monotonic()+.99)) if active else 0)

    def snapshot(self):
        with self.lock:
            active=self.learning()
            return dict(rev=self.rev,result=self.result,remaining=max(0,int(active[2]-time.monotonic()+.99)) if active else 0,
                        keys=KEYS,fire=list(FIRE),devices=[
                            dict(d,id=uid,keys=list(d['keys'])) for uid,d in self.devices.items()])

    def edit(self,op,b):
        with self.lock:
            if op=='cancel':
                self.pending=None
                self.result='Lernen beendet.'
                return self.result
            if self.learning():
                raise ValueError('Zuerst Lernmodus beenden.')
            new=copy.deepcopy(self.devices)
            uid=b.get('id','')
            if not isinstance(uid,str) or (op!='add' and uid not in new):
                raise ValueError('Gerät auswählen.')
            if op in ('add','update'):
                label=name(b.get('name'))
                if any(k!=uid and d['name'].casefold()==label.casefold() for k,d in new.items()):
                    raise ValueError('Gerätename schon vergeben.')
                if op=='add':
                    kind=b.get('kind')
                    if kind not in ('ir','fire') or len(new)>=16:
                        raise ValueError('Gerätetyp prüfen. Maximal 16 Geräte.')
                    uid=secrets.token_hex(6)
                    new[uid]=dict(kind=kind,keys={},channels={})
                d=new[uid]
                d.update(name=label,ip=ip(b.get('ip')) if d['kind']=='fire' else '')
            elif op=='delete':
                del new[uid]
            else:
                d=new[uid]
                if d['kind']!='ir':
                    raise ValueError('Nur für Infrarot-Geräte.')
                if op in ('learn','forget'):
                    key=b.get('key')
                    if key not in KEYS:
                        raise ValueError('Taste auswählen.')
                    if op=='learn':
                        self.pending=(uid,key,time.monotonic()+30)
                        self.result=f'{d["name"]} · {key} · Taste kurz am IR-Empfänger drücken.'
                        return self.result
                    d['keys'].pop(key,None)
                elif op in ('channel','remove'):
                    label=name(b.get('name'))
                    channels=d['channels']
                    old=next((k for k in channels if k.casefold()==label.casefold()),label)
                    if op=='remove':
                        channels.pop(old,None)
                    else:
                        number=b.get('number')
                        if not isinstance(number,str) or not re.fullmatch('[0-9]{1,5}',number):
                            raise ValueError('Programmplatz mit 1–5 Ziffern eingeben.')
                        if len(channels)>=250 and old not in channels:
                            raise ValueError('Senderliste voll.')
                        channels[old]=dict(number=number,ok=b.get('ok') is True)
                else:
                    raise ValueError('Unbekannte Aktion.')
            self.save(new)
            self.result=''
            return 'Gespeichert.'

    def play(self,uid,action,label=None):
        with self.lock:
            d=self.devices.get(uid) if isinstance(uid,str) else None
            if not d or not isinstance(action,str):
                raise ValueError('Gerät und Taste auswählen.')
            if d['kind']=='ir':
                if action=='tune':
                    channel=d['channels'].get(name(label))
                    if not channel:
                        raise ValueError('Sender nicht gespeichert.')
                    seq=list(channel['number'])+(['OK'] if channel['ok'] else [])
                elif action in KEYS:
                    seq=[action]
                else:
                    raise ValueError('Unbekannte Taste.')
                missing=list(dict.fromkeys(k for k in seq if k not in d['keys']))
                if self.learning():
                    raise ValueError('Zuerst Lernmodus beenden.')
                if missing:
                    return ' → '.join(seq)+' · Noch lernen: '+', '.join(missing)+' · Nichts gesendet.'
                frames = [ir_frame(d['keys'][key]) for key in seq]
                for index, frame in enumerate(frames):
                    if index:
                        time.sleep(.15)
                    send_frame(frame)
                return d['name']+' · IR gesendet · '+' → '.join(seq)
            if action not in FIRE and action not in ('connect','disconnect'):
                raise ValueError('Keine direkte Senderwahl für Streaming-Apps.')
            if not self.network.acquire(False):
                raise ValueError('Fire TV ist beschäftigt.')
        try:
            return fire(d['ip'],action)
        finally:
            self.network.release()

    def apps(self,uid,query=None,*,pin=False):
        with self.lock:
            d=self.devices.get(uid) if isinstance(uid,str) else None
            if not d or d['kind']!='fire':
                raise ValueError('Bitte Fire TV auswählen.')
        if not self.network.acquire(False):
            raise ValueError('Fire TV ist beschäftigt.')
        try:
            if pin:
                return pin_remote(d['ip'],query)
            return fire_apps(d['ip'],query)
        finally:
            self.network.release()

    def chat(self,text):
        q=re.sub(r'^smartcar[ ,!]+','',' '.join(text.casefold().split())).strip(' .?!')
        launch=re.fullmatch(r'(?:starte|öffne|start|oeffne) (?:die app )?(.+?)(?: auf (?:dem )?fire ?(?:tv(?: stick)?|stick))?',q)
        with self.lock:
            sticks=[uid for uid,d in self.devices.items() if d['kind']=='fire']
            for uid,d in self.devices.items():
                prefix=d['name'].casefold()+' '
                if d['kind']=='ir' and q.startswith(prefix):
                    key=TV_ALIASES.get(q[len(prefix):])
                    if key:
                        return self.play(uid,key)
        if launch or q in ('fire tv apps','firestick apps','welche apps sind installiert'):
            if len(sticks)!=1:
                return 'Bitte einen Fire TV im Dashboard auswählen.'
            if launch:
                return self.apps(sticks[0],launch[1])
            return 'Startbare Apps · '+', '.join(a['name'] for a in self.apps(sticks[0]))
        station=re.fullmatch(r'schalte? (?:um )?auf (?:den )?(?:sender )?(.+)',q)
        with self.lock:
            if station:
                hits=[(uid,k) for uid,d in self.devices.items() for k in d['channels']
                      if k.casefold()==station[1]]
                if len(hits)!=1:
                    return 'Sender fehlt oder ist mehrfach vergeben. Bitte in der Senderliste auswählen.'
                return self.play(hits[0][0],'tune',hits[0][1])
            cmd=re.fullmatch(r'fire ?(?:tv|stick) (.+)',q)
            if not cmd:
                return None
            devices=[uid for uid,d in self.devices.items() if d['kind']=='fire']
            keys={k.casefold():k for k in FIRE}
            keys.update({'startseite':'Home','pause':'Play/Pause','abspielen':'Play/Pause','oben':'Hoch','unten':'Runter'})
            if len(devices)!=1 or cmd[1] not in keys:
                return 'Bitte einen Fire TV einrichten oder die Fernbedienung im Dashboard nutzen.'
        return self.play(devices[0],keys[cmd[1]])
