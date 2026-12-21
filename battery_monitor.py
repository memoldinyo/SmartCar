"""Battery telemetry from the SmartCar INA226 and its R002 (2 mΩ) shunt."""
import threading
import time

ADDRESS = 0x40
SHUNT_OHMS = 0.002
_lock = threading.Lock()
_latest = None
_updated = 0.0


def snapshot():
    with _lock:
        if _latest is None or time.monotonic() - _updated > 7:
            return dict(online=False, voltage=None, current=None, power=None)
        return dict(_latest)


def _word(bus, register, signed=False):
    data = bytes(bus.read_i2c_block_data(ADDRESS, register, 2))
    if len(data) != 2:
        raise OSError('Unvollständige INA226-Antwort')
    return int.from_bytes(data, 'big', signed=signed)


def run(running):
    global _latest, _updated
    while running.is_set():
        try:
            from smbus2 import SMBus
            with SMBus(1) as bus:
                if _word(bus, 0xfe) != 0x5449 or _word(bus, 0xff) >> 4 != 0x226:
                    raise OSError('Unerwartete INA226-Kennung')
                while running.is_set():
                    voltage = _word(bus, 0x02) * 0.00125
                    current = _word(bus, 0x01, signed=True) * 0.0000025 / SHUNT_OHMS
                    with _lock:
                        _latest = dict(online=True, voltage=voltage, current=current,
                                       power=voltage * current)
                        _updated = time.monotonic()
                    time.sleep(2)
        except (OSError, ImportError):
            with _lock:
                _latest = None
            time.sleep(2)
