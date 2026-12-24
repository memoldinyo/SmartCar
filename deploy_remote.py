#!/usr/bin/env python3
"""SmartCar deployment helper, compatible with Python 3.7. Run as pi, not root."""
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path('/home/pi/SmartCar-V2')
HOME = Path('/home/pi')
SERVICE = 'smartcar.service'
FILES = ('app.py', 'dashboard14.py', 'dashboard14.html', 'dashboard141.py',
         'dashboard141.html', 'environment_monitor.py', 'extras.py', 'ir141.py',
         'ledtext.py', 'login14.html', 'matrix.py', 'upgrade.py', 'performance142.py', 'wave_gesture.py','smartchat.py','remotes.py','battery_monitor.py','motor_bench.py','drive_guard.py','look_around.py','explore.py','rooms.py','greeting.py','people.py','radar_servo.py','servo_pulse.py')
NEW_FILE = 'performance142.py'
OPTIONAL_BEFORE = {NEW_FILE, 'wave_gesture.py', 'smartchat.py', 'remotes.py', 'battery_monitor.py','motor_bench.py','drive_guard.py','look_around.py','explore.py','rooms.py','greeting.py','people.py','radar_servo.py','servo_pulse.py'}


def run(*args):
    subprocess.run(args, check=True)


def service_info():
    out = subprocess.check_output(['systemctl', 'show', SERVICE, '-p', 'User',
                                  '-p', 'ExecStart', '-p', 'NeedDaemonReload',
                                  '-p', 'ActiveState'], universal_newlines=True)
    return dict(line.split('=', 1) for line in out.splitlines() if '=' in line)


def preflight(require_active=True):
    info = service_info()
    if info.get('NeedDaemonReload') != 'no':
        raise RuntimeError('Systemd-Konfiguration unklar/geaendert. Erst manuell pruefen, kein daemon-reload automatisch.')
    if info.get('User') != 'pi' or '/home/pi/SmartCar-V2/dashboard141.py' not in info.get('ExecStart', ''):
        raise RuntimeError('Unerwartete Dienstkonfiguration.')
    if require_active and info.get('ActiveState') != 'active':
        raise RuntimeError('Dienst ist nicht aktiv. Erst Ursache klaeren.')
    if ROOT.is_symlink() or not ROOT.is_dir():
        raise RuntimeError('Unerwarteter Projektpfad.')
    for name in FILES:
        p = ROOT / name
        if name in OPTIONAL_BEFORE and not p.is_symlink() and not p.exists():
            continue
        if p.is_symlink() or not p.is_file() or not os.access(str(p), os.W_OK):
            raise RuntimeError('Datei fehlt, ist ein Link oder nicht beschreibbar: ' + name)


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def hashes(directory):
    return {n: (None if n in OPTIONAL_BEFORE and not (directory / n).exists()
                else sha(directory / n)) for n in FILES}


def unpack(archive, target):
    target.mkdir(mode=0o700)
    with tarfile.open(str(archive), 'r:') as tar:
        members = tar.getmembers()
        if len(members) != len(FILES) or set(m.name for m in members) != set(FILES):
            raise RuntimeError('Archiv enthaelt unerwartete oder fehlende Dateien.')
        for m in members:
            if not m.isfile() or not 0 < m.size <= 10 * 1024 * 1024:
                raise RuntimeError('Ungueltige Archivdatei: ' + m.name)
            with tar.extractfile(m) as src, (target / m.name).open('xb') as dst:
                shutil.copyfileobj(src, dst)
    for name in FILES:
        if name.endswith('.py'):
            compile((target / name).read_bytes(), name, 'exec')
    print('Python-Syntax auf Zielsystem erfolgreich.', flush=True)


def replace_files(source):
    # Replace individually, only while the service is stopped. Preserve mode.
    for name in FILES:
        dst = ROOT / name
        if name in OPTIONAL_BEFORE and not (source / name).exists():
            # Earlier releases may not contain the new module.
            if dst.exists():
                dst.unlink()
            continue
        mode = stat.S_IMODE(dst.stat().st_mode) if dst.exists() else 0o644
        fd, tmp = tempfile.mkstemp(prefix='.deploy-', dir=str(ROOT))
        try:
            with os.fdopen(fd, 'wb') as out, (source / name).open('rb') as inp:
                shutil.copyfileobj(inp, out)
                os.fchmod(out.fileno(), mode)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, str(dst))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def http_status(path):
    conn = http.client.HTTPConnection('127.0.0.1', 8080, timeout=2)
    try:
        conn.request('GET', path)
        resp = conn.getresponse()
        return resp.status
    finally:
        conn.close()


def health():
    # No password required or transmitted. This is only a smoke test.
    deadline = time.monotonic() + 40
    stable = 0
    while time.monotonic() < deadline:
        try:
            good = (service_info().get('ActiveState') == 'active' and
                    http_status('/login') == 200 and
                    http_status('/v141/environment') == 401 and
                    (not (ROOT / NEW_FILE).exists() or http_status('/v142/status') == 401))
        except (OSError, http.client.HTTPException, subprocess.CalledProcessError):
            good = False
        stable = stable + 1 if good else 0
        if stable >= 3:
            print('Dienst aktiv; Login HTTP 200; geschuetzte API HTTP 401.', flush=True)
            return
        time.sleep(2)
    raise RuntimeError('Dienst/HTTP-Smoke-Test fehlgeschlagen.')


