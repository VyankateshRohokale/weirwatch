"""Records the incidents: uv run python -m lab.run --loadweir PATH (in evals/)."""

import argparse
import asyncio
import json
import random
import resource
import socket
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from lab import traffic, truth
from lab.plan import MIN_SERVERS, SERVICE_TIME, SLOTS, UP_IN_FLIGHT, WINDOW, Plan, incidents, make
from lab.server import Server
from weirwatch.incident import Incident, save
from weirwatch.recorder import Source, read_metrics, record

WARM_UP = 5  # seconds of traffic before the window
MAX_ATTEMPTS = 10
MAX_STALL = 0.25  # seconds


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def config(plan: Plan, ports: list[int], servers: list[Server], folder: Path) -> dict[str, Any]:
    """Loadweir's config. Nothing in it differs by fault except what the fault is about."""
    result: dict[str, Any] = {
        "listen": f"127.0.0.1:{ports[0]}",
        "admin": {"listen": f"127.0.0.1:{ports[1]}"},
        "algorithm": plan.algorithm,
        "health": {"interval": "1s", "timeout": "500ms"},
    }
    if plan.setup == "fixed":
        result["backends"] = [
            {"id": f"s{i + 1}", "url": f"http://127.0.0.1:{server.port}", "weight": weight}
            for i, (server, weight) in enumerate(zip(servers, plan.weights, strict=True))
        ]
        return result
    return result | {
        "provision": {
            "kind": "in_process",
            "count": plan.servers,
            "service_time": f"{SERVICE_TIME * 1000:.0f}ms",
            "max_concurrent": SLOTS,
        },
        "autoscale": {
            "enabled": True,
            "min": MIN_SERVERS,
            "max": plan.max_servers,
            "up_in_flight": UP_IN_FLIGHT,
            "down_in_flight": 1.2,
            "up_p95": "400ms",
            "down_p95": "200ms",
            "down_cooldown": "60s",
        },
        # The recorder leaves this block out.
        "faults": {"listen": f"127.0.0.1:{ports[2]}", "record": str(folder / "faults.jsonl")},
    }


def inject(port: int, fault: dict[str, Any]) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/faults", json.dumps(fault).encode(), method="POST"
    )
    with urllib.request.urlopen(request, timeout=5):
        pass


async def cause(plan: Plan, servers: list[Server], fault_port: int) -> None:
    """Start the fault. For flapping, continue until canceled."""
    if plan.target is None or plan.fault == "bad_weights":
        return  # the traffic or the config is the fault
    if plan.setup == "scaled":
        fault: dict[str, Any] = {"server_id": plan.target}
        if plan.fault == "server_killed":
            fault["kill"] = True
        else:
            fault |= {"delay_ms": round(plan.delay * 1000), "error_rate": plan.error_rate}
        await asyncio.to_thread(inject, fault_port, fault)
        return
    server = servers[int(plan.target[1:]) - 1]
    if plan.fault == "server_killed":
        server.kill()
    server.delay, server.error_rate = plan.delay, plan.error_rate
    while plan.fault == "flapping_health":
        server.health_ok = not server.health_ok
        await asyncio.sleep(plan.flap_up if server.health_ok else plan.flap_down)


class StallMeter:
    """Measures the longest time in which this program could not run."""

    longest = 0.0

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            due = loop.time() + 0.02
            await asyncio.sleep(0.02)
            self.longest = max(self.longest, loop.time() - due)


@dataclass(frozen=True)
class Recording:
    incident: Incident
    injected: float  # when the fault started, in seconds from the start of the window
    longest_stall: float


