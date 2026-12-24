import cv2
import time
import re
import queue
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path
import extras

BASE = Path('/home/pi/RaspberryPi-Car')

MODEL = BASE / 'Ai_recognition/Ai6_TensorflowObject_recognition'
GRAPH = MODEL / 'ssdlite_mobilenet_v2_coco/frozen_inference_graph.pb'
LABELS = MODEL / 'data/mscoco_label_map.pbtxt'

# =========================
# OLED DISPLAY
# =========================

oled = None
oled_lock = threading.Lock()
oled_image = None     # What the display shows without the greeting.
oled_overlay = False  # The greeting covers it for a moment.

def write_oled(text, font_size=14):
    global oled_image
    from PIL import Image, ImageDraw, ImageFont

    lines = text.splitlines()

    if len(lines) > 4:
        raise ValueError('Maximal vier Zeilen erlaubt')

    image = Image.new('1', (128, 64))
    draw = ImageDraw.Draw(image)

    font = ImageFont.truetype(
        str(BASE / 'VCR_OSD_MONO_1.001.ttf'), font_size
    )

    for i, line in enumerate(lines):
        if draw.textlength(line, font=font) > 128:
            raise ValueError('Zeile zu lang')

        draw.text((0, i * 16), line, font=font, fill=1)

    with oled_lock:
        oled_image = image
        if not oled_overlay:
            send_oled(image)


def show_overlay(image):
    global oled_overlay
    with oled_lock:
        oled_overlay = True
        send_oled(image)


def end_overlay():
    """Back to what was shown before or has been written meanwhile."""
    global oled_overlay
    from PIL import Image
    with oled_lock:
        oled_overlay = False
        send_oled(oled_image or Image.new('1', (128, 64)))


def send_oled(image):
    """Only while holding oled_lock."""
    import os
    import fcntl

    pixels = image.load()
    buffer = bytearray(1024)

    for page in range(8):
        for x in range(128):
            value = 0
            for bit in range(8):
                if pixels[x, page * 8 + bit]:
                    value |= 1 << bit

            buffer[page * 128 + x] = value

    fd = os.open('/dev/i2c-1', os.O_RDWR)

    try:
        fcntl.ioctl(fd, 0x0703, 0x3C)

        def command(*values):
            os.write(fd, bytes([0x00] + list(values)))

        command(
            0xAE,
            0xD5, 0x80,
            0xA8, 0x3F,
            0xD3, 0x00,
            0x40,
            0x8D, 0x14,
            0x20, 0x00,
            0xA1,
            0xC8,
            0xDA, 0x12,
            0x81, 0xCF,
            0xD9, 0xF1,
            0xDB, 0x40,
            0xA4,
            0xA6,
            0x2E
        )

        command(0x21, 0, 127)
        command(0x22, 0, 7)

        for i in range(0, 1024, 16):
            os.write(
                fd,
                bytes([0x40]) + buffer[i:i+16]
            )

        command(0xAF)

    finally:
        os.close(fd)


# =========================
# TENSORFLOW KI
# =========================

jobs = queue.Queue(maxsize=1)
worker = None
result = (0, [], 'KI wird geladen...')
last_submit = 0
ai_interval = 1.0
failed = False

def read_labels():
    labels = {}

    for item in re.findall(
        r'item\s*\{(.*?)\}',
        LABELS.read_text(),
        re.S
    ):
        number = re.search(r'\bid:\s*(\d+)', item)

        name = re.search(
            r"""display_name:\s*['"]([^'"]+)""",
            item
        )

        if name is None:
            name = re.search(
                r"""name:\s*['"]([^'"]+)""",
                item
            )

        if number and name:
            labels[int(number.group(1))] = name.group(1)

    return labels


# Run TensorFlow outside the dashboard process. Its native memory is returned
# to Linux when the camera no longer submits object detection frames.
AI_IDLE_SECONDS = 60
FRAME_SHAPE = (240, 320, 3)


