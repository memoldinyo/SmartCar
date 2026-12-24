"""Faces and the object model with simulated results."""
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

import look_around
import people

PICTURE = cv2.imencode('.jpg', np.full((480, 640, 3), 90, np.uint8))[1].tobytes()


class PeopleTest(unittest.TestCase):
    def finder(self, faces=(), objects=()):
        """Each call of a detector takes the next result."""
        with patch.object(people.threading, 'Thread', Mock()):
            finder = people.Finder()
        finder.ready, finder.channel = True, Mock()
        faces, objects = iter(faces), iter(objects)
        self.enterContext(patch.object(people.extras, 'cascade', Mock(detectMultiScale=lambda *a, **k: next(faces, ()))))
        self.enterContext(patch.object(people.upgrade, 'infer', lambda *a: (next(objects, []), '')))
        self.addCleanup(finder.close)
        return finder

    def test_face_needs_two_pictures_at_the_same_place(self):
        camera = Mock(photo=lambda: PICTURE)
        face, elsewhere = (140, 50, 40, 40), (20, 50, 40, 40)
        found = self.finder([[face], [face]]).look(camera)
        self.assertEqual([(round(x, 2), by, round(cm)) for x, by, cm in found], [(.5, 'Gesicht', 110)])
        self.assertEqual(self.finder([[face], [elsewhere]]).look(camera), [])
        self.assertEqual(self.finder([[face], []]).look(camera), [])
        self.assertEqual(self.finder([[face], [face]]).look(Mock(photo=lambda: None)), [])

    def test_only_certain_people_from_the_object_model(self):
        camera = Mock(photo=lambda: PICTURE)
        items = [([0, .4, 1, .6], .8, 'person'), ([0, 0, 1, .2], .5, 'person'), ([0, .7, 1, .9], .9, 'chair')]
        found = self.finder(objects=[items, items]).look(camera)
        self.assertEqual([(round(x, 2), by, round(cm)) for x, by, cm in found], [(.5, 'KI', 150)])

    def test_failing_object_model_leaves_the_faces(self):
        face = (140, 50, 40, 40)
        finder = self.finder([[face], [face]])
        with patch.object(people.upgrade, 'infer', Mock(side_effect=OSError)), patch('builtins.print'):
            self.assertEqual(len(finder.look(Mock(photo=lambda: PICTURE))), 1)
        self.assertFalse(finder.ready)

    def test_distance_takes_the_nearest(self):
        poses = [(0, '', None, [Mock(span=.2), Mock(span=.1)])]
        self.assertEqual(people.distance(poses, [], look_around.TILT), 172)
        self.assertEqual(people.distance(poses, [(.5, 'Gesicht', 100)], look_around.TILT), 100)
        self.assertEqual(people.distance(poses, [(.5, 'Gesicht', 100)], 15), 70)
        self.assertIsNone(people.distance([], [], look_around.TILT))


if __name__ == '__main__':
    unittest.main()
