"""Bounded exact-key cache. Business writes and live order reads bypass it."""

from collections import OrderedDict
from copy import deepcopy
import threading
from time import monotonic


class TTLCache:
    def __init__(self, size, ttl):
        if not 0 <= size <= 10000 or not 0 <= ttl <= 3600:
            raise ValueError("缓存容量或有效期超出范围")
        self.size, self.ttl = size, ttl
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def get(self, key):
        with self.lock:
            record = self.entries.pop(key, None)
            if record is None:
                return False, None
            expires, value = record
            if monotonic() >= expires:
                return False, None
            self.entries[key] = record
            return True, deepcopy(value)

    def put(self, key, value):
        if not self.size or not self.ttl:
            return
        with self.lock:
            self.entries.pop(key, None)
            self.entries[key] = (monotonic() + self.ttl, deepcopy(value))
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
