"""Faux Redis en mémoire, avec une horloge réglable, pour tester le cache et la limitation de débit sans serveur."""


class FakeRedis:
    def __init__(self, now=1_000_000.0):
        self.now = now
        self.data = {}      # clé -> (valeur, instant d'expiration ou None)
        self.calls = []     # (opération, clé)
        self.fail = None    # exception à lever à chaque appel (panne simulée)

    def _check(self, operation, key):
        self.calls.append((operation, key))
        if self.fail:
            raise self.fail
        entry = self.data.get(key)
        if entry and entry[1] is not None and entry[1] <= self.now:
            del self.data[key]

    def get(self, key):
        self._check("get", key)
        entry = self.data.get(key)
        return None if entry is None else entry[0]

    def set(self, key, value, ex=None):
        self._check("set", key)
        self.data[key] = (value.encode("utf-8") if isinstance(value, str) else value, None if ex is None else self.now + ex)
        return True

    def incr(self, key):
        self._check("incr", key)
        entry = self.data.get(key)
        value = (int(entry[0]) if entry else 0) + 1
        self.data[key] = (str(value).encode(), entry[1] if entry else None)
        return value

    def expire(self, key, seconds):
        self._check("expire", key)
        if key in self.data:
            self.data[key] = (self.data[key][0], self.now + seconds)
        return True

    def ttl(self, key):
        entry = self.data.get(key)
        return -2 if entry is None else (-1 if entry[1] is None else int(entry[1] - self.now))

    def pipeline(self):
        return _Pipeline(self)

    def keys_with(self, prefix):
        return [key for key in self.data if key.startswith(prefix)]


class _Pipeline:
    def __init__(self, redis):
        self._redis, self._queue = redis, []

    def incr(self, key):
        self._queue.append(("incr", key))
        return self

    def expire(self, key, seconds):
        self._queue.append(("expire", key, seconds))
        return self

    def execute(self):
        results = []
        for operation, *arguments in self._queue:
            results.append(getattr(self._redis, operation)(*arguments))
        self._queue = []
        return results
