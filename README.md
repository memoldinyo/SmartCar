# SmartCar

SmartCar ist ein lokales Dashboard für den Keyestudio KS0223 mit Raspberry Pi 4B und Raspberry Pi OS Lite 64 Bit. Es unterstützt Kamera, Winkerkennung, Sensoren, OLED und das Anlernen und Senden von IR-Fernbedienungstasten. Fire TV lässt sich über einen autorisierten ADB-Zugang bedienen.

## Betrieb auf einem eingerichteten Pi

Das Dashboard benötigt die zum Fahrzeug passende GPIO-Belegung, die Python-Abhängigkeiten und die vom Code referenzierten Modell-, Schrift- und Herstellerdateien. In der eingerichteten Python-Umgebung erzeugt `python dashboard14.py --set-password` das lokale Dashboard-Kennwort. `python dashboard141.py` startet den Dienst auf Port 8080. Die Bindeadresse wird über `SMARTCAR_BIND` gesetzt. Für den Einsatz im vertrauenswürdigen Heimnetz eine passende Adresse wählen.

Für Fire TV die erlaubten Geräteadressen lokal als kommagetrennte Liste in `SMARTCAR_FIRE_TV_IPS` setzen. Das Dashboard legt die Geräteprofile lokal an. IR-Empfang verwendet GPIO15 und die Ausgabe GPIO16. Die Gerätepfade sind `/dev/smartcar-ir` und `/dev/smartcar-ir-tx`.

Die Python-Tests lassen sich mit `python -m unittest discover` in einer separaten Kopie mit installierten Abhängigkeiten ausführen.