# rate_limit.py — in-memory throttle for the public /ask endpoint.
#
# Every /ask can cost up to ~$0.17 of OpenAI (the full clause corpus on gpt-4o),
# and the endpoint is public with open CORS, so a bot could burn the credits.
# Each Render service runs one Python process, so in-memory counters are enough;
# a restart simply resets them. Limits are env vars so they can be changed in
# Render without a redeploy. Identical copy in ../hoa-backend-dev (keep in sync).
import os
import threading
import time
from collections import deque

BUSY_MESSAGE = (
    "The HOA assistant is getting a lot of questions right now. "
    "Please try again in a few minutes."
)

_DAY = 86400
_MINUTE = 60


class AskLimiter:
    """Allows a question unless one of three limits is reached:
    per visitor per minute, per visitor per day, and all visitors per day.
    check() records allowed questions only, so blocked retries cost nothing."""

    def __init__(self, per_ip_minute, per_ip_day, global_day, clock=time.time):
        self.per_ip_minute = per_ip_minute
        self.per_ip_day = per_ip_day
        self.global_day = global_day
        self._clock = clock
        self._by_ip = {}
        self._all = deque()
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls):
        return cls(
            per_ip_minute=int(os.getenv("ASK_PER_IP_PER_MINUTE", "5")),
            per_ip_day=int(os.getenv("ASK_PER_IP_PER_DAY", "30")),
            global_day=int(os.getenv("ASK_GLOBAL_PER_DAY", "100")),
        )

    def check(self, ip):
        """Return None if allowed (and record it), else the name of the limit hit."""
        now = self._clock()
        cutoff = now - _DAY
        with self._lock:
            while self._all and self._all[0] <= cutoff:
                self._all.popleft()
            hits = self._by_ip.get(ip, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()

            if len(self._all) >= self.global_day:
                return "global-per-day"
            if len(hits) >= self.per_ip_day:
                return "per-ip-per-day"
            if sum(1 for t in hits if t > now - _MINUTE) >= self.per_ip_minute:
                return "per-ip-per-minute"

            hits.append(now)
            self._by_ip[ip] = hits
            self._all.append(now)
            if len(self._by_ip) > 5000:  # drop visitors with nothing in the last day
                self._by_ip = {k: v for k, v in self._by_ip.items() if v and v[-1] > cutoff}
            return None


def client_ip(request):
    """Render sits behind a proxy: the visitor is the first X-Forwarded-For entry."""
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.remote_addr or "unknown"
