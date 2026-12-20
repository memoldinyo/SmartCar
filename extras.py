import cv2

mode = 'normal'
vision_info = ''
previous_cpu = None

cascade = cv2.CascadeClassifier(
    '/home/pi/RaspberryPi-Car/Ai_recognition/'
    'Ai5_face_detection/haarcascade_frontalface_default.xml'
)

qr = cv2.QRCodeDetector()

def system_stats():
    global previous_cpu

    with open('/proc/stat') as f:
        values = list(map(int, f.readline().split()[1:9]))

    total = sum(values)
    idle = values[3] + values[4]
    cpu = None

    if previous_cpu is not None:
        dt = total - previous_cpu[0]
        di = idle - previous_cpu[1]

        if dt > 0:
            cpu = round(100 * (1 - di / dt), 1)

    previous_cpu = (total, idle)

    with open('/proc/meminfo') as f:
        mem = {
            line.split(':')[0]: int(line.split()[1])
            for line in f
        }

    ram = round(
        100 * (1 - mem['MemAvailable'] / mem['MemTotal']), 1
    )

    return {'cpu': cpu, 'ram': ram}


def process_frame(frame):
    global vision_info
    current = mode

    try:
        if current == 'face':
            if cascade.empty():
                vision_info = 'Gesichtsmodell fehlt'
                return frame

            small = cv2.resize(frame, None, fx=0.5, fy=0.5)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            faces = cascade.detectMultiScale(
                gray, 1.2, 5, minSize=(24, 24)
            )

            for x, y, w, h in faces:
                cv2.rectangle(
                    frame, (2*x, 2*y),
                    (2*(x+w), 2*(y+h)),
                    (0,255,0), 2
                )

            vision_info = str(len(faces)) + ' Gesichter'

        elif current == 'color':
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

            mask1 = cv2.inRange(
                hsv, (0,100,80), (10,255,255)
            )
            mask2 = cv2.inRange(
                hsv, (170,100,80), (179,255,255)
            )
            mask = cv2.bitwise_or(mask1, mask2)

            contours = cv2.findContours(
                mask, cv2.RETR_EXTERNAL,
                cv2.CHAIN_APPROX_SIMPLE
            )[-2]

            count = 0

            for c in contours:
                if cv2.contourArea(c) > 500:
                    x,y,w,h = cv2.boundingRect(c)

                    cv2.rectangle(
                        frame, (x,y), (x+w,y+h),
                        (0,255,0), 2
                    )

                    cv2.putText(
                        frame, 'ROT', (x,max(15,y-5)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, (0,255,0), 2
                    )
                    count += 1

            vision_info = str(count) + ' rote Objekte'

        elif current == 'qr':
            data, points, _ = qr.detectAndDecode(frame)

            if points is not None:
                cv2.polylines(
                    frame,
                    [points.reshape(-1,2).astype('int32')],
                    True, (0,255,0), 2
                )

            vision_info = data if data else 'Kein QR-Code gelesen'

        else:
            vision_info = 'Normales Livebild'

    except Exception as e:
        vision_info = 'Erkennungsfehler: ' + str(e)

    return frame
