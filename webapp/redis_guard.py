"""Accès à Redis protégé par un disjoncteur : une panne de Redis ne doit jamais ralentir ni casser l'API.

Après un échec, Redis est ignoré pendant `cooldown` secondes (chaque requête ne paie pas le délai d'attente),
puis réessayé. Le cache et la limitation de débit sont alors simplement suspendus.
"""
import logging
import time

logger = logging.getLogger("logops.redis")


class RedisGuard:
    def __init__(self, client, cooldown=10.0, clock=time.monotonic):
        self._client = client
        self._cooldown = cooldown
        self._clock = clock
        self._down_until = 0.0

    def run(self, operation):
        """Exécute `operation(client)`. Renvoie (True, résultat), ou (False, None) si Redis est indisponible."""
        if self._clock() < self._down_until:
            return False, None
        try:
            return True, operation(self._client)
        except Exception as exc:
            self._down_until = self._clock() + self._cooldown
            logger.warning("Redis indisponible (%s) : cache et limitation de débit suspendus %d s",
                           type(exc).__name__, self._cooldown)
            return False, None
