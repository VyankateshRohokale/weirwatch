import asyncio
import random
from collections import Counter

from lab import traffic
from lab.plan import SERVICE_TIME, SLOTS, UP_IN_FLIGHT, incidents, make
from lab.server import Server

PLANS = [make(number, attempt) for number in range(72) for attempt in range(5)]


def test_the_split_is_as_approved() -> None:
    counts = Counter((split, fault) for _, split, fault, _ in incidents())
    faults = {fault for _, fault in counts} - {"healthy"}
    assert len(faults) == 7
    assert all(counts["dev", f] == 3 and counts["test", f] == 5 for f in faults)
    assert (counts["dev", "healthy"], counts["test", "healthy"]) == (6, 10)


def test_plans_match_the_definitions() -> None:
    for plan in PLANS:
        assert plan == make(plan.number, plan.attempt)
        growth = plan.later_rate / plan.rate
        if plan.fault == "traffic_spike":
            assert growth >= 2.99
            assert plan.later_rate * SERVICE_TIME / UP_IN_FLIGHT < plan.max_servers - 1
        elif plan.fault == "autoscaler_at_max":
            assert plan.later_rate > plan.max_servers * SLOTS / SERVICE_TIME
        else:
            assert growth <= 1.51
        if plan.fault == "slow_server":
            assert 5 <= 1 + plan.delay / plan.service_time <= 20.1
        if plan.setup == "fixed":
            sizes_match = [2 * weight for weight in plan.weights] == list(plan.slots)
            assert sizes_match == (plan.fault != "bad_weights")
        has_target = plan.fault not in ("healthy", "traffic_spike", "autoscaler_at_max")
        assert (plan.target is not None) == has_target


async def _get(server: Server, count: int, path: str = "/") -> list[bytes]:
    """Send count requests over one connection and return the status lines."""
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    result = []
    for _ in range(count):
        writer.write(f"POST {path} HTTP/1.1\r\nContent-Length: 2\r\n\r\n{{}}".encode())
        head = await reader.readuntil(b"\r\n\r\n")
        await reader.readexactly(int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0]))
        result.append(head.split(b"\r\n")[0])
    writer.close()
    return result


def test_server_faults() -> None:
    async def check() -> None:
        server = Server(service_time=0, slots=1)
        await server.start()
        assert await _get(server, 2) == [b"HTTP/1.1 200 OK"] * 2
        assert await _get(server, 1, "/old/1") == [b"HTTP/1.1 404 Not Found"]
        server.error_rate = 1
        server.health_ok = False
        assert await _get(server, 1) == [b"HTTP/1.1 500 Internal Server Error"]
        assert await _get(server, 1, "/healthz") == [b"HTTP/1.1 503 Service Unavailable"]
        server.kill()
        await asyncio.sleep(0)
        try:
            await _get(server, 1)
        except OSError:
            return
        raise AssertionError("a killed server answered")

    asyncio.run(check())


def test_server_drops_abandoned_requests() -> None:
    async def check() -> None:
        server = Server(service_time=0.05, slots=1, delay=30)
        await server.start()
        writers = []
        for _ in range(20):
            _, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(b"GET / HTTP/1.1\r\n\r\n")
            writers.append(writer)
        await asyncio.sleep(0.1)
        for writer in writers:
            writer.close()
        await asyncio.sleep(0.1)
        server.delay = 0
        async with asyncio.timeout(1):
            assert await _get(server, 1) == [b"HTTP/1.1 200 OK"]
        server.kill()

    asyncio.run(check())


def test_traffic_has_the_right_rate_even_if_answers_are_slow() -> None:
    async def check() -> int:
        seen = 0

        async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal seen
            seen += 1
            await reader.read()  # never answers
            writer.close()

        async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            task = asyncio.create_task(traffic.send(port, lambda: 400, 0, random.Random(1)))
            await asyncio.sleep(1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.05)
        return seen

    assert 300 < asyncio.run(check()) < 500
