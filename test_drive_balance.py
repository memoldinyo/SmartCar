"""Left/right balance for straight driving."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
import motor_bench as motors

PROFILE = {m: dict(position=p, invert=False, pwm=30)
           for m, p in zip(motors.PINS, motors.POSITIONS[1:])}


def duties(direction, speed, trim=0):
    return {PROFILE[m]['position']: duty
            for m, _, _, duty in motors.wheel_commands(PROFILE, direction, speed, trim)}


class BalanceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'balance.json'
        self.enterContext(patch.object(motors, 'BALANCE', self.path))
        self.enterContext(patch.object(motors, 'profiles', return_value=PROFILE))
        self.run_pulse = self.enterContext(patch.object(motors, 'run_pulse', return_value=None))
        self.enterContext(patch.object(motors.drive_guard, 'enabled', False))
        app = Flask(__name__)
        motors.register(app)
        self.client = app.test_client()

    def save(self, direction, speed, value):
        return self.client.post('/drive/balance', json=dict(direction=direction, speed=speed, value=value))

    def driven(self, **body):
        self.run_pulse.reset_mock()
        self.assertEqual(self.client.post('/drive', json=body).status_code, 200)
        return {round(c[3], 2) for c in self.run_pulse.call_args.args[0]}

    def test_only_the_faster_side_slows_down(self):
        self.assertEqual(set(duties('vor', 28).values()), {28})
        for trim, slow in ((20, 'rechts'), (-20, 'links')):
            for wheel, duty in duties('vor', 28, trim).items():
                self.assertAlmostEqual(duty, 22.4 if wheel.endswith(slow) else 28)

    def test_between_and_outside_the_saved_speeds(self):
        points = {30: 20, 50: 10}
        for speed, value in ((10, 20), (30, 20), (40, 15), (50, 10), (100, 10)):
            self.assertAlmostEqual(motors.balance_for(points, speed), value)
        self.assertEqual(motors.balance_for({}, 40), 0)

    def test_saved_points_reach_straight_drives_only(self):
        self.save('vor', 50, 10)
        self.assertEqual(self.save('vor', 28, 20).json['points'], {'vor': {'28': 20, '50': 10}, 'zurück': {}})
        self.assertEqual(self.driven(direction='vor', speed=28), {22.4, 28})
        for direction in motors.DIRECTIONS:
            if direction != 'vor':
                self.assertEqual(self.driven(direction=direction, speed=28), {28})
        self.assertEqual(self.save('vor', 28, None).json['points']['vor'], {'50': 10})

    def test_trial_value_is_not_saved(self):
        self.save('vor', 28, 20)
        self.assertEqual(self.driven(direction='vor', speed=28, balance=0), {28})
        self.assertEqual(self.client.get('/drive/balance').json['points']['vor'], {'28': 20})

    def test_bad_values_are_refused(self):
        for bad in (('hoch', 28, 5), ('vor', 0, 5), ('vor', 28.5, 5), ('vor', 28, 31), ('vor', 28, True),
                    ('vor', 28, '5'), ('vor', 28, float('nan')), ('links', 28, 5)):
            self.assertEqual(self.save(*bad).status_code, 400, bad)
        self.assertEqual(self.client.post('/drive', json=dict(direction='vor', speed=28, balance=99)).status_code, 400)
        self.assertFalse(self.path.exists())
        self.run_pulse.assert_not_called()


if __name__ == '__main__':
    unittest.main()
