"""The greeting on a simulated display."""
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

# The running service holds the pins of the LED matrix.
sys.modules['RPi'] = sys.modules['RPi.GPIO'] = Mock()
import greeting
import upgrade
import wave_gesture


class GreetingTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.leds = [], []
        for target, name, value in (
                (upgrade, 'send_oled', lambda image: self.sent.append(image.tobytes())),
                (greeting.matrix, 'send', lambda value: self.leds.append(tuple(value))),
                (greeting.matrix, 'current', (0,)*16), (greeting.matrix, 'overlay', False),
                (upgrade, 'oled_image', None), (upgrade, 'oled_overlay', False),
                (greeting, 'HOLD', .4), (greeting, 'until', 0.0), (greeting, 'searching', False),
                (greeting, 'seen', greeting.deque(maxlen=3))):
            self.enterContext(patch.object(target, name, value))
        self.addCleanup(self.over)
        self.heart, self.glasses = greeting.picture().tobytes(), greeting.glasses().tobytes()

    def over(self):
        greeting.search(False)
        end = time.monotonic()+3
        while greeting.shown and time.monotonic() < end:
            time.sleep(.01)
        time.sleep(.05)
        self.assertEqual(greeting.shown, '')

    def person(self, times=3):
        for _ in range(times):
            greeting.saw(['Person'])
        time.sleep(.15)

    def test_pictures_fit(self):
        picture = np.array(greeting.picture())
        self.assertEqual(picture.shape, (64, 128))
        self.assertFalse(picture[:, 56:60].any())  # Heart and text apart.
        self.assertFalse(picture[:, 127].any())
        self.assertTrue(picture[:, 61:].any())
        self.assertEqual(np.array(greeting.glasses()).shape, (64, 128))

    def test_glasses_while_searching_heart_for_a_person(self):
        upgrade.write_oled('IP 1')
        before = self.sent[-1]
        greeting.search(True)
        time.sleep(.1)
        greeting.search(True)
        self.person()
        self.assertEqual(self.sent, [before, self.glasses, self.heart])
        time.sleep(.45)
        self.assertEqual(self.sent[3:], [self.glasses])
        self.over()
        self.assertEqual(self.sent[4:], [before])

    def test_icons_on_the_matrix(self):
        smile = greeting.matrix.smile
        greeting.matrix.matrix_display(smile)
        greeting.search(True)
        time.sleep(.1)
        self.person()
        heart, glasses = (greeting.columns(greeting.ICONS[name]) for name in ('heart', 'glasses'))
        self.assertEqual(self.leds, [smile, glasses, heart])
        greeting.matrix.matrix_display((1,)*16)  # Running text goes on unseen.
        self.assertEqual(len(self.leds), 3)
        self.over()
        self.assertEqual(self.leds[-1], (1,)*16)
        for icon in greeting.ICONS.values():
            self.assertEqual({len(row) for row in icon}, {16})
            self.assertEqual(len(icon), 8)

    def test_broken_matrix_leaves_the_oled(self):
        with patch.object(greeting.matrix, 'send', Mock(side_effect=OSError)), patch('builtins.print'):
            self.person()
            self.over()
        self.assertEqual(self.sent, [self.heart, bytes(1024)])

    def test_shows_once_and_restores(self):
        upgrade.write_oled('IP 1')
        before = self.sent[-1]
        self.person()
        self.assertEqual(self.sent, [before, self.heart])
        self.person()  # Still there: stays longer without drawing again.
        time.sleep(.15)
        self.assertEqual(len(self.sent), 2)
        self.over()
        self.assertEqual(self.sent, [before, self.heart, before])

    def test_text_written_meanwhile_appears_afterwards(self):
        self.person()
        upgrade.write_oled('Neu')
        self.assertEqual(self.sent, [self.heart])
        self.over()
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn(self.sent[-1], (self.heart, bytes(1024)))

    def test_single_or_rare_results_are_no_person(self):
        self.person(2)
        for _ in range(5):
            greeting.saw([])
        self.assertEqual(self.sent, [])
        greeting.seen.clear()
        now = time.monotonic()
        greeting.seen.extend((now-9, now-5))
        self.person(1)
        self.assertEqual(self.sent, [])

    def test_display_failure_does_not_matter(self):
        with patch.object(upgrade, 'send_oled', Mock(side_effect=OSError)), patch('builtins.print'):
            self.person()
            self.over()
        self.person()
        self.assertEqual(self.sent, [self.heart])

    def test_pose_model_reports_people(self):
        viewer, seen = wave_gesture.WaveViewer(), threading.Event()
        model = Mock(detect=lambda rgb, rect: [])
        with patch.object(wave_gesture, 'PoseModel', lambda: model), \
                patch.object(wave_gesture, 'on_poses', lambda poses: seen.set()):
            viewer.process(np.zeros((48, 64, 3), np.uint8))
            self.assertTrue(seen.wait(3))


if __name__ == '__main__':
    unittest.main()
