"""Run in the Pi virtual environment, without opening any real GPIOs."""
import socket
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import gpiod
import numpy as np
import upgrade


class EchoTest(unittest.TestCase):
    def setUp(self):
        gpio = MagicMock()
        with patch.dict(sys.modules, {'RPi': MagicMock(GPIO=gpio), 'RPi.GPIO': gpio}):
            import app
            self.app = app
        self.echo = MagicMock()
        self.echo.get_value.return_value = gpiod.line.Value.INACTIVE

    def edge(self, us, seq=1, rising=True):
        kind = gpiod.EdgeEvent.Type
        return SimpleNamespace(event_type=kind.RISING_EDGE if rising else kind.FALLING_EDGE,
                               timestamp_ns=1_000_000 + us * 1000, line_seqno=seq)

    def measure(self, *batches):
        self.echo.wait_edge_events.side_effect = [False] + [True]*len(batches) + [False]
        self.echo.read_edge_events.side_effect = batches
        with patch.object(time, 'monotonic_ns', return_value=1_000_000):
            return self.app.distance(self.echo)

    def test_short_pulse_and_delayed_delivery(self):
        self.assertEqual(self.measure([self.edge(100), self.edge(350,2,False)]), 4.2)
        self.assertEqual(self.measure([self.edge(120)], [self.edge(5520,2,False)]), 91.8)

    def test_stale_late_missing_and_incomplete_echoes(self):
        self.assertIsNone(self.measure())
        self.assertIsNone(self.measure([self.edge(10)]))
        self.assertIsNone(self.measure([self.edge(-20),self.edge(20,2,False)]))
        self.assertIsNone(self.measure([self.edge(10),self.edge(30011,2,False)]))
        self.assertIsNone(self.measure([self.edge(10),self.edge(50,3,False)]))
        self.assertIsNone(self.measure([self.edge(10),self.edge(50,2)]))

    def test_stuck_high_no_trigger(self):
        self.echo.get_value.return_value = gpiod.line.Value.ACTIVE
        self.app.GPIO.output.reset_mock()
        self.assertIsNone(self.measure())
        self.app.GPIO.output.assert_not_called()

    def test_startup_settling_and_stuck_line(self):
        val = gpiod.line.Value
        self.echo.get_value.side_effect = [val.ACTIVE,val.ACTIVE,val.INACTIVE]
        self.echo.wait_edge_events.return_value = True
        self.app.GPIO.output.reset_mock()
        with patch.object(time,'sleep'):
            self.app.settle_echo(self.echo)
        self.echo.read_edge_events.assert_called_once()
        self.echo.get_value.side_effect = None
        self.echo.get_value.return_value = val.ACTIVE
        self.echo.wait_edge_events.return_value = False
        self.app.settle_echo(self.echo)
        info = {}
        self.assertIsNone(self.app.distance(self.echo, info))
        self.assertEqual(info['reason'], 'Eingang bereits aktiv')
        self.app.GPIO.output.assert_not_called()

    def test_123ms_is_never_distance_and_next_valid_echo_works(self):
        self.echo.wait_edge_events.side_effect = [False,True,False,True,True]
        self.echo.read_edge_events.side_effect = [[self.edge(600)], [self.edge(123500,2,False)],
                                                 [self.edge(700,3),self.edge(2465,4,False)]]
        info = {}
        with patch.object(time,'monotonic_ns',return_value=1_000_000):
            self.assertIsNone(self.app.distance(self.echo, info))
            self.assertEqual(info['reason'],'Echo länger als 30 ms')
            self.assertEqual(self.app.distance(self.echo),30.0)
        self.assertIsNone(self.measure([self.edge(500),self.edge(24500,2,False)]))

    def test_no_return_then_recovery_and_rolling_window(self):
        samples = [None]*30+[30.1]*4
        def read(echo, details):
            v = samples.pop(0)
            if v is None:
                details.update(reason='Echo länger als 30 ms',pending=self.edge(600))
            return v
        self.echo.wait_edge_events.return_value = True
        self.echo.read_edge_events.return_value = [self.edge(123500,2,False)]
        self.app.GPIO.input.side_effect = None
        self.app.GPIO.input.return_value = 0
        with patch.object(self.app,'distance',side_effect=read), patch.object(self.app,'running') as run, \
             patch.object(time,'sleep'), patch('builtins.print') as report:
            run.is_set.side_effect = lambda: bool(samples)
            self.app.sample_sensors(self.echo)
        self.assertEqual(self.app.sensor_data['echo_valid'],4)
        self.assertEqual(self.app.sensor_data['echo_total'],30)
        self.assertEqual(self.app.sensor_data['distance'],30.1)
        self.assertIn('0/30 gültige Echos',str(report.call_args_list))
        self.assertIn('122.90 ms',str(report.call_args_list))
        self.assertIn('wieder drei',str(report.call_args_list))

    def test_distance_latch_and_tracking(self):
        readings = [4.9, None, 100]
        self.app.GPIO.input.side_effect = [1,0,1]*3
        with patch.object(self.app, 'distance', side_effect=readings), \
             patch.object(self.app, 'running') as run, patch.object(time,'sleep'):
            run.is_set.side_effect = [True]*3 + [False]
            self.app.sample_sensors(self.echo)
        self.assertTrue(self.app.sensor_data['near_latched'])
        self.assertEqual(self.app.sensor_data['distance'],100)
        self.assertEqual(self.app.sensor_data['tracking'],[1,0,1])


class InferenceTest(unittest.TestCase):
    def test_eof_and_invalid_frame(self):
        a,b = socket.socketpair()
        with a,b:
            with self.assertRaises(ValueError):
                upgrade.infer(a, np.zeros((3,4),np.uint8))
            b.close()
            with self.assertRaises((OSError, EOFError)):
                upgrade.infer(a, np.zeros(upgrade.FRAME_SHAPE,np.uint8))

    def test_request_response(self):
        a,b = socket.socketpair()
        def answer():
            with b, b.makefile('rb') as inp:
                raw = inp.read(320*240*3)
                if len(raw)==320*240*3:
                    b.sendall(b'[[], "Test"]\n')
        t=threading.Thread(target=answer,daemon=True)
        t.start()
        with a:
            a.settimeout(3)
            self.assertEqual(upgrade.infer(a,np.zeros(upgrade.FRAME_SHAPE,np.uint8)),[[],'Test'])
        t.join(3)
        self.assertFalse(t.is_alive())


if __name__ == '__main__':
    unittest.main()
