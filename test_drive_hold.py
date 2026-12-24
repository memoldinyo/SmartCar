"""Drive API checks with GPIO calls recorded in memory."""
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from flask import Flask
import motor_bench as motors


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        motors.register(self.app)
        self.gpio = Mock()
        self.started = threading.Event()
        self.gpio.tx_pulse.side_effect = lambda *a: self.started.set() if a[2] else None
        self.enterContext(patch.dict(sys.modules, lgpio=self.gpio))
        profile = {m: dict(position=p, invert=False, pwm=25)
                   for m, p in zip(motors.PINS, motors.POSITIONS[1:])}
        self.enterContext(patch.object(motors, 'profiles', return_value=profile))
        self.enterContext(patch.object(motors.drive_guard, 'enabled', False))
        self.post('/drive', direction='stopp')

    def post(self, path, **body):
        with self.app.test_client() as client:
            return client.post(path, json=body)

    def prepare(self):
        return self.post('/drive/hold', op='prepare').json['token']

    def test_release_before_start(self):
        token = self.prepare()
        self.post('/drive/hold', op='release', token=token)
        self.assertEqual(self.post('/drive', direction='vor', speed=50, token=token).status_code, 400)
        self.gpio.gpiochip_open.assert_not_called()

    def test_hold_and_expiry(self):
        token = self.prepare()
        thread = threading.Thread(target=self.post, args=('/drive',),
                                  kwargs=dict(direction='vor', speed=50, token=token))
        thread.start()
        self.assertTrue(self.started.wait(1))
        time.sleep(.35)
        self.assertTrue(self.post('/drive/hold', op='refresh', token=token).json['ok'])
        time.sleep(.35)
        self.assertTrue(thread.is_alive())
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.gpio.gpiochip_close.assert_called_once()
        for a, b, enable in motors.PINS.values():
            for pin in (a, b, enable):
                self.gpio.gpio_write.assert_any_call(self.gpio.gpiochip_open.return_value, pin, 0)
        self.assertEqual(self.post('/drive/hold', op='refresh', token=token).status_code, 409)

    def test_duration(self):
        self.assertEqual(motors.duration_ms({}), 250)
        with patch.object(motors, 'run_pulse', return_value=None) as pulse:
            self.assertEqual(self.post('/drive', direction='vor', speed=20, duration=870).status_code, 200)
            self.assertEqual(pulse.call_args.args[1], 870)
            self.assertEqual(self.post('/drive', direction='vor', speed=20, duration=-10).status_code, 400)
            pulse.assert_called_once()


class FakeGPIO:
    """Pin levels plus lgpio's error for stopping a pulse that already ended."""
    class error(Exception):
        pass

    def __init__(self, expired=(), broken=()):
        self.expired, self.broken = expired, broken
        self.level, self.active, self.closed = {}, set(), False

    def gpiochip_open(self, chip):
        return 1

    def gpiochip_close(self, h):
        self.closed = True

    def gpio_claim_output(self, h, pin, level):
        self.level[pin] = level

    def gpio_write(self, h, pin, level):
        if pin in self.broken and not level:
            raise self.error('write failed')
        self.level[pin] = level

    def tx_pulse(self, h, pin, on, off, offset=0, cycles=0):
        if on or off:
            self.active.add(pin)
        elif pin in self.expired:
            self.active.discard(pin)
            raise self.error('bad PWM micros')
        else:
            self.active.discard(pin)


class ShutdownTest(unittest.TestCase):
    COMMANDS = [(motor, False, False, 25) for motor in motors.PINS]

    def run_pulse(self, gpio):
        motors.STOP.clear()
        with patch.dict(sys.modules, lgpio=gpio):
            motors.run_pulse(self.COMMANDS, 10)

    def test_already_finished_pulses_are_not_an_error(self):
        enables = [pins[2] for pins in motors.PINS.values()]
        for expired in ([enables[0]], [enables[2]], enables):
            with self.subTest(expired=expired):
                gpio = FakeGPIO(expired=expired)
                self.run_pulse(gpio)
                self.assertEqual(set(gpio.level.values()), {0})
                self.assertFalse(gpio.active)
                self.assertTrue(gpio.closed)

    def test_one_failing_pin_does_not_keep_other_motors_on(self):
        stuck = motors.PINS['M1'][0]
        gpio = FakeGPIO(broken=[stuck])
        with self.assertRaisesRegex(gpio.error, 'write failed'):
            self.run_pulse(gpio)
        self.assertEqual([pin for pin, level in gpio.level.items() if level], [stuck])
        self.assertFalse(gpio.active)
        self.assertTrue(gpio.closed)
