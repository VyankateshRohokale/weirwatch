"""A small HTTP server that can misbehave on request."""

import asyncio
import random
from collections.abc import Coroutine
from dataclasses import dataclass, field


@dataclass
class Server:
    service_time: float  # seconds of simulated work per request
    slots: int  # requests worked on at once; others wait
    delay: float = 0
    error_rate: float = 0
    health_ok: bool = True
    port: int = 0
    _writers: set[asyncio.StreamWriter] = field(default_factory=set)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    async def start(self) -> None:
        self._free = asyncio.Semaphore(self.slots)
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def kill(self) -> None:
        """Stop at once and drop all connections."""
        self._server.close()
        for writer in self._writers:
            writer.transport.abort()
        for task in self._tasks:
            task.cancel()

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._serve(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while True:  # one connection carries many requests
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
                path = head.split(" ", 2)[1]
                for line in head.split("\r\n")[1:]:
                    name, _, value = line.partition(":")
                    if name.lower() == "content-length":
                        await reader.readexactly(int(value))
                status, body = await self._unless_gone(reader, self._answer(path))
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode()
                )
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.CancelledError):
            pass  # the other side went away, or this server was killed
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _unless_gone(
        self, reader: asyncio.StreamReader, answer: Coroutine[None, None, tuple[str, str]]
    ) -> tuple[str, str]:
        """Stop working if the other side hangs up. Otherwise abandoned work piles up."""
        work = asyncio.create_task(answer)
        gone = asyncio.create_task(reader.read(1))  # nothing arrives while it waits for us
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                raise ConnectionResetError
            return work.result()
        finally:
            work.cancel()
            gone.cancel()
            await asyncio.gather(work, gone, return_exceptions=True)

    async def _answer(self, path: str) -> tuple[str, str]:
        if path == "/healthz":
            return ("200 OK", "") if self.health_ok else ("503 Service Unavailable", "")
        async with self._free:
            await asyncio.sleep(self.service_time + self.delay)
        if random.random() < self.error_rate:
            return "500 Internal Server Error", "internal server error"
        if path.startswith("/old/"):
            return "404 Not Found", "not found"
        return "200 OK", "ok"