def check_service_permissions():
    # Validate exactly the commands used below, including on NOPASSWD systems
    # whose sudo policy still prompts for the unrelated "sudo -v" operation.
    for action in ('stop', 'start'):
        run('sudo', '-n', '-l', '/bin/systemctl', action, SERVICE)


def ctl(action):
    run('sudo', '-n', '/bin/systemctl', action, SERVICE)
    if action == 'stop' and service_info().get('ActiveState') != 'inactive':
        raise RuntimeError('Dienst konnte nicht sicher gestoppt werden.')


def restore(source):
    ctl('stop')
    replace_files(source)
    ctl('start')
    health()


def interrupted(signum, frame):
    raise InterruptedError('Signal ' + str(signum))


def apply(stage, expected):
    preflight()
    if (ROOT / 'media14/recording.tmp.avi').exists():
        raise RuntimeError('Aufnahmedatei aktiv oder noch nicht abgeschlossen.')
    health()
    archive = stage / 'release.tar'
    if sha(archive) != expected:
        raise RuntimeError('SHA256 des Archivs stimmt nicht.')
    unpack(archive, stage / 'candidate')
    backup = stage / 'backup'
    backup.mkdir(mode=0o700)
    for name in FILES:
        if name in OPTIONAL_BEFORE and not (ROOT / name).exists():
            continue
        shutil.copy2(str(ROOT / name), str(backup / name))
    meta = {'before': hashes(backup), 'after': hashes(stage / 'candidate')}
    (stage / 'manifest.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
    print('Sicherung: ' + str(backup), flush=True)
    if hashes(ROOT) != meta['before']:
        raise RuntimeError('Quelldateien wurden waehrend der Sicherung geaendert.')
    if meta['before'] == meta['after']:
        print('Keine Dateiaenderungen. Kein Neustart erforderlich.', flush=True)
        return
    check_service_permissions()
    preflight()
    if (ROOT / 'media14/recording.tmp.avi').exists():
        raise RuntimeError('Aufnahme aktiv, kein Neustart.')
    try:
        ctl('stop')
        replace_files(stage / 'candidate')
        if hashes(ROOT) != meta['after']:
            raise RuntimeError('Dateipruefung nach Installation fehlgeschlagen.')
        ctl('start')
        health()
        (stage / 'applied').touch()
    except BaseException:
        print('Deployment fehlgeschlagen. Automatischer Rollback wird versucht.', file=sys.stderr, flush=True)
        try:
            restore(backup)
            print('Alter Dateistand wiederhergestellt; Smoke-Test OK.', flush=True)
        except BaseException as e:
            print('ROLLBACK FEHLGESCHLAGEN: ' + str(e) + '\nSicherung: ' + str(backup), file=sys.stderr, flush=True)
        raise
    print('Deployment erfolgreich. Browser- und Hardwaretest noch erforderlich.', flush=True)
    print('Manueller Rollback: python3 ' + str(stage / 'deploy_remote.py') + ' rollback', flush=True)


def rollback(stage):
    preflight(require_active=False)
    if not (stage / 'applied').is_file():
        raise RuntimeError('Kein erfolgreich angewendetes Deployment in diesem Ordner.')
    meta = json.loads((stage / 'manifest.json').read_text(encoding='utf-8'))
    if hashes(stage / 'backup') != meta['before'] or hashes(stage / 'candidate') != meta['after']:
        raise RuntimeError('Sicherung/Kandidat stimmt nicht mit Manifest ueberein.')
    if hashes(ROOT) != meta['after']:
        raise RuntimeError('Aktueller Code wurde seit diesem Deployment geaendert; kein blindes Zuruecksetzen.')
    check_service_permissions()
    try:
        restore(stage / 'backup')
    except BaseException:
        print('Rollback fehlgeschlagen; Wiederherstellung des zuletzt installierten Codes wird versucht.', file=sys.stderr, flush=True)
        try:
            restore(stage / 'candidate')
        except BaseException as e:
            print('Wiederherstellung fehlgeschlagen: ' + str(e), file=sys.stderr, flush=True)
        raise
    (stage / 'applied').unlink()
    print('Vorheriger Stand wiederhergestellt.', flush=True)


def main():
    if os.getuid() == 0:
        raise RuntimeError('Als pi starten, nicht als root.')
    stage = Path(__file__).resolve().parent
    if stage.parent != HOME or not stage.name.startswith('SmartCar-Deploy-'):
        raise RuntimeError('Unerwarteter Deployment-Ordner.')
    with (HOME / '.smartcar-deploy.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGHUP, interrupted)
        if len(sys.argv) == 3 and sys.argv[1] == 'apply':
            apply(stage, sys.argv[2])
        elif sys.argv[1:] == ['rollback']:
            rollback(stage)
        else:
            raise RuntimeError('Ungueltiger Aufruf.')


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as e:
        print('ABBRUCH: ' + str(e), file=sys.stderr, flush=True)
        sys.exit(1)