async def perform(plan: Plan, loadweir: Path, folder: Path) -> Recording:
    """Run Loadweir, traffic and fault, and record it."""
    servers = [Server(plan.service_time, count) for count in plan.slots]
    for server in servers:
        await server.start()
    ports = [free_port() for _ in range(3)]
    config_path, log_path = folder / "loadweir.yaml", folder / "loadweir.log"
    config_path.write_text(yaml.safe_dump(config(plan, ports, servers, folder), sort_keys=False))
    metrics_url = f"http://127.0.0.1:{ports[1]}/metrics"

    with log_path.open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            loadweir, "-config", config_path, stdout=log, cwd=folder
        )
    meter = StallMeter()
    meter_task = asyncio.create_task(meter.run())
    background: list[asyncio.Task[None]] = []
    try:
        for _ in range(100):
            if not (await asyncio.to_thread(read_metrics, metrics_url)).error:
                break
            await asyncio.sleep(0.1)

        loop = asyncio.get_running_loop()
        began = asyncio.Event()
        window_start = float("inf")

        def started() -> None:
            nonlocal window_start
            window_start = loop.time()
            loop.call_soon_threadsafe(began.set)

        def rate() -> float:
            return plan.rate_at(loop.time() - window_start)

        rng = random.Random(f"traffic-{plan.number}-{plan.attempt}")
        background.append(asyncio.create_task(traffic.send(ports[0], rate, plan.missing, rng)))
        await asyncio.sleep(WARM_UP)
        recording = asyncio.create_task(
            asyncio.to_thread(
                record, Source(config_path, log_path, metrics_url), WINDOW, started=started
            )
        )
        await began.wait()
        loop.call_at(window_start + WINDOW, meter_task.cancel)  # reading the log afterwards is slow
        await asyncio.sleep(window_start + plan.start - loop.time())
        injected = loop.time() - window_start
        background.append(asyncio.create_task(cause(plan, servers, ports[2])))
        item = await recording
        for task in background:
            if task.done():
                task.result()  # raises what went wrong, if anything did
        # Bad weights are wrong from the start.
        return Recording(item, 0 if plan.fault == "bad_weights" else injected, meter.longest)
    finally:
        for task in (meter_task, *background):
            task.cancel()
        with suppress(ProcessLookupError):
            process.terminate()
        await process.wait()
        for server in servers:
            server.kill()


def make_incident(number: int, loadweir: Path, out: Path, work: Path, first_attempt: int) -> str:
    """Record one incident, again if needed, and save it and its label."""
    rejected = []
    for attempt in range(first_attempt, first_attempt + MAX_ATTEMPTS):
        plan = make(number, attempt)
        with tempfile.TemporaryDirectory(dir=work) as folder:
            recording = asyncio.run(perform(plan, loadweir, Path(folder)))
        item = recording.incident
        if recording.longest_stall > MAX_STALL:
            rejected.append(
                f"incident {number}, attempt {attempt}, {plan.fault}: "
                f"the test program stalled for {recording.longest_stall:.2f} s"
            )
            continue
        if why := truth.problem(plan, item, recording.injected):
            rejected.append(f"incident {number}, attempt {attempt}, {plan.fault}: {why}")
            continue
        path = save(item, out / "incidents" / plan.split)
        label = {
            "id": item.id,
            "fault": plan.fault,
            "affected_server": plan.target,
            "setup": plan.setup,
            "injected_at": round(recording.injected, 1),
            "attempt": attempt,
            "longest_stall": round(recording.longest_stall, 3),
            "plan": asdict(plan),
        }
        labels = out / "labels" / plan.split
        labels.mkdir(parents=True, exist_ok=True)
        (labels / f"{item.id}.json").write_text(json.dumps(label, indent=1) + "\n")
        return "\n".join(
            [
                *(f"REJECTED {text}" for text in rejected),
                f"{number:2} {plan.split:4} {plan.fault:17} {plan.setup:6} {item.id} "
                f"{len(item.logs):6} lines {path.stat().st_size / 1000:6.0f} kB",
            ]
        )
    raise RuntimeError("\n".join(rejected))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--loadweir", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("."))
    parser.add_argument("--work", type=Path, default=Path("/dev/shm"), help="for logs")
    parser.add_argument("--parallel", type=int, default=6)
    # A trial needs other random values than the real recording, for example from 100 on.
    parser.add_argument("--first-attempt", type=int, default=0)
    parser.add_argument("--only", type=int, nargs="*", help="numbers of incidents")
    args = parser.parse_args()
    # Many slow requests at once need many connections.
    resource.setrlimit(
        resource.RLIMIT_NOFILE, (4096, resource.getrlimit(resource.RLIMIT_NOFILE)[1])
    )

    numbers = args.only if args.only is not None else range(len(incidents()))
    begin, failed = time.monotonic(), 0
    with ProcessPoolExecutor(args.parallel) as pool:
        jobs = [
            pool.submit(
                make_incident, n, args.loadweir.resolve(), args.out, args.work, args.first_attempt
            )
            for n in numbers
        ]
        for job in as_completed(jobs):
            try:
                print(job.result(), flush=True)
            except Exception as err:
                failed += 1
                print(f"FAILED {err!r}", flush=True)
    print(f"{len(jobs) - failed} recorded, {failed} failed, {time.monotonic() - begin:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
