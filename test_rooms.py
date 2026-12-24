"""Capturing and recognising simulated rooms: a random panorama seen by a turning camera."""
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
from flask import Flask
import numpy as np

import drive_guard as guard
import look_around as look
import motor_bench as motors
import radar_servo as servo
import rooms

PER_DEGREE = 10


def panorama(seed):
    """Random furniture on a wall around the car, 360 degrees wide."""
    random = np.random.default_rng(seed)
    wall = np.full((480, 360*PER_DEGREE), 90, np.uint8)
    for _ in range(420):
        x, y = random.integers(0, wall.shape[1]), random.integers(0, 480)
        w, h, grey = random.integers(15, 120), random.integers(15, 120), int(random.integers(20, 235))
        cv2.rectangle(wall, (int(x), int(y)), (int(x+w), int(y+h)), grey, -1)
    return wall


def view(wall, angle, noise=0):
    """What the camera sees in one direction, as a JPEG file."""
    columns = np.degrees(np.arctan((np.arange(640)/640-.5)/look.FOCAL))
    picture = wall[:, np.round((angle+columns)*PER_DEGREE).astype(int) % wall.shape[1]].astype(int)
    picture = picture+np.random.default_rng(noise).normal(0, 6, picture.shape)
    return cv2.imencode('.jpg', np.clip(picture, 0, 255).astype(np.uint8), [1, 75])[1].tobytes()


class PictureTest(unittest.TestCase):
    def test_turning_is_measured(self):
        wall = panorama(1)
        first = rooms.features(view(wall, 100, 1))
        for degrees in (-20, 5, 14, 25):
            self.assertAlmostEqual(rooms.turned(first, rooms.features(view(wall, 100+degrees, 2))), degrees, delta=1)
        self.assertIsNone(rooms.turned(first, rooms.features(view(wall, 250, 2))))

    def test_blank_picture(self):
        blank = rooms.features(cv2.imencode('.jpg', np.full((240, 320), 40, np.uint8))[1].tobytes())
        self.assertIsNone(rooms.common(blank, blank))

    def test_outline_joins_both_halves(self):
        def half(*values):
            return [dict(angle=a, cm=v, state='fehler' if v == 'x' else 'ok') for a, v in zip((0, 90, 180), values)]
        self.assertEqual(rooms.outline(half(100, 200, 300), half(290, 250, 120), 180),
                         [dict(angle=a, cm=c) for a, c in ((0, 200), (90, 290), (180, 250), (270, 100))])
        # Turned only 135 degrees: the halves overlap and a gap remains.
        self.assertEqual([p['angle'] for p in rooms.outline(half(1, 2, 3), half(4, 5, 6), 135)],
                         [0, 45, 90, 135, 225, 270])
        self.assertEqual(rooms.outline(half('x', None, 3), half(4, 'x', 6), 180),
                         [dict(angle=0, cm=None), dict(angle=90, cm=3), dict(angle=270, cm=6)])


class RoomTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)/'rooms'
        axes = {axis: (pin, Path(folder.name)/path.name, names) for axis, (pin, path, names) in servo.AXES.items()}
        for path in (axes['radar'][1], axes['pan'][1]):
            path.write_text('{"Links":2500,"Mitte":1500,"Rechts":500}')
        self.wall, self.heading, self.shot, self.step = panorama(1), 0, 0, 11
        self.floor = [0, 0, 0]
        self.camera = Mock(photo=self.photo)
        self.camera.settings.get.return_value = dict(paused=False)
        self.recording = dict(active=False)
        self.pulses = 0
        for target, name, value in (
                (servo, 'AXES', axes), (servo, 'last_commands', {}),
                (servo, 'move', lambda value, pin=5: time.sleep(.002)),
                (rooms, 'FOLDER', self.folder), (rooms, 'state', dict(rooms.state)),
                (look, 'SETTLE', .01), (look, 'recognise', None), (look, 'features', None),
                (look.extras, 'mode', 'normal'), (motors, 'last_drive', 0.0),
                (motors, 'drive_commands', lambda *a: a), (motors, 'run_pulse', self.run_pulse),
                (guard, 'tracking', lambda: self.floor), (guard, 'echo', None), (guard, 'measured', None)):
            self.enterContext(patch.object(target, name, value))
        self.done = threading.Event()
        worker = threading.Thread(target=self.measure)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.done.set)
        self.app = Flask(__name__)
        self.app.logger.setLevel(logging.CRITICAL+1)
        motors.register(self.app)
        look.register(self.app, self.camera, self.recording)
        rooms.register(self.app, self.camera, self.recording)

    def direction(self, axis):
        return self.heading+(2500-servo.last_commands.get(axis, 1500))/2000*180-90

    def photo(self):
        self.shot += 1
        return view(self.wall, self.direction('pan'), self.shot)

    def measure(self):
        while not self.done.wait(.003):
            guard.note(300 if self.direction('radar') % 360 < 180 else 150)

    def run_pulse(self, commands, duration, token, watch):
        reason = watch.ready()
        if not reason:
            self.pulses += 1
            self.heading += self.step
        return reason

    def post(self, path='/rooms', **body):
        with self.app.test_client() as client:
            return client.post(path, json=body)

    def get(self, path='/rooms'):
        with self.app.test_client() as client:
            return client.get(path).json

    def wait(self, path='/rooms'):
        end = time.monotonic()+40
        while self.get(path)['running'] and time.monotonic() < end:
            time.sleep(.03)
        time.sleep(.05)
        self.assertFalse(motors.LOCK.locked())
        self.assertEqual(motors.busy, '')
        result = self.get(path)
        self.assertFalse(result['running'])
        return result

    def capture(self, name):
        response = self.post(op='capture', name=name)
        self.assertEqual(response.status_code, 200, response.json)
        return self.wait()

    def test_capture_and_recognise(self):
        result = self.capture('  Schlaf  zimmer ')
        self.assertEqual((result['error'], result['done']), ('', '„Schlaf zimmer“ gespeichert.'))
        # The weak turning pulses were noticed and continued until the car had turned round.
        self.assertGreaterEqual(self.heading, 172)
        points = {p['angle']: p['cm'] for p in result['rooms'][0]['points']}
        self.assertGreaterEqual(len(points), 15)
        for angle, cm in points.items():
            if min(abs(angle-edge) for edge in (0, 180, 360)) > 8:
                self.assertEqual(cm, 300 if angle < 180 else 150, angle)
        self.assertEqual(servo.last_commands['pan'], 1500)

        def seen(seed, heading):
            self.wall, self.heading = panorama(seed), heading
            return rooms.recognise([rooms.features(self.photo()) for servo.last_commands['pan'] in (2500, 1500, 500)])
        self.assertEqual(seen(1, 77), dict(name='Schlaf zimmer', sure=True))
        self.assertEqual(seen(2, 77), dict(name='', sure=False))
        self.capture('Küche')
        self.assertEqual(seen(2, 10), dict(name='Küche', sure=True))
        self.assertEqual(seen(1, 200), dict(name='Schlaf zimmer', sure=True))
        self.assertEqual(seen(3, 200), dict(name='', sure=False))
        # No pictures on the disk, and only for the service itself.
        self.assertEqual({p.suffix for p in self.folder.iterdir()}, {'.npz'})

    def test_capturing_again_keeps_the_newest(self):
        def fake(capture):
            return [(np.zeros((60, 2), np.float32), np.zeros((60, 32), np.uint8))]*3, [dict(angle=0, cm=1)]
        with patch.object(rooms.Capture, 'run', fake):
            for name in ('Bad', 'BAD', 'bad', 'Bad'):
                result = self.capture(name)
            self.assertEqual([(r['name'], r['captures']) for r in result['rooms']], [('Bad', 3)])
            for i in range(rooms.MAX_ROOMS-1):
                self.capture(f'Raum {i}')
            self.assertEqual(self.post(op='capture', name='Zu viel').status_code, 409)
            self.capture('Bad')
        room = self.get()['rooms'][0]['id']
        for bad in ('../../etc', None, 'ABCDEF123456', ''):
            self.assertEqual(self.post(op='delete', id=bad).status_code, 400)
        left = self.post(op='delete', id=room).json['rooms']
        self.assertEqual(len(left), rooms.MAX_ROOMS-1)
        self.assertNotIn(room, [r['id'] for r in left])

    def test_damaged_file_is_skipped(self):
        self.folder.mkdir()
        (self.folder/'0123456789ab.npz').write_bytes(b'kaputt')
        with patch('builtins.print'):
            self.assertEqual(self.get()['rooms'], [])
            self.assertIsNone(rooms.recognise([]))

    def test_no_floor_while_turning(self):
        self.floor = [1, 1, 1]
        result = self.capture('Treppe')
        self.assertIn('Kein Boden', result['error'])
        self.assertEqual((result['rooms'], self.pulses), ([], 0))

    def test_too_dark(self):
        self.wall = np.full((480, 3600), 20, np.uint8)
        self.assertIn('mehr Licht', self.capture('Keller')['error'])
        self.assertEqual(self.pulses, 13)  # Guessed: 13 times 14 degrees.
        self.assertEqual(self.get()['rooms'], [])

    def test_stop_and_locks(self):
        self.post(op='capture', name='Flur')
        self.assertIn('erfasst', self.post('/drive', direction='vor', speed=20).json['error'])
        self.assertEqual(self.post('/look-around', op='start').status_code, 409)
        self.post(op='stop')
        self.assertIn('abgebrochen', self.wait()['error'])
        for name in ('', '   ', 'x'*31, None, 5, 'a\x00b'):
            self.assertEqual(self.post(op='capture', name=name).status_code, 400, name)
        self.recording['active'] = True
        self.assertEqual(self.post(op='capture', name='Flur').status_code, 409)
        self.recording['active'] = False
        self.camera.settings.get.return_value = dict(paused=True)
        self.assertEqual(self.post(op='capture', name='Flur').status_code, 409)

    def test_look_around_names_the_room(self):
        viewer = Mock(latest=lambda: None)
        with patch.object(look, 'WATCH', .01), patch.object(look, 'MODEL_WAIT', .01), \
                patch.object(look.wave_gesture, 'viewer', viewer):
            self.post('/look-around', op='start')
            self.assertIsNone(self.wait('/look-around')['room'])
            self.capture('Büro')
            self.heading += 100
            self.post('/look-around', op='start')
            self.assertEqual(self.wait('/look-around')['room'], dict(name='Büro', sure=True))


if __name__ == '__main__':
    unittest.main()
