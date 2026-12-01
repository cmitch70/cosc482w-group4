"""Token bucket per channel: each request spends a token; tokens refill at the
adapter's requests_per_second, so bursts are allowed up to `burst` and the
long-run rate never exceeds the channel's limit."""

import threading
import time


class RateLimiter:
    def __init__(self, burst=2, clock=time.monotonic, sleep=time.sleep):
        self.burst = burst
        self.clock, self.sleep = clock, sleep
        self._buckets = {}   # channel_id -> (tokens, last_refill)
        self._lock = threading.Lock()

    def wait(self, channel_id, rate):
        while True:
            with self._lock:
                now = self.clock()
                tokens, last = self._buckets.get(channel_id, (self.burst, now))
                tokens = min(self.burst, tokens + (now - last) * rate)
                if tokens >= 1:
                    self._buckets[channel_id] = (tokens - 1, now)
                    return
                self._buckets[channel_id] = (tokens, now)
                delay = (1 - tokens) / rate
            self.sleep(delay)
