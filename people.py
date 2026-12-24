"""Find people in a picture by face or as an object, next to the pose model.

The object model takes up to half a minute to load. It gets its own process for as
long as the car explores, and until it is ready only faces and poses count.
"""
import socket
import subprocess
import sys
import threading

import cv2
import numpy as np

import extras
import look_around
import upgrade

SCORE = .6           # Certainty of the object model for a person.
SHOULDERS, FACE, BODY = 40, 16, 35   # Usual widths in centimetres, rather small to stay away.


class Finder:
    def __init__(self):
        self.ready = self.closed = False
        self.channel = self.process = None
        threading.Thread(target=self.load, name='people', daemon=True).start()

    def load(self):
        try:
            self.channel, child = socket.socketpair()
            with child:
                self.channel.settimeout(90)
                self.process = subprocess.Popen(
                    ['nice', '-n', '10', sys.executable, '-u', upgrade.__file__, '--inference'],
                    stdin=child, stdout=child)
            upgrade.infer(self.channel, np.zeros(upgrade.FRAME_SHAPE, np.uint8))
            self.channel.settimeout(5)
            self.ready = not self.closed
        except Exception as exc:
            if not self.closed:
                print('Menschensuche ohne KI-Objekte:', type(exc).__name__, str(exc)[:120], flush=True)
        if not self.ready:
            self.close()

    def close(self):
        self.closed, self.ready = True, False
        if self.channel:
            self.channel.close()
        if self.process:
            self.process.kill()
            self.process.wait()

    def objects(self, frame):
        """[(x, distance in cm)] of the people in the picture."""
        if not self.ready:
            return []
        try:
            found, _ = upgrade.infer(self.channel, cv2.resize(frame, (320, 240)))
        except Exception as exc:
            print('KI-Objekte:', type(exc).__name__, str(exc)[:120], flush=True)
            self.close()
            return []
        return [((box[1]+box[3])/2, by_size(BODY, box[3]-box[1])) for box, score, name in found if name == 'person' and score >= SCORE]

    def once(self, jpeg):
        """[(x, kind, distance in cm)]"""
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        small = cv2.cvtColor(cv2.resize(frame, None, fx=.5, fy=.5), cv2.COLOR_BGR2GRAY)
        width = small.shape[1]
        hits = [((x+w/2)/width, 'Gesicht', by_size(FACE, w/width))
                for x, _, w, _ in extras.cascade.detectMultiScale(small, 1.2, 6, minSize=(24, 24))]
        return hits+[(x, 'KI', cm) for x, cm in self.objects(frame)]

    def look(self, camera):
        """Only what two pictures in a row show at the same place."""
        jpeg = camera.photo()
        first = self.once(jpeg) if jpeg else []
        jpeg = camera.photo() if first else None
        second = self.once(jpeg) if jpeg else []
        return [hit for hit in second if any(abs(hit[0]-other[0]) < .12 for other in first)]


def by_size(size, share):
    """Distance of something of known size that takes this share of the picture's width."""
    return look_around.FOCAL*size/max(share, .01)


def distance(frames, hits, tilt):
    """Distance of the nearest person by size, or None. Frames are pose results."""
    poses = [pose for frame in frames[-3:] for pose in frame[3]]
    sizes = [by_size(SHOULDERS, pose.span) for pose in poses]+[cm for _, _, cm in hits]
    # Looking up steeply, the head is farther away than the feet.
    return round(min(sizes)*(.7 if tilt < look_around.TILT else 1)) if sizes else None
