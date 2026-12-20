"""Independent BME280 acquisition for SmartCar V2."""
import math
import threading
import time
from datetime import datetime

_lock = threading.Lock()
_state = dict(online=False, temperature=None, humidity=None, pressure=None,
              dew_point=None, last_success=None, error='Initialisierung')
_last_mono = None


def snapshot():
    with _lock:
        result = dict(_state)
        last_mono = _last_mono
    if result['online'] and (last_mono is None or time.monotonic() - last_mono > 7):
        result.update(online=False, temperature=None, humidity=None,
                      pressure=None, dew_point=None, error='Messwerte veraltet')
    return result


def _dew_point(t, h):
    if h <= 0:
        return None
    a, b = 17.62, 243.12
    g = math.log(h / 100.0) + a * t / (b + t)
    return round(b * g / (a - g), 2)


def run(running):
    global _last_mono
    while running.is_set():
        try:
            import smbus2
            import bme280
            with smbus2.SMBus(1) as bus:
                calibration = bme280.load_calibration_params(bus, 0x76)
                while running.is_set():
                    started = time.monotonic()
                    data = bme280.sample(bus, 0x76, calibration)
                    t, h, p = (float(data.temperature), float(data.humidity),
                               float(data.pressure))
                    if not all(math.isfinite(v) for v in (t, h, p)) or not (
                            -40 <= t <= 85 and 0 <= h <= 100 and 300 <= p <= 1100):
                        raise ValueError('Messwerte ausserhalb des Sensorbereichs')
                    with _lock:
                        _state.update(online=True, temperature=round(t, 2),
                                      humidity=round(h, 2), pressure=round(p, 2),
                                      dew_point=_dew_point(t, h),
                                      last_success=datetime.now().astimezone().isoformat(timespec='seconds'),
                                      error='')
                        _last_mono = time.monotonic()
                    time.sleep(max(0, 2.0 - (time.monotonic() - started)))
        except Exception as exc:
            with _lock:
                _state.update(online=False, temperature=None, humidity=None,
                              pressure=None, dew_point=None,
                              error=type(exc).__name__ + ': ' + str(exc))
            time.sleep(2)
