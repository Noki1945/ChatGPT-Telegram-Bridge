import json
import os
import threading


class Vault:
    """Windows DPAPI, scoped to the current Windows user. Never plaintext fallback."""
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()

    def read(self):
        if not self.path.exists():
            return {}
        import win32crypt
        return json.loads(win32crypt.CryptUnprotectData(self.path.read_bytes(), None, None, None, 0)[1])

    def get(self, key, default=None):
        with self.lock:
            return self.read().get(key, default)

    def set(self, key, value):
        import win32crypt
        with self.lock:
            data = self.read()
            data[key] = value
            raw = json.dumps(data).encode()
            protected = win32crypt.CryptProtectData(raw, 'ChatGPT Telegram Bridge', None, None, None, 0)
            tmp = self.path.with_suffix('.tmp')
            tmp.write_bytes(protected)
            os.replace(tmp, self.path)
