"""Glasses while looking for people, a heart and "Hallo!" for a person.

The OLED shows both as pictures, the LED matrix in front the icons only.

Works wherever the pose model runs: camera mode "Winken", look-around and exploring.
Afterwards the display shows again what was there before.
"""
from collections import deque
import threading
import time

import look_around
import matrix
import upgrade
import wave_gesture

HOLD = 8             # Seconds the greeting stays after the person was seen last.
NEEDED, WITHIN = 3, 1.5   # So many pictures with a person within so many seconds.

lock = threading.Lock()
wake = threading.Event()
seen = deque(maxlen=NEEDED)
until = 0.0
searching = False
shown = ''           # '', 'glasses' or 'heart'
worker = None


ICONS = dict(
    heart=(
        '...###....###...',
        '..#...#..#...#..',
        '.#..#..##..#..#.',
        '.#............#.',
        '..#..#....#..#..',
        '...#..####..#...',
        '....###..###....',
        '.......##.......'),
    glasses=(
        '................',
        '.#####....#####.',
        '#.....####.....#',
        '#...#.#..#...#.#',
        '#...#.#..#...#.#',
        '#.....#..#.....#',
        '.#####....#####.',
        '................'))


def columns(rows):
    """Bytes for the matrix, which is mounted upside down."""
    return tuple(sum(1 << (7-y) for y in range(8) if rows[y][x] == '#') for x in reversed(range(16)))


def picture():
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('1', (128, 64))
    draw = ImageDraw.Draw(image)
    # Heart: two circles and a triangle, face cut out.
    draw.ellipse((0, 4, 29, 33), fill=1)
    draw.ellipse((26, 4, 55, 33), fill=1)
    draw.polygon(((3, 27), (52, 27), (28, 61)), fill=1)
    draw.rectangle((15, 16, 40, 30), fill=1)
    draw.ellipse((15, 15, 21, 23), fill=0)
    draw.ellipse((34, 15, 40, 23), fill=0)
    draw.arc((15, 18, 40, 41), 20, 160, fill=0, width=3)
    size = 30
    while True:
        font = ImageFont.truetype(str(upgrade.BASE/'VCR_OSD_MONO_1.001.ttf'), size)
        left, top, right, bottom = draw.textbbox((0, 0), 'Hallo!', font=font)
        if right-left <= 67:
            break
        size -= 1
    draw.text((61-left, 32-(top+bottom)//2), 'Hallo!', font=font, fill=1)
    return image


def glasses():
    from PIL import Image, ImageDraw
    image = Image.new('1', (128, 64))
    draw = ImageDraw.Draw(image)
    for left in (12, 72):
        draw.rounded_rectangle((left, 14, left+44, 52), 14, outline=1, width=4)
        draw.ellipse((left+20, 25, left+33, 41), fill=1)   # Eyes looking sideways.
        draw.ellipse((left+27, 28, left+31, 33), fill=0)
    draw.arc((52, 20, 76, 40), 180, 360, fill=1, width=4)
    draw.line((0, 18, 13, 24), fill=1, width=4)
    draw.line((127, 18, 115, 24), fill=1, width=4)
    return image


def saw(poses):
    """Called with every result of the pose model."""
    if not poses:
        return
    now = time.monotonic()
    seen.append(now)
    if len(seen) == NEEDED and now-seen[0] <= WITHIN:
        greet()


def greet():
    """The heart for some seconds, before anything else."""
    change(until=time.monotonic()+HOLD)


def search(active):
    """Glasses for as long as the car looks for people."""
    change(searching=active)


def change(**values):
    global worker
    with lock:
        globals().update(values)
        if worker is None:
            worker = threading.Thread(target=run, name='greeting', daemon=True)
            worker.start()
    wake.set()


def show_matrix(wanted):
    if wanted:
        matrix.show_overlay(columns(ICONS[wanted]))
    else:
        matrix.end_overlay()


def show_oled(wanted):
    if wanted:
        upgrade.show_overlay(picture() if wanted == 'heart' else glasses())
    else:
        upgrade.end_overlay()


def run():
    global shown
    while True:
        wake.clear()
        with lock:
            left = until-time.monotonic()
            wanted = 'heart' if left > 0 else 'glasses' if searching else ''
        if wanted != shown:
            for display in (show_matrix, show_oled):
                try:
                    display(wanted)
                except Exception as exc:
                    print('Begrüßung:', type(exc).__name__, str(exc)[:120], flush=True)
            shown = wanted
        wake.wait(left if left > 0 else None)


def register():
    wave_gesture.on_poses = saw
    look_around.on_search, look_around.on_found = search, greet
