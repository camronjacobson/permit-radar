"""On-disk cache of raw responses, keyed by request identity.

Reruns are cheap and the county's server is not hit twice for the same thing.
That matters during development, when the export filters get tuned repeatedly
against a fixed 30-day window.

Entries are gzipped and carry a small header recording the request that
produced them, so a cache directory is self-describing months later.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import time


class Cache:
    """Content-addressed response cache.

    Args:
        root: directory to store entries under.
        ttl: seconds before an entry is considered stale. ``None`` means
            entries never expire, which is the right default for permit
            detail pages of already-issued permits.
        enabled: set False to bypass reads and writes entirely.
    """

    def __init__(self, root, ttl=None, enabled=True):
        self.root = os.path.abspath(root)
        self.ttl = ttl
        self.enabled = enabled
        self.hits = 0
        self.misses = 0
        if self.enabled:
            os.makedirs(self.root, exist_ok=True)

    @staticmethod
    def key(method, url, body=None):
        digest = hashlib.sha256()
        digest.update(method.encode())
        digest.update(b"\0")
        digest.update(url.encode())
        digest.update(b"\0")
        if body:
            digest.update(body if isinstance(body, bytes) else body.encode())
        return digest.hexdigest()

    def _path(self, key):
        # Shard by first two chars so directories stay browsable.
        return os.path.join(self.root, key[:2], key + ".json.gz")

    def get(self, key):
        if not self.enabled:
            return None
        path = self._path(key)
        if not os.path.exists(path):
            self.misses += 1
            return None
        if self.ttl is not None and time.time() - os.path.getmtime(path) > self.ttl:
            self.misses += 1
            return None
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            self.misses += 1
            return None
        self.hits += 1
        return payload.get("body", "")

    def put(self, key, text, url=None, method=None, body=None):
        if not self.enabled:
            return
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "url": url,
            "method": method,
            "request_body": body.decode("utf-8", "replace") if isinstance(body, bytes) else body,
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "body": text,
        }
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)

    def delete(self, key):
        """Forget one entry, e.g. a login screen that must not be replayed."""
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass

    def stats(self):
        return {"hits": self.hits, "misses": self.misses, "root": self.root}
