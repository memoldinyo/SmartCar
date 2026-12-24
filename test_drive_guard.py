"""Automatic stop, with sensors and motors replaced by fakes."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
import drive_guard as guard
import motor_bench as motors
import radar_servo as servo
from test_drive_hold import FakeGPIO

FREE = (None, 'Echo länger als 30 ms')


class GuardTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        radar = Path(folder.name)/'radar.json'
        radar.write_text('{"Links":2500,"Mitte":1500,"Rechts":500}')
        self.floor, self.reading = [0, 0, 0], FREE
        for target, name, value in (
                (servo, 'AXES', dict(servo.AXES, radar=(5, radar, servo.NAMES))),
                (servo, 'last_commands', {'radar': 1500}),
                (motors, 'BALANCE', Path(folder.name)/'balance.json'),
                (motors, 'profiles', lambda: {m: dict(position=p, invert=True, pwm=30)
                                              for m, p in zip(motors.PINS, motors.POSITIONS[1:])}),
                (guard, 'tracking', lambda: self.floor),
                (guard, 'enabled', True), (guard, 'echo', None), (guard, 'measured', None)):
            self.enterContext(patch.object(target, name, value))
        self.move = self.enterContext(patch.object(servo, 'move'))
        self.gpio = FakeGPIO()
        self.driven = threading.Event()
        start = self.gpio.tx_pulse

        def tx_pulse(h, pin, on, off, *rest):
            if on:
                self.driven.set()
            start(h, pin, on, off, *rest)
        self.gpio.tx_pulse = tx_pulse
        self.enterContext(patch.dict(sys.modules, lgpio=self.gpio))
        app = Flask(__name__)
        motors.register(app)
        self.app = app
        self.done = threading.Event()
        worker = threading.Thread(target=self.measure)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.done.set)
        self.assertTrue(self.wait_until(lambda: guard.measured))

    def wait_until(self, condition):
        end = time.monotonic()+2
        while not condition() and time.monotonic() < end:
            time.sleep(.005)
        return condition()

    def measure(self):
        while not self.done.wait(.01):
            if self.reading:
                guard.note(*self.reading)

    def drive(self, direction='vor', speed=50, duration=100, **more):
        self.driven.clear()
        with self.app.test_client() as client:
            return client.post('/drive', json=dict(direction=direction, speed=speed, duration=duration, **more))

    def assert_stopped(self, response, text):
        self.assertEqual(response.status_code, 409, response.json)
        self.assertIn(text, response.json['error'])
        self.assertFalse(any(self.gpio.level.values()))
        self.assertFalse(self.gpio.active)
        self.assertFalse(guard.moving.is_set())

    def during(self, change, **drive):
        """Start a long drive, then change something and return answer and stopping time."""
        result = []
        thread = threading.Thread(target=lambda: result.append(self.drive(duration=3000, **drive)))
        thread.start()
        self.assertTrue(self.driven.wait(1), [r.json for r in result])
        self.assertTrue(guard.moving.is_set())
        time.sleep(.05)
        start = time.monotonic()
        change()
        thread.join(4)
        return result[0], time.monotonic()-start

    def test_free_way_is_driven_to_the_end(self):
        self.assertEqual(self.drive().status_code, 200)
        self.assertTrue(self.driven.is_set())
        self.assertFalse(guard.moving.is_set())

    def test_obstacle_blocks_only_driving_ahead(self):
        self.reading = (30, '')
        self.assertTrue(self.wait_until(lambda: guard.echo))
        for direction in ('vor', 'vor-links', 'vor-rechts'):
            self.assert_stopped(self.drive(direction), 'Hindernis in 30 cm')
            self.assertFalse(self.driven.is_set())
        for direction in ('links', 'rechts', 'zurück', 'zurück-links', 'zurück-rechts'):
            self.assertEqual(self.drive(direction, duration=20).status_code, 200, direction)

    def test_faster_means_earlier(self):
        self.assertEqual([guard.stop_distance(s) for s in (28, 50, 100)], [29, 40, 65])
        self.reading = (50, '')
        self.assertEqual(self.drive(speed=50, duration=20).status_code, 200)
        self.assertEqual(self.drive(speed=100, duration=20).status_code, 409)

    def test_missing_floor_leaves_only_the_way_back(self):
        self.floor = [0, 0, 1]
        for direction in ('vor', 'vor-links', 'vor-rechts', 'links', 'rechts'):
            self.assert_stopped(self.drive(direction), 'Kein Boden')
            self.assertFalse(self.driven.is_set())
        self.assertEqual(self.drive('zurück', duration=20).status_code, 200)

    def test_stops_while_driving(self):
        response, seconds = self.during(lambda: setattr(self, 'floor', [1, 1, 1]))
        self.assert_stopped(response, 'Kein Boden')
        self.assertLess(seconds, .2)
        self.floor = [0, 0, 0]
        response, seconds = self.during(lambda: setattr(self, 'reading', (35, '')))
        self.assert_stopped(response, 'Hindernis in 35 cm')
        self.assertLess(seconds, .2)

    def test_stops_in_hold_mode(self):
        with self.app.test_client() as client:
            token = client.post('/drive/hold', json=dict(op='prepare')).json['token']
        response, _ = self.during(lambda: setattr(self, 'floor', [1, 0, 0]), token=token)
        self.assert_stopped(response, 'Kein Boden')
        # The next command must not have to wait for the old release to run out.
        self.assertEqual(self.drive('zurück', duration=20).status_code, 200)

    def test_silent_sensor_stops(self):
        for silent in (None, (None, 'Kein Impulsbeginn')):
            self.reading = FREE
            time.sleep(.05)
            response, seconds = self.during(lambda: setattr(self, 'reading', silent))
            self.assert_stopped(response, 'keine Messwerte')
            self.assertLess(seconds, .8)

    def test_lost_echo_after_a_close_one_is_not_free(self):
        self.reading = (10, '')
        time.sleep(.05)
        self.reading = FREE
        self.assert_stopped(self.drive(), 'Hindernis in 10 cm')

    def test_single_bad_floor_reading_is_ignored(self):
        watch = guard.Watch('links', 50)
        self.floor = [1, 0, 0]
        self.assertIsNone(watch.check())
        self.floor = [0, 0, 0]
        self.assertIsNone(watch.check())
        self.floor = [1, 0, 0]
        self.assertIsNone(watch.check())
        self.assertIn('Kein Boden', watch.check())

    def test_sensor_is_turned_forward_once(self):
        servo.last_commands.clear()
        self.assertEqual(self.drive('zurück', duration=20).status_code, 200)
        self.move.assert_not_called()
        for _ in range(2):
            self.assertEqual(self.drive(duration=20).status_code, 200)
        self.move.assert_called_once_with(1500, 5)

    def test_turning_the_sensor_away_stops(self):
        response, _ = self.during(lambda: servo.last_commands.update(radar=2000))
        self.assert_stopped(response, 'nicht mehr nach vorn')

    def test_stop_while_the_sensor_turns(self):
        servo.last_commands.clear()
        self.move.side_effect = lambda *a: self.drive('stopp')
        self.assertEqual(self.drive().status_code, 200)
        self.assertFalse(self.driven.is_set())
        self.assertFalse(any(self.gpio.level.values()))

    def test_missing_centre_is_reported(self):
        servo.AXES['radar'][1].write_text('{}')
        response = self.drive()
        self.assertEqual(response.status_code, 400)
        self.assertIn('Mitte', response.json['error'])

    def test_switch(self):
        self.floor = [1, 1, 1]
        with self.app.test_client() as client:
            for bad in ({}, {'enabled': 1}, []):
                self.assertEqual(client.post('/drive/guard', json=bad).status_code, 400)
            self.assertFalse(client.post('/drive/guard', json=dict(enabled=False)).json['enabled'])
            self.assertEqual(self.drive(duration=20).status_code, 200)
            client.post('/drive/guard', json=dict(enabled=True))
        self.assertEqual(self.drive().status_code, 409)

    def test_measures_faster_while_driving(self):
        self.assertEqual(guard.pause(), .2)
        guard.moving.set()
        self.addCleanup(guard.moving.clear)
        self.assertEqual(guard.pause(), .05)


if __name__ == '__main__':
    unittest.main()
