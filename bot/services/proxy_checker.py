"""SOCKS5 liveness check using aiohttp-socks."""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import quote

import aiohttp
from aiohttp_socks import ProxyConnector

logger = logging.getLogger(__name__)


class ProxyChecker:
    def __init__(self, enabled: bool, test_url: str, timeout: int = 10) -> None:
        self.enabled = enabled
        self.test_url = test_url
        self.timeout = timeout

    async def check(self, proxy: dict) -> bool:
        """True if we can make an HTTP request through the SOCKS5 proxy within `timeout`."""
        if not self.enabled:
            return True
        url = (
            f"socks5://{quote(str(proxy['username']), safe='')}:"
            f"{quote(str(proxy['password']), safe='')}@{proxy['host']}:{proxy['port']}"
        )
        try:
            connector = ProxyConnector.from_url(url, rdns=True)
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async with session.get(self.test_url) as resp:
                    await resp.read()
                    ok = resp.status < 500
                    if not ok:
                        logger.info("Proxy %s:%s returned HTTP %s", proxy["host"], proxy["port"], resp.status)
                    return ok
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError, ValueError) as exc:
            logger.info("Proxy %s:%s failed check: %r", proxy["host"], proxy["port"], exc)
            return False
        except Exception as exc:  # aiohttp-socks raises its own ProxyError family
            logger.info("Proxy %s:%s failed check: %r", proxy["host"], proxy["port"], exc)
            return False
