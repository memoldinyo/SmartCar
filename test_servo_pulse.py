"""Servo pulses on a simulated clock."""
import unittest
from unittest.mock import patch

import servo_pulse as servo


class FakeServo:
    """Clock and pin in one: records the real length of every pulse."""
    def __init__(self, late=(), call=0):
        self.call = call
        self.now, self.late, self.pulses, self.level, self.closed = 0, late, [], 0, False

    def perf_counter_ns(self):
        self.now += 500
        return self.now

    def sleep(self, seconds):
        self.now += int(seconds*1e9)

    def gpiochip_open(self, chip):
        return 1

    def gpiochip_close(self, h):
        self.closed = True

    def gpio_claim_output(self, h, pin, level):
        self.level = level

    def gpio_write(self, h, pin, level):
        self.now += self.call//2
        if level and not self.level:
            self.rise = self.now
        elif self.level and not level:
            if len(self.pulses)+1 in self.late:
                self.now += 200_000
            self.pulses.append((self.now-self.rise)/1000)
        self.level = level
        self.now += self.call//2


class PulseTest(unittest.TestCase):
    def send(self, fake, value=1400):
        with patch.object(servo, 'time', fake):
            return servo.send(fake, 6, value)

    def test_last_pulse_always_fits(self):
        for late in ((), (3,), (40,), (40, 41, 42)):
            with self.subTest(late=late):
                fake = FakeServo(late)
                self.send(fake)
                self.assertGreaterEqual(len(fake.pulses), servo.PULSES)
                self.assertAlmostEqual(fake.pulses[-1], 1400, delta=servo.TOLERANCE)
                self.assertEqual((fake.level, fake.closed), (0, True))

    def test_slow_pin_calls_are_not_a_long_pulse(self):
        # Measured on the Pi clocked down to 700 MHz: 12 µs per call.
        fake = FakeServo(call=12_000)
        self.assertEqual(self.send(fake), servo.PULSES)
        self.assertAlmostEqual(fake.pulses[-1], 1400, delta=servo.TOLERANCE)

    def test_gives_up_with_the_pin_low(self):
        fake = FakeServo(range(200))
        with self.assertRaises(RuntimeError):
            self.send(fake)
        self.assertEqual((len(fake.pulses), fake.level, fake.closed), (servo.MAX_PULSES, 0, True))


if __name__ == '__main__':
    unittest.main()
