"""Send one servo position in a process of its own: servo_pulse.py <pin> <µs>.

The servo holds whatever the last pulse told it. Software pulses are now and
then too long or short, so every pulse is timed and the last one has to fit.
"""
import sys
import time

PERIOD = .02
PULSES, MAX_PULSES = 40, 100
TOLERANCE = 15


def switch(gpio, h, pin, level):
    """Switch the pin and return when, taken as the middle of the call.

    With the processor clocked down a call takes more than 10 µs. Counting all
    of it as pulse length would reject every pulse.
    """
    before = time.perf_counter_ns()
    gpio.gpio_write(h, pin, level)
    return (before + time.perf_counter_ns()) // 2


def exact_pulse(gpio, h, pin, value):
    start = switch(gpio, h, pin, 1)
    while time.perf_counter_ns() < start + value*1000:
        pass
    return switch(gpio, h, pin, 0) - start <= (value+TOLERANCE)*1000


def send(gpio, pin, value):
    h = gpio.gpiochip_open(0)
    try:
        gpio.gpio_claim_output(h, pin, 0)
        try:
            for count in range(1, MAX_PULSES+1):
                fits = exact_pulse(gpio, h, pin, value)
                if fits and count >= PULSES:
                    return count
                time.sleep(PERIOD - value/1e6)
        finally:
            gpio.gpio_write(h, pin, 0)
    finally:
        gpio.gpiochip_close(h)
    raise RuntimeError('Servo pulse timing')


if __name__ == '__main__':
    import lgpio
    send(lgpio, int(sys.argv[1]), int(sys.argv[2]))
