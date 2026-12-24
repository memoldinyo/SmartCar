# SmartCar einrichten

[Zur Projektübersicht und Pinbelegung](../README.md#gpio-belegung)

Referenz ist ein Raspberry Pi 4B mit Raspberry Pi OS Lite 64 Bit (Trixie), KS0223-Treiberboard und CSI-Kamera. Die Software startet über `dashboard141.py`. Der Dateiname ist historisch. Die nachfolgenden Befehle setzen ein eingerichtetes Betriebssystem und einen Benutzer mit Zugriff auf GPIO, I²C und Kamera voraus.

## 1. Software und Busse

Für den ersten Start die Motorversorgung trennen. Die Signalbelegung mit der eigenen Boardrevision abgleichen. Im Projekt verwendet der Ultraschallsensor GPIO14 und der IR-Empfänger GPIO15. Die serielle Konsole auf diesen Pins deaktivieren. SPI kollidiert mit Matrix und Kameraservo.

```bash
sudo apt update
sudo apt install git python3-venv python3-picamera2 python3-opencv python3-numpy python3-pil python3-libgpiod python3-lgpio python3-rpi-lgpio python3-smbus2 i2c-tools v4l-utils adb
git clone https://github.com/memoldinyo/SmartCar.git
cd SmartCar
python3 -m venv --system-site-packages ~/.venvs/smartcar
source ~/.venvs/smartcar/bin/activate
python -m pip install Flask==3.1.1 waitress==3.0.2 RPi.bme280==0.2.4
```

Auf dem Referenzsystem laufen Picamera2 0.3.39, OpenCV 4.10.0, NumPy 2.2.4, gpiod 2.2.0, lgpio 0.2.2.0, rpi-lgpio 0.6 und smbus2 0.4.3. Für die Echo-Zeitstempel wird die gpiod-2-API verwendet. Mit `rpicam-hello --list-cameras` und `i2cdetect -y 1` die Kamera und erwarteten I²C-Adressen prüfen.

In `/boot/firmware/config.txt` die relevanten Einträge im passenden Abschnitt abgleichen. Die letzten beiden Zeilen sind für den IR-Ausbau.

```ini
dtparam=i2c_arm=on
enable_uart=0
dtoverlay=gpio-ir,gpio_pin=15
dtoverlay=gpio-ir-tx,gpio_pin=16
```

Für den IR-Ausbau diese Regeln in `/etc/udev/rules.d/72-smartcar-ir.rules` ablegen. So bleiben die Richtungen bei wechselnder LIRC-Nummerierung korrekt.

```text
SUBSYSTEM=="lirc", KERNEL=="lirc[0-9]*", DRIVERS=="gpio_ir_recv", GROUP="gpio", MODE="0660", SYMLINK+="smartcar-ir"
SUBSYSTEM=="lirc", KERNEL=="lirc[0-9]*", DRIVERS=="gpio-ir-tx", GROUP="gpio", MODE="0660", SYMLINK+="smartcar-ir-tx"
```

Nach Änderungen an Boot-Konfiguration und Regeln neu starten. Mit `ls -l /dev/smartcar-ir*` und `ir-ctl -d /dev/smartcar-ir-tx --features` kontrollieren. Für den Empfang von Rohimpulsen wird das Empfangsgerät benötigt. Der INA226-Code setzt einen 2-mΩ-Shunt (R002) voraus. Bei einem anderen Shunt vor der Auswertung `SHUNT_OHMS` in `battery_monitor.py` anpassen.

## 2. Optionale Modelle und Schrift

Die folgenden externen Dateien sind separat bereitzustellen. Die Herstellerpfade unter `/home/pi/RaspberryPi-Car` sind in `extras.py` und `upgrade.py` hinterlegt. Bei einem anderen Benutzer oder Verzeichnis diese Pfade anpassen.

| Funktion | Datei relativ zum Herstellerverzeichnis |
| --- | --- |
| Gesichter | `Ai_recognition/Ai5_face_detection/haarcascade_frontalface_default.xml` |
| OLED | `VCR_OSD_MONO_1.001.ttf` |
| SSD Lite, Referenz mit TensorFlow 2.22.0 | `Ai_recognition/Ai6_TensorflowObject_recognition/ssdlite_mobilenet_v2_coco/frozen_inference_graph.pb` |
| COCO-Klassen | `Ai_recognition/Ai6_TensorflowObject_recognition/data/mscoco_label_map.pbtxt` |

Für die Winkerkennung die passende Datei `movenet.tflite` in einem separaten Arbeitsordner bereitstellen. Aus diesem Ordner mit aktivierter virtueller Umgebung `python ~/SmartCar/prepare_wave.py` ausführen, sofern das Repository unter `~/SmartCar` liegt. Das [Installationsskript](../prepare_wave.py) prüft den Modell-Hash und den LiteRT-Laufzeitbaustein und installiert sie in `~/.local/share/smartcar/movenet`. Bei einem Hashfehler Modellversion und Plattform abgleichen.

## 3. Anmelden und starten

Im Repository mit aktivierter virtueller Umgebung ein eigenes Kennwort mit mindestens zwölf Zeichen vergeben.

```bash
python dashboard14.py --set-password
python dashboard141.py
```

Lokal unter `http://127.0.0.1:8080/` anmelden. Vom PC aus ist mit `ssh -L 8080:127.0.0.1:8080 BENUTZER@PI-HOST` dieselbe Adresse nutzbar. Für direkten Zugriff im vertrauenswürdigen LAN vor dem Start `SMARTCAR_BIND` auf die lokale LAN-Adresse des Pi setzen. Der Dienst verwendet HTTP. Nur eine Instanz darf die Hardware belegen.

Für Fire TV auf dem Stick ADB-Debugging aktivieren, mit `adb connect STICK-IP:5555` unter dem Dienstbenutzer verbinden und den Dialog am Fernseher bestätigen. Vor dem Dienststart `SMARTCAR_FIRE_TV_IPS` auf die erlaubten IPv4-Adressen setzen, bei mehreren durch Kommas getrennt. Danach im Dashboard das Gerät anlegen. Ein optionaler `OPENAI_API_KEY` gehört ausschließlich in die lokale Dienstumgebung.

Die Anmeldung, Radpositionen, Servo-Endpunkte, IR-Tasten, Räume und Geräteprofile liegen in lokalen `.smartcar*`-Dateien und -Ordnern. Für eine Sicherung den Dienst anhalten und diese Dateien privat aufbewahren. Betriebssystemaktionen wie Neustart benötigen gesonderte lokale Berechtigungen.

## 4. Autonome Funktionen vorbereiten

1. Alle vier Räder zuordnen und den Geradeauslauf abgleichen.
2. Für Ultraschall und Kamera horizontal jeweils Links, Mitte und Rechts speichern, für die Kamera vertikal Hoch, Mitte und Runter.
3. Liniensensoren prüfen: Über dem Boden müssen alle drei 0 melden, angehoben 1.
4. Den automatischen Stopp mit niedrigem Tempo vor einem festen Hindernis prüfen, danach erst das Erkunden starten.

Für Gesichter und KI-Objekte werden die Modelle aus Abschnitt 2 gebraucht. Das TensorFlow-Modell läuft beim Erkunden in einem eigenen Prozess mit rund 1 GB Speicher und lädt auf dem Pi 4B bis zu 30 s. Ohne TensorFlow sucht das Fahrzeug nur nach Körper, Winken und Gesicht.

## Tests

In einer getrennten Arbeitskopie mit den Python-Abhängigkeiten ausführen.

```bash
python -m unittest discover
python -m unittest -v test_drive_hold
```

Für den Browsertest Node.js mit Playwright und Edge verwenden. Alternativ den installierten Browserkanal über `BROWSER_CHANNEL` auswählen.

```bash
npm install --no-save --package-lock=false playwright
node test_browser142.cjs
```

Der Browser lädt das Dashboard mit simulierten Antworten. Die Tests prüfen unter anderem Servoauswahl, Impulsdauer und Haltemodus. Der Python-Test ersetzt GPIO und prüft das Ablaufen der Fahrfreigabe. Die mechanischen Endpunkte, tatsächliche Radzuordnung und Reichweite des IR-Senders am jeweiligen Fahrzeug prüfen.

Bei Problemen zuerst die betroffene Ebene eingrenzen. Bei gesperrter Fahrt alle vier Radprofile kontrollieren. Bei fehlendem IR-Empfang die LIRC-Verknüpfungen und Gruppenrechte prüfen. Bei fehlendem Kamerabild andere Kameraprozesse beenden und die CSI-Erkennung prüfen. Bei fehlenden Umgebungswerten die Busadresse 0x76 und die Versorgung kontrollieren.
