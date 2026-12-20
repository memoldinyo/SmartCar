"""Run in a disposable copy. No real credentials or GPIO required."""
from datetime import datetime
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class Integration(unittest.TestCase):
    def test_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in Path(__file__).resolve().parent.iterdir():
                if path.suffix in ('.py', '.html'):
                    shutil.copyfile(str(path), str(root / path.name))
            salt = os.urandom(16)
            password = os.urandom(16).hex()
            config = dict(salt=salt.hex(), secret=os.urandom(32).hex(),
                          digest=hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 250000).hex())
            (root/'.smartcar14-auth.json').write_text(json.dumps(config))
            sys.path.insert(0, tmp)
            gpio = MagicMock()
            try:
                with patch.dict(sys.modules, {'RPi': MagicMock(GPIO=gpio), 'RPi.GPIO': gpio}):
                    import dashboard141 as dash
                    self.assertEqual(Path(dash.__file__).parent, root)
                    self.check_routes(dash, password)
                    allowed = {4, 8, 9, 14, 17, 18, 19}
                    self.assertTrue(gpio.setup.called)
                    for call in gpio.setup.call_args_list:
                        self.assertIn(call[0][0], allowed)
                    gpio.reset_mock()
                    for action in ('forward','back','left','right','stop','servo','motor'):
                        self.assertEqual(dash.execute(action), 'Gesperrt / keine Aktion')
                    gpio.output.assert_not_called()
                    gpio.PWM.assert_not_called()
                    gpio.setup.assert_not_called()
            finally:
                sys.path.remove(tmp)

    def check_routes(self, dash, password):
        app = dash.app
        app.testing = True
        c = app.test_client()
        header = {'X-SmartCar': '1'}
        def post(path, data):
            return c.post(path, headers=header, json=data)
        def body(response):
            return json.loads(response.data.decode())
        paths = ['/v142/status','/v141/environment','/v141/ir','/v14/status',
                 '/sensors','/video','/v14/photo']
        for path in paths:
            self.assertEqual(c.get(path).status_code, 401, path)
        self.assertEqual(c.post('/login', json={}).status_code, 403)
        self.assertEqual(c.get('/v171/remote').status_code,401)
        self.assertEqual(post('/v171/remote',{'op':'add'}).status_code,401)
        self.assertEqual(post('/v170/chat',dict(mode='local',text='Herz')).status_code,401)
        url = '/v14/power/'
        with patch.object(dash.d.subprocess, 'run') as run:
            self.assertEqual(post(url+'reboot', {'confirm':'reboot'}).status_code, 401)
            self.assertEqual(post('/login', {'password': password}).status_code, 200)
            self.assertEqual(c.get(url+'reboot').status_code, 405)
            self.assertEqual(c.post(url+'reboot',json={'confirm':'reboot'}).status_code, 403)
            self.assertEqual(post(url+'poweroff',{'confirm':'reboot'}).status_code, 400)
            self.assertEqual(post(url+'other',{'confirm':'other'}).status_code, 400)
            with patch.dict(dash.d.recording, active=True):
                self.assertEqual(post(url+'reboot',{'confirm':'reboot'}).status_code, 409)
            run.assert_not_called()
            run.side_effect = OSError()
            self.assertEqual(post(url+'poweroff',{'confirm':'poweroff'}).status_code,503)
            run.side_effect = None
            for key,method in [('poweroff','PowerOff'),('reboot','Reboot')]:
                with patch.object(dash.d,'power_until',0):
                    run.reset_mock()
                    self.assertEqual(post(url+key,{'confirm':key}).status_code,200)
                    self.assertEqual(run.call_args[0][0][-3:],[method,'b','false'])
                    self.assertEqual(post(url+key,{'confirm':key}).status_code,409)
                    self.assertEqual(post('/v14/record/start',{}).status_code,409)
                    run.assert_called_once()
        self.assertEqual(app.permanent_session_lifetime.total_seconds(), 7200)
        self.assertFalse(app.config['SESSION_REFRESH_EACH_REQUEST'])
        self.assertIn(b'1.7.2', c.get('/').data)
        dash.d.base.sensor_data = dict(distance=4, near_latched=True)
        status = c.get('/v142/status')
        self.assertNotIn('Set-Cookie', status.headers)
        data = body(status)
        clock = data['clock']
        dt = datetime.fromisoformat(clock['local'])
        self.assertIsNotNone(dt.utcoffset())
        self.assertTrue(clock['zone'])
        self.assertLess(abs((datetime.now().astimezone()-dt).total_seconds()), 3)
        self.assertIn(b'id="piTime"', c.get('/').data)
        self.assertIn(b'id="piDate"', c.get('/').data)
        self.assertTrue(data['sensors']['near_latched'])
        for key, path in zip(['environment','ir','system','sensors'],paths[1:5]):
            self.assertEqual(data[key], body(c.get(path)), key)
        self.assertEqual(post('/vision/wave',{}).status_code,200)
        wave_status = body(c.get('/v142/status'))
        self.assertEqual(wave_status['system']['mode'],'wave')
        self.assertEqual(wave_status['sensors']['vision_info'],'Keine aktive Kamera')
        self.assertEqual(post('/vision/normal',{}).status_code,200)
        self.assertEqual(post('/vision/drive',{}).status_code,400)
        path='/v170/chat'
        self.assertEqual(c.post(path,json={}).status_code,403)
        for text in ('',' '*3,'ä'*501,[],{}):
            self.assertEqual(post(path,dict(mode='local',text=text)).status_code,400)
        def chat(text,mode='local'):
            return post(path,dict(mode=mode,text=text))
        self.assertIn('Nahbereich',body(chat('Abstand'))['reply'])
        dash.d.base.sensor_data=dict(distance=23.8,near_latched=False)
        self.assertIn('23,8',body(chat('Wie weit ist das Hindernis?'))['reply'])
        with patch.object(dash.env,'snapshot',return_value=dict(online=False)):
            self.assertIn('nicht verfügbar',body(chat('Temperatur'))['reply'])
        with patch.object(dash.env,'snapshot',return_value=dict(online=True,temperature=21.4,humidity=42,pressure=987)):
            self.assertIn('21,4',body(chat('Wie warm ist es?'))['reply'])
        with patch.object(dash.d.matrix,'matrix_display') as display:
            self.assertTrue(body(chat('SmartCar, zeig mir ein Herz!'))['ok'])
            display.assert_called_once_with(dash.d.matrix_rows(dash.d.HEART))
            self.assertTrue(body(chat('Matrix aus'))['ok'])
            self.assertEqual(display.call_count,2)
        with patch.object(dash,'execute') as run:
            self.assertIn('gesperrt',body(chat('Fahre zu mir'))['reply'])
            run.assert_not_called()
            self.assertIn('Herz',body(chat('Zeig mir ein Herz'))['reply'])
            run.assert_called_once_with('heart')
            with patch.object(dash.smartchat,'key',return_value=''):
                self.assertEqual(chat('Frage','openai').status_code,503)
            with patch.object(dash.smartchat,'key',return_value='fake'), patch.object(dash.smartchat.http.client,'HTTPSConnection') as conn:
                res=conn.return_value.getresponse.return_value
                res.status=200
                res.read.return_value=b'{"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"Herz"}]}]}'
                self.assertEqual(body(chat('Frage','openai'))['reply'],'Herz')
                payload=json.loads(conn.return_value.request.call_args.args[2])
                self.assertFalse(payload['store'])
                self.assertIn('23,8',payload['instructions'])
                self.assertNotIn('fake',str(payload))
                for status in (401,429,500):
                    res.status=status
                    self.assertEqual(chat('Frage','openai').status_code,503)
                conn.return_value.request.side_effect=TimeoutError()
                self.assertEqual(chat('Frage','openai').status_code,503)
                run.assert_called_once_with('heart')
        remote='/v171/remote'
        self.assertEqual(c.post(remote,json={}).status_code,403)
        uid=body(post(remote,dict(op='add',name='TV',kind='ir')))['state']['devices'][0]['id']
        self.assertEqual(post(remote,dict(op='channel',id=uid,name='ZDF',number='24',ok=True)).status_code,200)
        self.assertIn('2 → 4 → OK',body(chat('Schalte auf ZDF'))['reply'])
        self.assertEqual(post(remote,dict(op='learn',id=uid,key='4')).status_code,400)
        self.assertEqual(post('/v141/ir/learn',dict(action='photo',label='Test')).status_code,400)
        self.assertEqual(post(remote,dict(op='apps',id=uid)).status_code,400)
        self.assertEqual(post(remote,dict(op='launch',id=uid,package='anything')).status_code,400)
        dash.ir.ready=True
        self.assertEqual(post(remote,dict(op='learn',id=uid,key='4')).status_code,200)
        dash.ir.receive('00:45',False)
        self.assertEqual(body(c.get(remote))['devices'][0]['keys'],['4'])
        perf = '/v142/performance'

        self.assertEqual(c.post(perf,json={'paused':True}).status_code,403)
        self.assertEqual(post(perf, {'fps':True}).status_code, 400)
        self.assertEqual(post(perf, {'profile':'eco','paused':True}).status_code, 200)
        self.assertEqual(body(c.get('/v142/status'))['performance']['settings']['fps'],10)
        self.assertEqual(c.get('/video').status_code,409)
        self.assertEqual(post('/v14/record/start',{}).status_code,409)
        self.assertEqual(c.get('/v14/photo').status_code,503)
        self.assertEqual(post(perf, {'paused':False}).status_code, 200)
        dash.d.recording['active'] = True
        self.assertEqual(post(perf, {'profile':'quality'}).status_code,409)
        dash.d.recording['active'] = False
        self.assertEqual(dash.execute('forward'), 'Gesperrt / keine Aktion')
        self.assertEqual(post('/logout',{}).status_code,200)
        self.assertEqual(c.get('/v142/status').status_code,401)

    def test_rollback_layout(self):
        import deploy_remote as helper
        with tempfile.TemporaryDirectory() as tmp:
            folders = [Path(tmp)/name for name in ('root','old','new')]
            for folder in folders:
                folder.mkdir()
                for name in helper.FILES:
                    if folder == folders[2] or name not in helper.OPTIONAL_BEFORE:
                        (folder/name).write_text('new' if folder == folders[2] else 'old')
            live, old, new = folders
            with patch.object(helper, 'ROOT', live):
                helper.replace_files(new)
                self.assertEqual(helper.hashes(live),helper.hashes(new))
                helper.replace_files(old)
                self.assertEqual(helper.hashes(live),helper.hashes(old))
                self.assertFalse((live/helper.NEW_FILE).exists())
                self.assertFalse((live/'wave_gesture.py').exists())
                self.assertFalse((live/'smartchat.py').exists())


if __name__ == '__main__':
    unittest.main()
