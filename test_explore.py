"""Exploring a simulated room. Time runs twenty times faster than in reality."""
import math
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask
import drive_guard as guard
import explore
import look_around as look
import motor_bench as motors
import radar_servo as servo

FASTER = 20


class Room:
    """Car as a point with a heading (0 = up, clockwise) in a room with round obstacles."""

    def __init__(self, width=400, depth=350, posts=(), x=200, y=100, heading=0):
        self.width, self.depth, self.posts = width, depth, list(posts)
        self.x, self.y, self.heading = x, y, heading
        self.held = False
        self.turning = 133  # Degrees per second
        self.hole = lambda x, y: False
        self.closest = 999
        self.track = []

    def distance(self, sensor):
        a = math.radians(self.heading+sensor-90)
        dx, dy = math.sin(a), math.cos(a)
        found = []
        for position, step, size in ((self.x, dx, self.width), (self.y, dy, self.depth)):
            if abs(step) > 1e-9:
                found.append(((size if step > 0 else 0)-position)/step)
        for px, py, radius in self.posts:
            along = (px-self.x)*dx+(py-self.y)*dy
            beside = abs((px-self.x)*dy-(py-self.y)*dx)
            if along > 0 and beside < radius+along*.2:  # Wide ultrasonic cone.
                found.append(along-radius)
        return max(2, min(found))

    def drive(self, direction, seconds):
        if self.held:
            return
        way = {'vor': 20, 'zurück': -20}.get(direction, 0)*seconds
        self.heading += {'rechts': self.turning, 'links': -self.turning}.get(direction, 0)*seconds
        self.x += way*math.sin(math.radians(self.heading))
        self.y += way*math.cos(math.radians(self.heading))
        gaps = [self.x, self.y, self.width-self.x, self.depth-self.y]
        gaps += [math.hypot(self.x-px, self.y-py)-r for px, py, r in self.posts]
        self.closest = min(self.closest, *gaps)


class ExploreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        axes = {axis: (pin, Path(folder.name)/path.name, names) for axis, (pin, path, names) in servo.AXES.items()}
        for path in (axes['radar'][1], axes['pan'][1]):
            path.write_text('{"Links":2500,"Mitte":1500,"Rechts":500}')
        self.room, self.silent, self.voltage = Room(), False, 7.8
        self.drives = []
        for target, name, value in (
                (servo, 'AXES', axes), (servo, 'last_commands', {}),
                (servo, 'move', lambda value, pin=5: time.sleep(.004)),
                (guard, 'tracking', lambda: [int(self.room.hole(self.room.x, self.room.y))]*3),
                (guard, 'enabled', True), (guard, 'echo', None), (guard, 'measured', None),
                (look, 'SETTLE', .012), (motors, 'last_drive', 0.0), (motors, 'last_run', 0.0),
                (motors, 'BALANCE', Path(folder.name)/'balance.json'),
                (motors, 'drive_commands', lambda direction, speed: direction),
                (motors, 'run_pulse', self.run_pulse),
                (explore, 'PROGRESS_AFTER', explore.PROGRESS_AFTER/FASTER),
                (explore, 'pause', lambda seconds: (time.sleep(.006), explore.alive())),
                (explore.battery_monitor, 'snapshot', lambda: dict(online=self.voltage is not None, voltage=self.voltage))):
            self.enterContext(patch.object(target, name, value))
        self.done = threading.Event()
        worker = threading.Thread(target=self.measure)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.done.set)
        self.app = Flask(__name__)
        motors.register(self.app)
        explore.register(self.app)

    def measure(self):
        while not self.done.wait(.003):
            if not self.silent:
                pulse = servo.last_commands.get('radar', 1500)
                guard.note(self.room.distance((2500-pulse)/2000*180))

    def run_pulse(self, direction, duration, token, watch):
        motors.last_run = 0.0
        self.drives.append(direction)
        reason = watch.ready()
        if reason:
            return reason
        begin = last = time.monotonic()
        while (last-begin)*FASTER < duration/1000 and not motors.STOP.is_set():
            time.sleep(.003)
            now = time.monotonic()
            self.room.drive(direction, (now-last)*FASTER)
            last = now
            reason = watch.check()
            if reason:
                break
        motors.last_run = (last-begin)*FASTER
        return reason

    def post(self, path='/explore', **body):
        with self.app.test_client() as client:
            return client.post(path, json=body)

    def get(self):
        with self.app.test_client() as client:
            return client.get('/explore').json

    def explore(self, seconds=6, during=None):
        """Start, keep watching for some real seconds, return the final state."""
        response = self.post(op='start', minutes=1)
        self.assertEqual(response.status_code, 200, response.json)
        explore.ends = time.monotonic()+seconds
        end = time.monotonic()+seconds+6
        while (now := self.get())['running'] and time.monotonic() < end:
            if during:
                during()
            time.sleep(.02)
        self.assertFalse(now['running'])
        time.sleep(.05)
        self.assertFalse(motors.LOCK.locked())
        self.assertEqual((motors.busy, motors.yields), ('', False))
        self.assertFalse(guard.moving.is_set())
        return now

    def test_explores_without_touching_anything(self):
        self.room = Room(posts=[(120, 200, 12), (300, 230, 15)])
        places = set()
        result = self.explore(8, lambda: places.add((self.room.x//60, self.room.y//60)))
        self.assertEqual(result['result'], 'Zeit abgelaufen.')
        self.assertGreaterEqual(result['legs'], 4)
        self.assertGreaterEqual(len(places), 4)
        self.assertGreater(self.room.closest, 12)
        self.assertEqual(servo.last_commands['radar'], 1500)

    def test_looks_for_people_unless_the_camera_is_needed(self):
        looks = []

        def run(scan, exploring, finder):
            looks.append(exploring)
            return scan.distances()
        camera, recording, paused = Mock(), dict(active=False), dict(paused=False)
        camera.settings.get.return_value = paused
        self.app = Flask(__name__)
        explore.register(self.app, camera, recording)
        with patch.object(look.Scan, 'run', run), patch.object(explore.people, 'Finder', Mock()):
            self.assertGreater(self.explore(3)['legs'], 0)
            self.assertTrue(looks and all(looks))
            looks.clear()
            for change, key in ((recording, 'active'), (paused, 'paused')):
                change[key] = True
                self.assertGreater(self.explore(3)['legs'], 0)
                change[key] = False
        self.assertEqual(looks, [])

    def with_person(self, x, y, seconds=8, sees=lambda distance, tilt: True, echo=True):
        """Explore with a standing person whom the simulated camera can see."""
        self.gap, self.search, shown = [], [], []
        if echo:
            self.room.posts.append((x, y, 15))

        def direction():
            dx, dy = x-self.room.x, y-self.room.y
            distance = math.hypot(dx, dy)
            self.gap.append(distance)
            return (math.degrees(math.atan2(dx, dy))-self.room.heading+90+180) % 360-180, distance

        def run(scan, exploring, finder):
            angle, distance = direction()
            self.search.append(finder is not None)
            if finder and -30 < angle < 210 and sees(distance, look.TILT):
                look.update(people=[dict(angle=round(angle), waving=False)])
                return []
            return scan.distances()

        def glance(scan, pan, tilt, finder):
            angle, distance = direction()
            found = abs(angle-pan) < 30 and sees(distance, tilt)
            return ([dict(angle=round(angle), waving=False)] if found else [],
                    [(.5, 'KI', distance)] if found else [], [])
        camera = Mock()
        camera.settings.get.return_value = dict(paused=False)
        self.app = Flask(__name__)
        explore.register(self.app, camera, dict(active=False))
        with patch.object(look.Scan, 'run', run), patch.object(look.Scan, 'glance', glance), \
                patch.object(look, 'on_search', shown.append), patch.object(look, 'on_found', lambda: shown.append('Herz')), \
                patch.object(explore.people, 'Finder', Mock()) as finder:
            result = self.explore(seconds)
            finder.return_value.close.assert_called_once_with()
        self.assertEqual((shown[0], shown[-1]), (True, False))
        self.assertEqual(camera.acquire.call_count, camera.release.call_count)
        self.hearts = 'Herz' in shown
        return result

    def test_drives_to_a_person(self):
        # Turning works better or worse than expected, the person stands beside or behind.
        for turning, x, y in ((133, 200, 320), (70, 340, 240), (160, 60, 200)):
            with self.subTest(turning=turning, x=x):
                self.room = Room(x=200, y=80)
                self.room.turning = turning
                result = self.with_person(x, y, 5)
                self.assertEqual(result['greeted'], 1)
                self.assertTrue(self.hearts)
                self.assertLess(min(self.gap), 135)
                self.assertGreater(self.room.closest, 25)
                self.assertIn(False, self.search[1:]+[False])  # No second greeting at once.

    def test_person_without_echo_is_not_touched(self):
        self.room = Room(x=200, y=60)
        result = self.with_person(200, 300, 5, echo=False)
        self.assertEqual(result['greeted'], 1)
        self.assertGreater(min(self.gap[:12]), 65)

    def test_person_too_close_for_the_camera(self):
        # Standing close, only the steep view shows the face, and in the end nothing.
        self.room = Room(x=200, y=60)
        result = self.with_person(200, 320, 5, sees=lambda distance, tilt: distance > (190 if tilt == look.TILT else 140))
        self.assertEqual(result['greeted'], 1)
        self.assertLess(min(self.gap), 190)

    def test_lost_person_is_no_greeting(self):
        begin = time.monotonic()
        result = self.with_person(200, 320, 4, sees=lambda distance, tilt: time.monotonic() < begin+.05)
        self.assertEqual(result['greeted'], 0)
        self.assertGreater(result['legs'], 0)

    def test_keeps_away_from_slanted_walls(self):
        # Beginning close to a door, and turning less than expected.
        for turning, heading in ((90, 0), (110, 20), (110, -35), (160, 0)):
            with self.subTest(turning=turning, heading=heading):
                self.room = Room(y=310, heading=heading)
                self.room.turning = turning
                result = self.explore(5)
                self.assertGreater(result['legs'], 0)
                self.assertGreater(self.room.closest, 14)

    def test_never_insists_on_a_refused_way(self):
        def points(*values):
            return [dict(angle=a, cm=v, state='ok') for a, v in zip(look.ANGLES, values)]
        # Both once ended with "Kein freier Weg": straight ahead again and again.
        for values in ((125, 174, 299, 172, 326, 309, 28, 27, 238), (220, 36, 37, 247, 185, 181, 295, 254, 176)):
            self.assertNotEqual(explore.choose(points(*values))[0], 90)
        free = points(*[150]*9)
        self.assertEqual(explore.choose(free)[0], 90)
        self.assertGreater(abs(explore.choose(free, refused=True)[0]-90), 23)

    def test_narrow_corner_gives_up(self):
        self.room = Room(70, 70, x=35, y=35)
        result = self.explore()
        self.assertIn('Kein freier Weg', result['result'])
        self.assertEqual(result['legs'], 0)
        self.assertNotIn('vor', self.drives)

    def test_edge_backs_off_and_turns_away(self):
        self.room.hole = lambda x, y: y > 160
        result = self.explore(5)
        i = self.drives.index('zurück')
        self.assertEqual(self.drives[i-1], 'vor')
        self.assertEqual(self.drives[i+1], 'rechts')
        self.assertLess(self.room.y, 175)
        self.assertGreater(result['legs'], 1)

    def test_no_floor_from_the_start(self):
        self.room.hole = lambda x, y: True
        result = self.explore()
        self.assertIn('Kein Boden', result['result'])
        self.assertNotIn('zurück', self.drives)

    def test_held_car_stops(self):
        self.room.held = True
        self.explore(3)
        self.assertEqual(self.drives[self.drives.index('vor')+1], 'zurück')

    def test_silent_sensor(self):
        self.silent = True
        self.assertIn('Ultraschall', self.explore()['result'])
        self.assertEqual(self.drives, [])

    def test_battery(self):
        for voltage, text in ((7.0, 'schwach'), (None, 'nicht gemessen')):
            self.voltage = voltage
            self.assertIn(text, self.explore()['result'])
        self.assertEqual(self.drives, [])

    def test_stop_and_manual_drive_take_over(self):
        for path, body in (('/explore', dict(op='stop')), ('/drive', dict(direction='stopp')),
                           ('/drive', dict(direction='vor', speed=20)), ('/drive/hold', dict(op='prepare'))):
            begin = time.monotonic()

            def interrupt():
                if 'vor' in self.drives:
                    self.post(path, **body)
            self.drives.clear()
            self.assertIn('gestoppt', self.explore(30, interrupt)['result'], path)
            self.assertLess(time.monotonic()-begin, 5)

    def test_stops_without_a_browser(self):
        with patch.object(explore, 'WATCHER', .5):
            self.post(op='start', minutes=1)
            time.sleep(1.5)
            result = explore.snapshot()
        self.assertFalse(result['running'])
        self.assertIn('Verbindung', result['result'])

    def test_refused(self):
        for minutes in (0, 11, 2.5, None, True, '3'):
            self.assertEqual(self.post(op='start', minutes=minutes).status_code, 400, minutes)
        self.assertEqual(self.post(op='los').status_code, 400)
        guard.enabled = False
        self.assertEqual(self.post(op='start', minutes=1).status_code, 409)
        guard.enabled = True
        with motors.LOCK:
            self.assertEqual(self.post(op='start', minutes=1).status_code, 409)
        self.assertFalse(motors.LOCK.locked())


class ProgressTest(unittest.TestCase):
    def test_only_an_unchanged_distance_means_stuck(self):
        def cause(distances):
            clock = [100.0]
            with patch.object(explore.time, 'monotonic', lambda: clock[0]), \
                    patch.object(servo, 'face_front', return_value=1500), \
                    patch.object(servo, 'last_commands', dict(radar=1500)), \
                    patch.object(guard, 'tracking', lambda: [0, 0, 0]), patch.object(explore, 'watched', 101):
                watch = explore.LegWatch('vor', 28)
                for cm in distances:
                    clock[0] += .1
                    guard.note(cm)
                    if watch.check():
                        break
            return watch.cause
        self.assertEqual(cause([150]*20), 'stuck')
        self.assertEqual(cause([150-2*i for i in range(40)]), '')
        # Measured while approaching a door at an angle.
        self.assertEqual(cause([97, 94, 91, 123, 121, 120, 118, 116, 113, 110, 108, 107, 105, 103, 101, 99, 97]), '')
        self.assertEqual(cause([60, 40, 28]), 'obstacle')


if __name__ == '__main__':
    unittest.main()
