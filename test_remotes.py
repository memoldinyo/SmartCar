from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock
from ir141 import Receiver, Decoder
from remotes import Remotes, fire, ip


class DeviceTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict('os.environ', {'SMARTCAR_FIRE_TV_IPS': '192.0.2.51'})
        env.start()
        self.addCleanup(env.stop)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        tx=patch('remotes.send_frame')
        self.tx=tx.start()
        self.addCleanup(tx.stop)
        self.r=Remotes(self.root/'devices.json')
        self.r.edit('add',dict(kind='ir',name='TV'))
        self.uid=next(iter(self.r.devices))
        self.ir=Receiver(self.root/'ir',threading.Event(),MagicMock())
        self.ir.enabled=True
        self.ir.remote=self.r

    def change(self,op,**kw):
        return self.r.edit(op,dict(id=self.uid,**kw))

    def test_native_learn_nec_and_raw(self):
        before=self.ir.mapping.copy()
        p=[9000,4500]
        for byte in [0,255,0x16,0xe9]:
            for i in range(8):
                p.extend([560,1690 if byte&(1<<i) else 560])
        p.append(560)
        dec=Decoder(self.ir.receive)
        for key,pulses in [('1',p),('2',[900,850]*9+[900])]:
            self.change('learn',key=key)
            for i,us in enumerate(pulses):
                self.ir.feed_remote(dec,1-i%2,us)
            self.ir.feed_remote(dec,3,12664)
            self.assertFalse(self.r.learning())
        self.ir.execute.assert_not_called()
        self.assertEqual(self.ir.mapping,before)
        keys=Remotes(self.r.path).devices[self.uid]['keys']
        self.assertEqual(keys['1']['code'],'00:16')
        self.assertEqual(len(keys['2']['us']),19)
        self.change('forget',key='1')
        self.assertNotIn('1',self.r.devices[self.uid]['keys'])

    def test_channel(self):
        self.change('channel',name='ZDF HD',number='002',ok=True)
        text=self.r.chat('SmartCar, schalte um auf den Sender ZDF HD!')
        self.assertIn('0 → 0 → 2 → OK',text)
        self.assertIn('Nichts gesendet',text)
        for key in ('0','2','OK'):
            self.change('learn',key=key)
            self.r.capture([560,560]*11+[560],'00:16')
        self.assertIn('IR gesendet',self.r.chat('schalte auf zdf hd'))
        self.assertEqual(self.tx.call_count,4)
        self.assertTrue(self.tx.call_args.args[0].startswith('carrier 38000\npulse 560\nspace 560'))
        self.change('channel',name='ZDF HD',number='5',ok=False)
        self.assertNotIn('→ OK',self.r.chat('schalte auf zdf hd'))
        self.change('remove',name='ZDF HD')
        self.assertIn('fehlt',self.r.chat('schalte auf zdf hd'))

    def test_invalid_and_cancel(self):
        self.change('learn',key='1')
        self.r.capture([1,2,3])
        self.assertTrue(self.r.learning())
        self.change('cancel')
        with self.assertRaises(ValueError):
            self.change('channel',name='ZDF',number='12;3')
        self.change('update',name='Fernseher')
        self.change('delete')
        self.assertEqual(Remotes(self.r.path).devices,{})

    def test_tv_only(self):
        self.change('update',name='Samsung')
        self.change('learn',key='Lauter')
        self.r.capture([560,560]*11+[560],'00:16')
        self.ir.capture_until=0
        self.ir.receive('00:16',False)
        self.ir.execute.assert_not_called()
        self.assertIn('TV-Taste',self.ir.last['result'])
        self.assertIn('IR gesendet',self.r.chat('SmartCar, Samsung lauter'))
        self.assertIn('Sender +',self.r.chat('Samsung einen Sender hoch'))
        self.assertIn('Leiser',self.r.chat('Samsung leiser'))

    def test_launch(self):
        self.r.edit('add',dict(kind='fire',name='Stick',ip='192.0.2.51'))
        package='com.amazon.firetv.youtube'
        line=package+'/dev.cobalt.app.MainActivity'
        def fake(*args):
            if args[0]=='connect':return 'connected'
            if args[-1]=='get-state':return 'device'
            if args[-1]=='ro.product.model':return 'AFTMM'
            if 'query-activities' in args:return line+'\nbad;id/.Fake\ntest.app/.StubActivity'
            if args[-1]=='power':return 'mWakefulness=Awake'
            if 'dumpsys' in args:return 'mCurrentFocus=Window{u0 '+line+'}'
            if 'start' in args:return 'Starting'
            raise AssertionError(args)
        with patch('remotes.adb',side_effect=fake) as run,patch('remotes.time.sleep'):
            self.assertEqual(self.r.chat('Fire TV Apps'),'Startbare Apps · YouTube')
            self.assertIn('geöffnet',self.r.chat('SmartCar, starte YouTube auf dem Firestick.'))
            self.assertIn('geöffnet',self.r.chat('Öffne YouTube auf dem Fire TV Stick'))
            with self.assertRaises(ValueError):
                self.r.chat('Starte YouTube; id')
            self.assertEqual([x.args[-1] for x in run.call_args_list if 'start' in x.args],[line,line])

    def test_wake_and_pin(self):
        from remotes import fire_apps
        responses=['connected','device','AFTMM','com.amazon.firetv.youtube/.MainActivity','',
                   'mWakefulness=Dreaming','','Starting','mCurrentFocus=Window{u0 com.amazon.tv.parentalcontrols/.PINManagementActivity}']
        with patch('remotes.adb',side_effect=responses) as run,patch('remotes.time.sleep'):
            reply=fire_apps('192.0.2.51','YouTube')
            self.assertIn('PIN',reply)
            self.assertNotIn('geöffnet',reply)
            self.assertEqual(run.call_args_list[6].args[-3:],('input','keyevent','224'))
            self.assertEqual(run.call_count,9)

    def test_pin_pad_requires_active_prompt(self):
        from remotes import pin_remote
        pin='mCurrentFocus=Window{u0 com.amazon.tv.parentalcontrols/.PINManagementActivity}'
        start=['connected','device','AFTMM']
        with patch('remotes.adb',side_effect=start+['launcher']) as run:
            self.assertFalse(pin_remote('192.0.2.51','OK'))
            self.assertEqual(run.call_count,4)
        with patch('remotes.adb',side_effect=start+[pin,'','launcher']) as run,patch('remotes.time.sleep'):
            self.assertFalse(pin_remote('192.0.2.51','Hoch'))
            self.assertEqual(run.call_args_list[4].args[-3:],('input','keyevent','19'))
        with self.assertRaises(ValueError):
            pin_remote('192.0.2.51','12345')

    def test_fire(self):
        for addr in ('127.0.0.1','192.0.2.122','1.2.3.4','192.0.2.51;id'):
            with self.assertRaises(ValueError):
                ip(addr)
        self.r.edit('add',dict(kind='fire',name='Stick',ip='192.0.2.51'))
        with patch('remotes.adb',side_effect=['device','AFTTEST','']) as run:
            self.assertIn('Home',self.r.chat('Fire TV Home'))
            run.assert_called_with('-s','192.0.2.51:5555','shell','input','keyevent','3')
        with patch('remotes.adb',side_effect=['device','other']) as run:
            with self.assertRaises(ValueError):
                self.r.chat('Fire TV links')
            self.assertEqual(run.call_count,2)
        with patch('remotes.adb',side_effect=['','unauthorized']):
            with self.assertRaises(ValueError):
                fire('192.0.2.51','connect')
        with patch('remotes.adb') as run:
            self.r.chat('Fire TV shell')
            run.assert_not_called()
