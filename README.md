# SmartCar · Keyestudio Smart Car Kit for Raspberry Pi KS0223

**Drive a four-wheel Raspberry Pi robot from your browser.** This project adds a German web dashboard, individual wheel calibration, camera pan and tilt, ultrasonic ranging, local computer vision and an infrared learning remote to the Keyestudio KS0223.

Mit SmartCar steuerst du den Roboter vom Handy oder PC, prüfst die vier Motoren einzeln und richtest Kamera und Ultraschallsensor unabhängig voneinander aus. Der Raspberry Pi liefert Livebild und Messwerte. Das Dashboard läuft auf dem Fahrzeug und funktioniert für die lokale Bedienung ohne Cloud-Konto.

[Installation](docs/SETUP.md) · [Pinbelegung](#gpio-belegung) · [Bedienung](#fahren-und-kalibrieren) · [Entwicklung](#mitarbeiten)

<table><tr><td width="43%"><img src="docs/ks0223.jpg" alt="KS0223 auf dem Prüfplatz mit Raspberry Pi, Kamera und vier Rädern"></td><td><img src="docs/drive.png" alt="Fahrsteuerung mit acht Richtungen, Stopp, Geschwindigkeit und Impulsdauer"></td></tr>
<tr><td>Versuchsfahrzeug mit zusätzlicher Sensorik</td><td>Fahrpult bei 25 % PWM und 250 ms Impulsdauer</td></tr></table>

Die Fotos zeigen den Projektaufbau in verschiedenen Ausbaustufen. Die Screenshots stammen aus dem Dashboard im Browsertest mit Beispieldaten. Die Erweiterungen hängen von der installierten Hardware ab.

### Dashboard 1.8.0

Die Übersicht zeigt alle Bereiche. Die Reiter Kamera, Ultraschall, Temperatur, Fahren, Geräte und System zeigen die zugehörigen Bedienfelder. Der Browser ruft dasselbe Livebild in der Übersicht und in den Reitern Kamera, Fahren und Ultraschall ab.

Der Ultraschallregler ordnet den gespeicherten Positionen Links, Mitte und Rechts die Winkel 0°, 90° und 180° zu. Dazwischen rechnet die Oberfläche den Puls abschnittsweise um. Die Anzeige ist ein aus dem Puls abgeleiteter Sollwinkel. Beim Loslassen des Reglers oder über die Grad-Eingabe fährt der Servo die Position an.

Den Kamera-Joystick ziehen und loslassen oder mit den Pfeiltasten bedienen. Die Empfindlichkeit legt den maximalen Winkelschritt pro Bewegung fest. Für jede Achse müssen die Mitte und mindestens ein Endpunkt gespeichert sein. Der Joystick lässt nur Bewegungen im eingemessenen Teilbereich zu. Die horizontale Achse fährt beim Wechsel auf die andere Seite zuerst die kalibrierte Mitte an. Nach einem Dienstneustart fährt sie bei der ersten Bewegung ebenfalls zuerst die gespeicherte Mitte an. Ein diagonaler Ausschlag bewegt erst die horizontale und dann die vertikale Achse.

| Ultraschallregler | Kamera-Joystick |
| --- | --- |
| ![Halbkreis bei 135 Grad](docs/ultraschall-regler.png) | ![Kreisförmiger Joystick mit vier Richtungspfeilen](docs/kamera-joystick.png) |

## Fahren und kalibrieren

Im Reiter **Fahren** ist **Fahren per Tastatur** anfangs ausgeschaltet. Nach dem Einschalten steuern die Pfeiltasten vorwärts, rückwärts, links und rechts. Der Browser merkt sich die Einstellung. Im Impulsmodus löst jeder neue Tastendruck einen Fahrschritt aus. Im Haltemodus fährt das Fahrzeug bis zum Loslassen. Esc sendet Stopp. Beim Bearbeiten eines Eingabefelds werden Richtungstasten für das Feld verwendet.

1. **Räder zuordnen.** Fahrzeug aufbocken, alle Räder freistellen und die Motorversorgung abschaltbar halten. Im Motorprüfstand M1 bis M4 jeweils kurz testen. Position aus Fahrzeugsicht auswählen, bei Bedarf die Drehrichtung umkehren und jedes Rad speichern. Erst mit vier verschiedenen Radpositionen ist die gemeinsame Fahrt möglich.
2. **Geradeauslauf abgleichen.** Mit niedriger PWM beginnen. Die gespeicherten Werte legen das Verhältnis zwischen den Rädern fest. Bei 80 und 100 als Radwerten und 50 % Fahrgeschwindigkeit erhalten die Räder beispielsweise 40 und 50 % PWM. Die Prozentangabe beschreibt das Steuersignal. Die tatsächliche Geschwindigkeit hängt von Last und Versorgung ab.
3. **Fahrmodus wählen.** Ein Klick fährt 10 bis 5000 ms in Schritten von 10 ms. Im Haltemodus die Richtung per Maus, Touch oder fokussierter Taste mit Leertaste bzw. Enter halten. Loslassen, Fokusverlust oder Stopp beenden die Haltefahrt. Ohne Erneuerung verfällt die Freigabe nach 600 ms. Die diagonalen Pfeile treiben jeweils eine Seite an, die Drehpfeile beide Seiten gegenläufig.
4. **Servos einmessen.** Achse auswählen, bei freiem Schwenkbereich mit 1500 µs beginnen und mit einer wählbaren Schrittweite von 1 bis 500 µs nachstellen (Vorgabe 50 µs). Mitte und beide Endpositionen vor dem jeweiligen mechanischen Anschlag speichern. Beim Ultraschallservo gelten anfangs 1000–2000 µs. Die Rechts- und Linksgrenze lassen sich innerhalb von 250–2750 µs speichern. Beim Speichern der Grenzen bewegt sich der Servo nicht. Die aktiven Grenzen und gespeicherten Positionen liegen auf dem Pi. Die Schrittweite merkt sich der Browser getrennt pro Achse. Die mechanischen Endpositionen in kleinen Schritten prüfen und separat speichern. Für beide Kameraachsen gelten anfangs ebenfalls 1000–2000 µs. Die Unter- und Obergrenze für links/rechts und hoch/runter werden getrennt gespeichert. Die Software erlaubt für die Kamera 200–4000 µs. Die mechanischen Endpunkte für den Joystick werden separat kalibriert. An der Kamera die tatsächliche Richtung beobachten und den angefahrenen Puls der passenden Endposition zuordnen. Die Anzeige zeigt den zuletzt angeforderten Puls. Die tatsächliche Position am Fahrzeug kontrollieren.

**Die manuelle Fahrt hat keine automatische Hindernisbremsung.** Zuerst aufgebockt prüfen, auch das Anhalten. Für Fahrversuche eine freie Fläche wählen und die Stromabschaltung erreichbar halten.

| Motorprüfstand | Ultraschallservo |
| --- | --- |
| ![Einzelradtest und Richtungsumkehr](docs/wheel.png) | ![Schwenkpositionen des Entfernungssensors](docs/radar.png) |
| Pro Rad Richtung, PWM und Testdauer prüfen. | Links, Mitte und Rechts unabhängig von der Kamera speichern. |
| **Kameraservos** | **Umgebung** |
| ![Vertikale Kamerakalibrierung](docs/camera.png) | ![Messwerte des BME280](docs/environment.png) |
| Eine Achse für links/rechts, eine für hoch/runter. | Temperatur, Feuchte, Luftdruck und berechneter Taupunkt. |

## Kamera, Sensoren und Fernbedienung

- **Bildverarbeitung.** Picamera2 liefert den Stream. Auflösung, Bildrate und Analyseintervall lassen sich anpassen. OpenCV verarbeitet unter anderem QR-Codes und Gesichter. Die optionale COCO-Objekterkennung nutzt SSD Lite MobileNet V2. MoveNet verfolgt Schulter, Ellenbogen und Handgelenk zur Winkerkennung. Die Richtungsanzeige dient zur Beobachtung. Eine erkannte Geste löst keine autonome Fahrt aus.
- **Sensoren und Anzeigen.** Das Dashboard zeigt Ultraschallabstand, drei Liniensignale und optionale I²C-Messwerte. Der INA226 liefert Spannung, Strom und Leistung. Das OLED zeigt beim Start für etwa eine Minute den Status und die Schnittstellenadressen. Die LED-Matrix kann Text und Symbole anzeigen.
- **Fernseher.** Im Gerätebereich einen Fernseher anlegen, eine Funktion wie „Lauter“ auswählen und die Originaltaste zum Empfänger richten. Zum Senden die separate IR-LED auf den Fernseher ausrichten. Für Sendernamen die Programmplätze und benötigten Zifferntasten einrichten. Die Gerätefunktionen sind von der SmartCar-Fernbedienung getrennt.
- **Fire TV und Textbefehle.** Einen autorisierten Fire TV über ADB verbinden, Apps einlesen und beispielsweise „Starte YouTube auf dem Firestick“ eingeben. Die Verfügbarkeit hängt vom Stick, den installierten Apps und den Freigaben am Fernseher ab. Lokale Befehle verarbeitet der Pi. Die optionale OpenAI-Anbindung benötigt einen eigenen API-Zugang.

| IR-Empfänger am Chassis | INA226 am I²C-Bus |
| --- | --- |
| <img src="docs/ir.jpg" width="300" alt="Dreipoliger IR-Empfänger neben dem Rad"> | <img src="docs/ina226.jpg" width="300" alt="INA226-Modul neben dem Ultraschallsensor beim Aufbau"> |
| Die schwarze Empfangslinse nimmt Fernbedienungssignale auf. | Foto während des Einbaus. Die Messanschlüsse sind hier noch offen. |

## GPIO-Belegung

![40-polige Stiftleiste des Raspberry Pi 4B mit physischen Pin-Nummern und BCM-Zuordnung](docs/pinout.png)

Die großen Zahlen im Plan sind **physische Steckplätze**. Python verwendet **BCM-Nummern**. Die beiden Richtungsleitungen heißen hier A und B. Die Zuordnung von M1–M4 zum jeweiligen Rad ergibt sich aus der Verkabelung.

| Funktion | BCM | Physische Pins |
| --- | --- | --- |
| M1 A / B / PWM | 22 / 23 / 1 | 15 / 16 / 28 |
| M2 A / B / PWM | 20 / 21 / 0 | 38 / 40 / 27 |
| M3 A / B / PWM | 24 / 25 / 12 | 18 / 22 / 32 |
| M4 A / B / PWM | 26 / 27 / 13 | 37 / 13 / 33 |
| Ultraschall Trigger / Echo / Schwenkservo | 14 / 4 / 5 | 8 / 7 / 29 |
| Kamera horizontal / vertikal | 7 / 6 | 26 / 31 |
| Liniensensoren in Lesereihenfolge | 17 / 18 / 19 | 11 / 12 / 35 |
| IR-Eingang / IR-Ausgang | 15 / 16 | 10 / 36 |
| LED-Matrix Takt / Daten | 8 / 9 | 24 / 21 |
| I²C SDA / SCL | 2 / 3 | 3 / 5 |
| Im Projekt unbelegt | 10 / 11 | 19 / 23 |

Die Kamera selbst verwendet CSI. BME280 (0x76), OLED (0x3C) und INA226 (0x40) teilen sich den I²C-Bus. BCM 0/1 sind beim Pi für die HAT-Identifikation vorgesehen und werden bei diesem Aufbau als PWM verwendet. Vor Erweiterungen mögliche Konflikte mit HAT, SPI und UART prüfen. Der Plan dokumentiert die Signalzuordnung dieses Aufbaus. Motoren über das Treiberboard betreiben und bei einem 5-V-Echo eine passende Pegelanpassung auf 3,3 V vorsehen.

## Mitarbeiten

| Aufgabe | Einstieg |
| --- | --- |
| Bedienoberfläche und HTTP-Routen | [HTML und JavaScript](dashboard141.html), [Dienst](dashboard141.py), [Anmeldung](dashboard14.py) |
| Fahrlogik und Servoprofile | [Motoren](motor_bench.py), [Servoachsen](radar_servo.py) |
| Kamera und Modelle | [Kamerapipeline](performance142.py), [Winken](wave_gesture.py), [Objekterkennung](upgrade.py) |
| Hardware und Telemetrie | [Sensoren](app.py), [BME280](environment_monitor.py), [INA226](battery_monitor.py) |
| IR, Geräte und Befehle | [Empfang](ir141.py), [Geräte](remotes.py), [Text](smartchat.py) |

Für einen Beitrag das Repository forken, einen eigenen Branch anlegen und die [Tests](docs/SETUP.md#tests) ausführen. Im Pull Request Pi-Modell, Betriebssystem, geänderte Module und beobachtetes Verhalten nennen. Bei Hardwareänderungen die Pinbelegung ergänzen. Für Fehlerberichte reichen reproduzierbare Schritte und bereinigte Protokolle. Geräteprofile, Schlüssel, Netzadressen und private Aufnahmen lokal behalten.
