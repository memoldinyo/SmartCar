"""Automatic stop when something is ahead or the floor is missing."""
import threading
import time

import radar_servo

AHEAD = ('vor', 'vor-links', 'vor-rechts')
# The line sensors sit at the front, so only driving backwards leads away from an edge.
OVER_EDGE = AHEAD + ('links', 'rechts')
NOTHING_IN_RANGE = ('Echo länger als 30 ms', 'Über 400 cm')
MAX_AGE = .5

enabled = True  # Deliberately not saved: every service start begins protected.
moving = threading.Event()
tracking = None  # Set by app.py, returns the three line sensors (1 = no floor).
measured = None  # Time of the last usable measurement, with or without an echo.
echo = None  # (time, cm) of the last echo.


def note(cm, reason=''):
    """Take over one ultrasonic measurement."""
    global measured, echo
    now = time.monotonic()
    if cm is not None:
        echo = (now, cm)
    if cm is not None or reason in NOTHING_IN_RANGE:
        measured = now


def pause():
    """Seconds until the next ultrasonic measurement."""
    return .05 if moving.is_set() else .2


def stop_distance(speed):
    """Centimetres to keep free: a fixed reserve plus the way driven while reacting."""
    return 15 + speed/2


class Watch:
    """Supervises one drive command. Creating it may turn the ultrasonic sensor forward."""

    def __init__(self, direction, speed):
        self.ahead = direction in AHEAD
        self.edge = direction in OVER_EDGE
        self.limit = stop_distance(speed)
        self.no_floor = 0
        self.front = None
        self.cause = ''  # 'edge', 'sensor' or 'obstacle' once check() has a reason.
        if self.ahead:
            before = radar_servo.last_commands.get('radar')
            self.front = radar_servo.face_front()
            if before != self.front:
                self.wait_for_measurement()

    def wait_for_measurement(self):
        # Measurements taken while the sensor was still turning do not count.
        global echo
        echo = None
        start = time.monotonic()
        while (measured is None or measured <= start) and time.monotonic() < start+MAX_AGE:
            time.sleep(.01)

    def ready(self):
        """Reason not to start at all. Two checks, as a single floor reading is not enough."""
        return self.check() or time.sleep(.005) or self.check()

    def check(self):
        if self.edge:
            self.no_floor = self.no_floor+1 if any(tracking()) else 0
            if self.no_floor >= 2:
                self.cause = 'edge'
                return 'Kein Boden unter dem Liniensensor. Nur rückwärts fahren.'
        if self.ahead:
            self.cause = 'sensor'
            if radar_servo.last_commands.get('radar') != self.front:
                return 'Ultraschallsensor zeigt nicht mehr nach vorn.'
            now, last = time.monotonic(), echo
            if measured is None or now-measured > MAX_AGE:
                return 'Ultraschall liefert keine Messwerte.'
            # A missing echo right after a close one does not mean the way is free.
            if last and now-last[0] <= MAX_AGE and last[1] < self.limit:
                self.cause = 'obstacle'
                return f'Hindernis in {last[1]:.0f} cm.'
            self.cause = ''
        return None