def inference_server():
    import numpy as np
    import tensorflow as tf

    labels = read_labels()
    graph = tf.Graph()
    with graph.as_default():
        definition = tf.compat.v1.GraphDef()
        definition.ParseFromString(GRAPH.read_bytes())
        tf.import_graph_def(definition, name='')
    config = tf.compat.v1.ConfigProto(intra_op_parallelism_threads=2,
                                      inter_op_parallelism_threads=2)
    image = graph.get_tensor_by_name('image_tensor:0')
    outputs = [graph.get_tensor_by_name('detection_' + key + ':0')
               for key in ('boxes', 'scores', 'classes')]
    size = int(np.prod(FRAME_SHAPE))
    with tf.compat.v1.Session(graph=graph, config=config) as session:
        while True:
            raw = sys.stdin.buffer.read(size)
            if len(raw) != size:
                return
            frame = np.frombuffer(raw, dtype=np.uint8).reshape(FRAME_SHAPE)
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            start = time.monotonic()
            boxes, scores, classes = session.run(outputs, feed_dict={image: rgb[None, ...]})
            items = [(box.tolist(), float(score), labels.get(int(cls), str(int(cls))))
                     for box, score, cls in zip(boxes[0], scores[0], classes[0])
                     if score >= 0.50]
            elapsed = time.monotonic() - start
            text = '{} Objekte | KI: {:.1f} s'.format(len(items), elapsed)
            print(json.dumps([items[:10], text]), flush=True)


def infer(channel, frame):
    if frame.shape != FRAME_SHAPE or str(frame.dtype) != 'uint8':
        raise ValueError('Ungültiges KI-Bild')
    channel.sendall(frame.tobytes())
    answer = bytearray()
    while len(answer) < 65536:
        chunk = channel.recv(4096)
        if not chunk:
            raise EOFError('KI-Prozess beendet')
        answer.extend(chunk)
        if answer.endswith(b'\n'):
            return json.loads(answer)
    raise ValueError('Ungültige KI-Antwort')


def ai_worker():
    global result, failed
    while True:
        _, frame = jobs.get()
        if extras.mode != 'object':
            continue
        failed = False
        result = (0, [], 'KI wird geladen...')
        try:
            # One request at a time. Only the newest pending frame is queued.
            channel, child = socket.socketpair()
            with channel, child:
                channel.settimeout(90)
                with subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()),
                                       '--inference'], stdin=child, stdout=child) as process:
                    child.close()
                    try:
                        while True:
                            if extras.mode == 'object':
                                detections, text = infer(channel, frame)
                                result = (time.monotonic(), detections, text)
                            del frame
                            try:
                                _, frame = jobs.get(timeout=AI_IDLE_SECONDS)
                            except queue.Empty:
                                result = (0, [], 'KI wird geladen...')
                                break
                    finally:
                        channel.close()
                        try:
                            process.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            process.kill()
        except Exception as exc:
            failed = True
            result = (0, [], 'KI-Fehler: ' + str(exc))
            print('TensorFlow-Fehler:', exc, flush=True)
            # Avoid a tight restart loop if the model is missing.
            time.sleep(10)
            try:
                jobs.get_nowait()
            except queue.Empty:
                pass
            failed = False


def process_frame(frame):
    global worker, last_submit

    if extras.mode != 'object':
        return extras.process_frame(frame)

    if worker is None:
        worker = threading.Thread(
            target=ai_worker,
            daemon=True
        )
        worker.start()

    now = time.monotonic()

    if not failed and now - last_submit >= ai_interval:
        small = cv2.resize(frame, (320, 240))

        try:
            jobs.get_nowait()
        except queue.Empty:
            pass

        try:
            jobs.put_nowait((now, small))
        except queue.Full:
            pass

        last_submit = now

    stamp, detections, info = result
    extras.vision_info = info

    height, width = frame.shape[:2]

    if stamp and now - stamp < 5:

        for box, score, name in detections:
            y1, x1, y2, x2 = box

            x1 = max(0, int(x1 * width))
            x2 = min(width - 1, int(x2 * width))
            y1 = max(0, int(y1 * height))
            y2 = min(height - 1, int(y2 * height))

            cv2.rectangle(
                frame,
                (x1, y1),
                (x2, y2),
                (0, 255, 0),
                2
            )

            label = '{} {}%'.format(
                name, int(score * 100)
            )

            cv2.putText(
                frame,
                label,
                (x1, max(20, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 255, 0),
                2
            )

    return frame


if __name__ == '__main__' and sys.argv[1:] == ['--inference']:
    inference_server()
