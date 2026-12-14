from __future__ import annotations

import json
import logging
from os import getenv
from typing import Any

from redis import asyncio as aioredis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS_TTL_SECONDS = 300
DEFAULT_RATE_LIMIT_MAX_REQUESTS = 20
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60

# Atomic fixed-window counter: avoids permanent keys if a client crashes between INCR and EXPIRE,
# and self-heals any existing key whose TTL was lost (ttl < 0).
_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
local window = tonumber(ARGV[1])
if current == 1 or ttl < 0 then
    redis.call('EXPIRE', KEYS[1], window)
    ttl = window
end
return {current, ttl}
"""


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class RedisCache:
    """Lightweight async Redis Cache-Aside + fixed-window rate limiter with fail-open degradation."""

    def __init__(
        self,
        client: aioredis.Redis | None,
        *,
        settings_ttl_seconds: int = DEFAULT_SETTINGS_TTL_SECONDS,
        rate_limit_max: int = DEFAULT_RATE_LIMIT_MAX_REQUESTS,
        rate_limit_window_seconds: int = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    ) -> None:
        self._client = client
        self._settings_ttl = max(1, int(settings_ttl_seconds))
        self._rate_limit_max = max(1, int(rate_limit_max))
        self._rate_limit_window = max(1, int(rate_limit_window_seconds))

    @classmethod
    def from_env(cls) -> RedisCache:
        url = getenv("BUSSINESS_AGENT_REDIS_URL", "").strip()
        client: aioredis.Redis | None = None
        if url:
            client = aioredis.from_url(
                url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
        return cls(
            client,
            settings_ttl_seconds=_env_int("BUSSINESS_AGENT_REDIS_SETTINGS_TTL_SECONDS", DEFAULT_SETTINGS_TTL_SECONDS),
            rate_limit_max=_env_int("BUSSINESS_AGENT_INBOUND_RATE_LIMIT", DEFAULT_RATE_LIMIT_MAX_REQUESTS),
            rate_limit_window_seconds=_env_int(
                "BUSSINESS_AGENT_INBOUND_RATE_WINDOW_SECONDS", DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
            ),
        )

    @staticmethod
    def desk_settings_key(shop_id: str) -> str:
        return f"ba:shop:desk_settings:{shop_id}"

    @staticmethod
    def inbound_rate_limit_key(shop_id: str, customer_id: str) -> str:
        return f"ba:rl:inbound:{shop_id}:{customer_id}"

    async def get_desk_settings(self, shop_id: str) -> dict[str, Any] | None:
        if self._client is None:
            return None
        try:
            raw = await self._client.get(self.desk_settings_key(shop_id))
            if not raw:
                return None
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except (RedisError, OSError, TimeoutError, ValueError) as exc:
            logger.warning("Redis get_desk_settings degraded to PostgreSQL: %s", type(exc).__name__)
            return None

    async def set_desk_settings(self, shop_id: str, settings: dict[str, Any]) -> None:
        if self._client is None:
            return
        try:
            payload = json.dumps(settings, ensure_ascii=False)
            await self._client.set(self.desk_settings_key(shop_id), payload, ex=self._settings_ttl)
        except (RedisError, OSError, TimeoutError, TypeError) as exc:
            logger.warning("Redis set_desk_settings skipped: %s", type(exc).__name__)

    async def invalidate_desk_settings(self, shop_id: str) -> None:
        if self._client is None:
            return
        try:
            await self._client.delete(self.desk_settings_key(shop_id))
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis invalidate_desk_settings skipped: %s", type(exc).__name__)

    async def check_inbound_rate_limit(self, shop_id: str, customer_id: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) using an atomic Lua script. Fail-open on Redis errors."""
        if self._client is None:
            return True, 0
        key = self.inbound_rate_limit_key(shop_id, customer_id)
        try:
            result = await self._client.eval(_RATE_LIMIT_LUA, 1, key, self._rate_limit_window)
            count = int(result[0])
            ttl = int(result[1])
            if count > self._rate_limit_max:
                retry_after = ttl if ttl > 0 else self._rate_limit_window
                return False, retry_after
            return True, 0
        except (RedisError, OSError, TimeoutError, ValueError, TypeError, IndexError) as exc:
            logger.warning("Redis rate_limit degraded (fail-open): %s", type(exc).__name__)
            return True, 0

    async def aclose(self) -> None:
        if self._client is None:
            return
        try:
            await self._client.aclose()
        except Exception:
            pass
