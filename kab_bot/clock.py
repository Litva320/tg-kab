"""UTC anchored to Telegram HTTPS time; wall-clock changes cannot age alerts."""
from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

UTC = timezone.utc


# macOS monotonic() pauses during sleep. Continuous time keeps queue expiry
# correct when the laptop wakes, even before the next HTTPS time check.
if sys.platform == 'darwin':
    class _Timebase(ctypes.Structure):
        _fields_ = [('numer', ctypes.c_uint32), ('denom', ctypes.c_uint32)]
    _lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    _lib.mach_continuous_time.restype = ctypes.c_uint64
    _base = _Timebase()
    _lib.mach_timebase_info(ctypes.byref(_base))
    def elapsed_time():
        return _lib.mach_continuous_time() * _base.numer / _base.denom / 1_000_000_000
else:
    elapsed_time = time.monotonic


class ReliableClock:
    def __init__(self):
        self.anchor = None
        self.monotonic_at = None
        self.synced_at = None
        self.host_offset_seconds = None

    def now(self):
        if self.anchor is None:
            return datetime.now(UTC)
        return self.anchor + timedelta(seconds=elapsed_time() - self.monotonic_at)

    def sync(self):
        request = urllib.request.Request('https://api.telegram.org', method='HEAD',
                                         headers={'Cache-Control': 'no-cache'})
        started = elapsed_time()
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            value = response.headers.get('Date')
            age = int(response.headers.get('Age', '0'))
        finished = elapsed_time()
        if not value or age or finished - started > 5:
            raise RuntimeError('UnreliableTimeResponse')
        anchor = parsedate_to_datetime(value).astimezone(UTC)
        anchor += timedelta(seconds=(finished - started) / 2)
        self.host_offset_seconds = (anchor - datetime.now(UTC)).total_seconds()
        self.anchor, self.monotonic_at = anchor, finished
        self.synced_at = anchor

    async def synchronize(self):
        await asyncio.to_thread(self.sync)


clock = ReliableClock()


def utc_now():
    return clock.now()


class KyivFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        value = utc_now().astimezone(ZoneInfo('Europe/Kyiv'))
        return value.strftime(datefmt) if datefmt else value.isoformat(sep=' ', timespec='milliseconds')
