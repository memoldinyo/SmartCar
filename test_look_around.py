"""Look-around with simulated servos, distances and pose results."""
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask
import drive_guard as guard
import look_around as look
import motor_bench as motors
import radar_servo as servo
from wave_gesture import Pose

NAMES = servo.NAMES


def pose(x):
    return Pose(x, .4, .2, (None, None), (x-.1, .1, x+.1, .9))


class MathTest(unittest.TestCase):
    def test_pulses(self):
        pan = dict(Links=2525, Mitte=1500, Rechts=550)
        self.assertEqual([look.pulse_at(pan, NAMES, a) for a in (0, 45, 90, 135, 180)],
                         [2525, 2012, 1500, 1025, 550])

    def test_picture_angle(self):
        self.assertEqual(look.picture_angle(90, .5), 90)
        self.assertAlmostEqual(look.picture_angle(90, 1), 120.2, places=1)
        self.assertAlmostEqual(look.picture_angle(0, 0), -30.2, places=1)

    def test_people_need_half_of_the_frames(self):
        both = [(None, (pose(.2), pose(.8)))]*3 + [(None, (pose(.2),))]*4
        self.assertEqual(look.find_people(both, 90), [dict(angle=71, waving=False)])
        self.assertEqual(look.find_people([(None, (pose(.5),))]*2, 90), [])
        waving = [(None, (pose(.5),))]*4 + [(('mittig', (.4, .1, .6, .9)), (pose(.5),))]
        self.assertEqual(look.find_people(waving, 45), [dict(angle=45, waving=True)])

    def test_same_person_in_two_pictures(self):
        people = []
        look.add_person(people, 65, False)
        look.add_person(people, 70, True)
        look.add_person(people, 100, False)
        self.assertEqual(people, [dict(angle=65, waving=True), dict(angle=100, waving=False)])

    def test_widest_counts_neighbours(self):
        def points(*values):
            return [dict(angle=a, cm=v, state='ok' if v else 'kein echo') for a, v in zip(look.ANGLES, values)]
        # 400 cm next to 30 cm is only a gap.
        self.assertEqual(look.widest(points(30, 400, 30, 200, 210, 220, 90, 80, 70)), dict(angle=90, cm=200))
        self.assertEqual(look.widest(points(*[None]*9)), dict(angle=90, cm=400))
        broken = points(*[100]*9)
        for point in broken:
            point['state'] = 'fehler'
        self.assertIsNone(look.widest(broken))


class ScanTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        axes = {axis: (pin, Path(folder.name)/path.name, names) for axis, (pin, path, names) in servo.AXES.items()}
        axes['radar'][1].write_text('{"Links":2500,"Mitte":1500,"Rechts":500}')
        axes['pan'][1].write_text('{"Links":2525,"Mitte":1500,"Rechts":550}')
        axes['tilt'][1].write_text('{"Hoch":600,"Mitte":1600,"Runter":2200}')
        self.axes, self.paused = axes, False
        camera = Mock()
        camera.settings.get.side_effect = lambda: dict(paused=self.paused)
        self.camera, self.recording = camera, dict(active=False)
        self.moves, self.on_move = [], lambda pin, value: None
        self.cm = lambda angle: 200
        self.poses = lambda angle: ()
        for target, name, value in (
                (servo, 'AXES', axes), (servo, 'last_commands', {}), (servo, 'move', self.move),
                (look, 'SETTLE', .02), (look, 'WATCH', .12), (look, 'MODEL_WAIT', .5),
                (look, 'features', None), (look, 'recognise', None),
                (look.extras, 'mode', 'normal'), (motors, 'last_drive', 0.0),
                (guard, 'echo', None), (guard, 'measured', None),
                (look.wave_gesture, 'viewer', Mock(latest=self.latest))):
            self.enterContext(patch.object(target, name, value))
        self.done = threading.Event()
        worker = threading.Thread(target=self.measure)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.done.set)
        app = Flask(__name__)
        motors.register(app)
        look.register(app, camera, self.recording)
        self.app = app

    def move(self, value, pin=5):
        self.moves.append((pin, value))
        self.on_move(pin, value)
        time.sleep(.005)

    def facing(self, axis):
        value = servo.last_commands.get(axis, 1500)
        return round((2500-value)/2000*180) if axis == 'radar' else round((2525-value)/1975*180)

    def measure(self):
        while not self.done.wait(.01):
            cm = self.cm(self.facing('radar'))
            if cm != 'defekt':
                guard.note(cm, '' if cm else 'Echo länger als 30 ms')

    def latest(self):
        if look.extras.mode != 'wave':
            return None
        found = self.poses(self.facing('pan'))
        waving = [p for p in found if p.hands[0] is not None]
        target = ('mittig', waving[0].box) if len(waving) == 1 else None
        info = 'Mehrere winken · keine Auswahl' if len(waving) > 1 else ''
        return time.monotonic(), info, target, found

    def post(self, path='/look-around', **body):
        with self.app.test_client() as client:
            return client.post(path, json=body)

    def get(self):
        with self.app.test_client() as client:
            return client.get('/look-around').json

    def finish(self):
        end = time.monotonic()+20
        while self.get()['running'] and time.monotonic() < end:
            time.sleep(.02)
        result = self.get()
        self.assertFalse(result['running'])
        time.sleep(.05)
        self.assertFalse(motors.LOCK.locked())
        self.assertEqual(motors.busy, '')
        self.assertFalse(guard.moving.is_set())
        return result

    def scan(self):
        response = self.post(op='start')
        self.assertEqual(response.status_code, 200, response.json)
        return self.finish()

    def test_complete_scan(self):
        self.cm = lambda angle: 60 if angle < 60 else 350
        def poses(angle):
            person = pose(.5)
            person.hands = (.5, None)
            return (person,) if 125 < angle < 145 else ()
        self.poses = poses
        result = self.scan()
        self.assertEqual(result['error'], '')
        self.assertEqual([p['angle'] for p in result['points']], look.ANGLES)
        self.assertEqual([p['cm'] for p in result['points']], [60]*3+[350]*6)
        self.assertEqual(result['best'], dict(angle=90, cm=350))
        self.assertEqual(result['people'], [dict(angle=135, waving=True)])
        self.assertFalse(result['several'])
        # Everything looks ahead again and the camera is given back.
        self.assertEqual(servo.last_commands, dict(radar=1500, pan=1500, tilt=1600))
        self.assertEqual(look.extras.mode, 'normal')
        self.camera.acquire.assert_called_once_with()
        self.camera.release.assert_called_once_with()

    def test_shorter_look_while_exploring(self):
        self.poses = lambda angle: (pose(.5),) if angle < 10 else ()
        with patch.object(look, 'GLANCE', .1):
            points = look.Scan(self.camera).run(exploring=True)
            self.assertEqual([p['angle'] for p in points], look.ANGLES)
            self.assertEqual(self.get()['people'], [dict(angle=0, waving=False)])
            # Without distances there is no driving: do not look any further.
            self.cm = lambda angle: 'defekt'
            with self.assertRaisesRegex(look.Cancelled, 'Ultraschall'):
                look.Scan(self.camera).run(exploring=True)
        self.assertEqual(servo.last_commands, dict(radar=1500, pan=1500, tilt=1600))
        self.assertEqual(look.extras.mode, 'normal')
        self.assertEqual(self.camera.acquire.call_count, self.camera.release.call_count)

    def test_search_ends_with_the_first_person(self):
        shown = []
        finder = Mock(look=lambda camera: [(.5, 'Gesicht', 150)] if 40 < self.facing('pan') < 50 else [])
        with patch.object(look, 'GLANCE', .1):
            points = look.Scan(self.camera).run(exploring=True, finder=finder)
            self.assertEqual(self.get()['people'], [dict(angle=45, waving=False, by=['Gesicht'])])
            self.assertEqual(len(points), 4)
            self.poses = lambda angle: (pose(.5),)
            scan = look.Scan(self.camera)
            people, hits, frames = scan.glance(45, look.TILT, finder)
            self.assertEqual(people, [dict(angle=45, waving=False, by=['Körper', 'Gesicht'])])
            self.assertTrue(hits and frames)
            moves = len(self.moves)
            scan.glance(45, look.TILT, finder)
            self.assertEqual(len(self.moves), moves)  # Already looking there.
        self.assertEqual(look.extras.mode, 'normal')
        with patch.object(look, 'on_search', shown.append):
            self.scan()
        self.assertEqual(shown, [True, False])

    def test_camera_cable_never_wraps(self):
        self.scan()
        pan = [value for pin, value in self.moves if pin == 7]
        self.assertEqual(pan, [1500, 2525, 2012, 1500, 1025, 550, 1500])

    def test_no_echo_and_silent_sensor_differ(self):
        self.cm = lambda angle: None if angle < 100 else 'defekt'
        result = self.scan()
        states = [p['state'] for p in result['points']]
        self.assertEqual(states, ['kein echo']*5+['fehler']*4)
        self.assertEqual(result['best'], dict(angle=67.5, cm=400))

    def test_several_people_waving(self):
        def poses(angle):
            people = (pose(.2), pose(.8))
            for person in people:
                person.hands = (.5, None)
            return people if 80 < angle < 100 else ()
        self.poses = poses
        result = self.scan()
        self.assertTrue(result['several'])
        self.assertEqual(len(result['people']), 2)

    def test_paused_camera_stays_untouched(self):
        self.paused = True
        result = self.scan()
        self.assertEqual({pin for pin, _ in self.moves}, {5})
        self.assertIn('pausiert', result['camera'])
        self.assertEqual(len(result['points']), 9)
        self.camera.acquire.assert_not_called()

    def test_driving_waits_and_stop_cancels(self):
        self.post(op='start')
        response = self.post('/drive', direction='vor', speed=20)
        self.assertEqual(response.status_code, 409)
        self.assertIn('Rundumblick läuft', response.json['error'])
        self.assertEqual(self.post(op='start').status_code, 409)
        self.assertEqual(self.post('/drive', direction='stopp').status_code, 200)
        result = self.finish()
        self.assertIn('abgebrochen', result['error'])
        self.assertIsNone(result['best'])
        self.assertEqual(servo.last_commands.get('radar', 1500), 1500)

    def test_cancel_button(self):
        self.post(op='start')
        self.post(op='stop')
        self.assertIn('abgebrochen', self.finish()['error'])

    def test_someone_else_moves_a_servo(self):
        def other(pin, value):
            if (pin, value) == (5, 2250):
                threading.Timer(.02, lambda: servo.last_commands.update(pan=1111)).start()
        self.on_move = other
        result = self.scan()
        self.assertIn('verstellt', result['error'])
        self.assertEqual(servo.last_commands['pan'], 1111)
        self.assertEqual(servo.last_commands['radar'], 1500)

    def test_refused_while_driving_or_recording(self):
        self.recording['active'] = True
        self.assertEqual(self.post(op='start').status_code, 409)
        self.recording['active'] = False
        with motors.LOCK:
            self.assertEqual(self.post(op='start').status_code, 409)
        self.assertEqual(self.post(op='tanzen').status_code, 400)
        self.axes['pan'][1].write_text('{"Mitte":1500}')
        self.assertEqual(self.post(op='start').status_code, 400)
        self.assertFalse(motors.LOCK.locked())
        self.assertEqual(self.moves, [])

    def test_servo_failure_is_reported_and_releases_everything(self):
        def fail(pin, value):
            if (pin, value) == (5, 1000):
                raise RuntimeError('Servo pulse timing')
        self.on_move = fail
        self.app.logger.setLevel(logging.CRITICAL+1)
        self.assertIn('fehlgeschlagen', self.scan()['error'])
        self.assertEqual(look.extras.mode, 'normal')

    def test_outdated_after_driving(self):
        self.assertFalse(self.scan()['outdated'])
        motors.last_drive = time.monotonic()
        self.assertTrue(self.get()['outdated'])


if __name__ == '__main__':
    unittest.main()
