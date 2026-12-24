from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch, call
from flask import Flask
import radar_servo as servo


class CameraPanRouteTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        axes = {axis: (pin, root / profile.name, names)
                for axis, (pin, profile, names) in servo.AXES.items()}
        axes['pan'][1].write_text('{"Rechts":1550,"Mitte":2550,"Links":2900}')
        axes['pan'][1].with_name('.smartcar-camera-pan-limits.json').write_text('{"min":200,"max":3000}')
        self.enterContext(patch.object(servo, 'AXES', axes))
        self.enterContext(patch.object(servo, 'last_commands', {}))
        self.move = self.enterContext(patch.object(servo, 'move'))
        app = Flask(__name__)
        servo.register(app)
        self.client = app.test_client()

    def post(self, **body):
        response = self.client.post('/camera-servo/pan', json=body)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def test_unknown_position_and_side_changes_use_center(self):
        self.post(op='recall', name='Rechts')
        self.post(op='move', value=1700)
        self.post(op='recall', name='Links')
        self.post(op='recall', name='Rechts')
        self.assertEqual(self.move.call_args_list, [
            call(2550, 7), call(1550, 7), call(1700, 7),
            call(2550, 7), call(2900, 7), call(2550, 7), call(1550, 7),
        ])

    def test_rejected_targets_and_settings_never_move(self):
        response = self.client.post('/camera-servo/pan', json=dict(op='move',value=4000))
        self.assertEqual(response.status_code, 400)
        self.post(op='limits', min=200, max=3000)
        self.move.assert_not_called()

    def test_every_angle_crosses_the_center_when_changing_sides(self):
        self.post(op='recall', name='Mitte')
        self.move.reset_mock()
        for value in (1561, 2888, 2561, 2539, 1550):
            self.post(op='move', value=value)
        self.assertEqual([c.args[0] for c in self.move.call_args_list],
                         [1561, 2550, 2888, 2561, 2550, 2539, 1550])

    def test_reading_waits_for_a_movement_and_moving_does_not(self):
        servo.LOCK.acquire()
        timer = threading.Timer(.2, servo.LOCK.release)
        self.addCleanup(timer.join)
        response = self.client.post('/camera-servo/pan', json=dict(op='move', value=2550))
        self.assertEqual(response.status_code, 409)
        timer.start()
        self.assertEqual(self.client.get('/camera-servo/pan').status_code, 200)
