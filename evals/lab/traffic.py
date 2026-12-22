"""Sends requests at a given rate, however slowly they are answered."""

import asyncio
import random
from collections.abc import Callable

TIMEOUT = 4  # seconds until a client gives up
PAGES = ["/", "/products/17", "/products/204", "/search", "/cart", "/api/orders", "/img/logo.png"]


async def send(port: int, rate: Callable[[], float], missing: float, rng: random.Random) -> None:
    """Send rate() requests per second until canceled. The gaps are random, as from many people.

    missing is the share of requests for pages that do not exist.
    """
    loop = asyncio.get_running_loop()
    tasks: set[asyncio.Task[None]] = set()
    due = loop.time()
    try:
        while True:
            due += rng.expovariate(rate())
            await asyncio.sleep(max(0, due - loop.time()))
            path = f"/old/{rng.randrange(100)}" if rng.random() < missing else rng.choice(PAGES)
            method = "POST" if rng.random() < 0.1 else "GET"  # Loadweir never retries a POST
            task = asyncio.create_task(_request(port, method, path))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        for task in tasks:
            task.cancel()


async def _request(port: int, method: str, path: str) -> None:
    body = "Content-Length: 2\r\n\r\n{}" if method == "POST" else "\r\n"
    writer = None
    try:
        async with asyncio.timeout(TIMEOUT):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(
                f"{method} {path} HTTP/1.1\r\nHost: shop\r\nConnection: close\r\n{body}".encode()
            )
            await reader.read()
    except OSError:  # includes the timeout; Loadweir's log shows what happened
        pass
    finally:
        if writer:
            writer.close()
