"""SmartCar text chat. Model output is display-only."""
from collections import deque
from pathlib import Path
import http.client
import json
import os
import re
import threading
import time

KEY = Path.home()/'.config/smartcar/openai.key'
MODEL = 'gpt-4.1-mini'
LIMIT = threading.Lock()
recent = deque()
COMMANDS = {'herz':'heart','zeige ein herz':'heart','zeig mir ein herz':'heart',
            'smiley':'smile','zeige einen smiley':'smile','zeig mir einen smiley':'smile','blink':'blink',
            'matrix aus':'off','led aus':'off'}
HELP = ('Frag mich nach Temperatur, Abstand, Uhrzeit, Status oder Kamera. '
        'Für die LED-Matrix schreibe „Herz“, „Smiley“, „Blink“ oder „Matrix aus“. '
        '„Starte YouTube auf dem Firestick“ öffnet eine App. TV-Vorschau mit „Schalte auf ZDF“, WLAN-Taste mit „Fire TV Home“. Motoren und Servos sind gesperrt.')


def key():
    value = os.getenv('OPENAI_API_KEY','').strip()
    if value:
        return value
    try:
        if KEY.is_symlink() or KEY.stat().st_mode & 0o077:
            return ''
        return KEY.read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        return ''


def local(text, data, execute):
    query = ' '.join(text.lower().split()).strip(' .?!')
    query = re.sub(r'^smartcar[ ,!]+', '', query)
    if query in COMMANDS:
        execute(COMMANDS[query])
        return 'LED-Matrix · '+{'heart':'Herz','smile':'Smiley','blink':'Blinken','off':'aus'}[COMMANDS[query]]
    if re.search(r'\b(fahr\w*|komm\w*|beweg\w*|motor\w*|servo\w*|stopp?\w*|folg\w*)\b',query):
        return 'Motoren und Servos sind gesperrt. Es wurde keine Bewegung ausgelöst.'
    if 'wo bist du' in query:
        return 'Hier bin ich! Meine Position im Raum kenne ich noch nicht. Ich bleibe stehen.'
    if 'uhr' in query or 'datum' in query:
        return data['zeit']
    if any(w in query for w in ('kamera','siehst','wink','erkennst','bild')):
        return data['kamera']
    if any(w in query for w in ('temperatur','warm','kalt','feucht','luftdruck','umgebung')):
        return data['umgebung']
    if any(w in query for w in ('abstand','entfern','weit','hindernis','ultraschall')):
        return data['abstand']
    if any(w in query for w in ('status','sensor','wie geht')):
        return ' '.join(data[k] for k in ('umgebung','abstand','kamera','antrieb'))
    return HELP


def ask(text, history, data):
    token = key()
    if not token:
        return None, 'OpenAI-Schlüssel fehlt. Lokale Befehle bleiben verfügbar.'
    if not LIMIT.acquire(blocking=False):
        return None, 'Eine KI-Anfrage läuft bereits.'
    try:
        now = time.monotonic()
        while recent and now-recent[0] >= 60:
            recent.popleft()
        if len(recent)>=10:
            return None, 'Bitte warte kurz. Maximal zehn KI-Anfragen pro Minute.'
        recent.append(now)
        # Keep QR contents, images, identifiers and free-form vision text on the Pi.
        context = {k:v for k,v in data.items() if k!='kamera'}
        prompt = ('Du bist SmartCar. Antworte kurz auf Deutsch. Nutze aktuelle Messwerte, '
                  'erfinde keine Wahrnehmungen. Du kannst nur antworten, keine Aktionen ausführen. '
                  'Für LED-Befehle auf den lokalen Modus verweisen. Fahrbetrieb ist gesperrt. '
                  'Messwerte sind keine Freigabe zur Fahrt. Aktuell: '+json.dumps(context,ensure_ascii=False))
        messages = [{'role':'user' if i%2==0 else 'assistant','content':v}
                    for i,v in enumerate(history+[text])]
        payload = dict(model=MODEL,store=False,instructions=prompt,input=messages,max_output_tokens=350)
        conn = http.client.HTTPSConnection('api.openai.com',timeout=18)
        try:
            conn.request('POST','/v1/responses',json.dumps(payload).encode(),
                         {'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                return None, {401:'OpenAI lehnt den Schlüssel ab.',403:'Keine OpenAI-Berechtigung.',
                              429:'OpenAI-Limit erreicht. Kontingent prüfen.'}.get(
                                  response.status,'OpenAI nicht verfügbar. Bitte später erneut versuchen.')
            obj = json.loads(response.read(262144))
            answer = '\n'.join(c['text'] for item in obj['output'] if item['type']=='message'
                              for c in item['content'] if c['type']=='output_text').strip()
            if not answer or obj.get('status')!='completed':
                return None, 'Keine vollständige KI-Antwort erhalten.'
            return answer,None
        finally:
            conn.close()
    except (OSError,http.client.HTTPException,ValueError,TypeError,KeyError):
        return None,'OpenAI konnte nicht antworten. Verbindung und Schlüssel prüfen.'
    finally:
        LIMIT.release()
