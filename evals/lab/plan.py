"""Decides what happens in each of the 72 incidents. No I/O, so it is easy to test."""

import random
from dataclasses import dataclass
from typing import Any, Literal

SEED = 20261222
WINDOW = 45  # seconds

Setup = Literal["fixed", "scaled"]
Split = Literal["dev", "test"]

# Which setup each incident uses: development first, then test.
SETUPS: dict[str, tuple[list[Setup], list[Setup]]] = {
    "server_killed": (
        ["fixed", "scaled", "scaled"],
        ["fixed", "fixed", "fixed", "scaled", "scaled"],
    ),
    "slow_server": (["fixed", "fixed", "scaled"], ["fixed", "fixed", "scaled", "scaled", "scaled"]),
    "http_500s": (["fixed", "scaled", "scaled"], ["fixed", "fixed", "fixed", "scaled", "scaled"]),
    "flapping_health": (["fixed"] * 3, ["fixed"] * 5),
    "bad_weights": (["fixed"] * 3, ["fixed"] * 5),
    "traffic_spike": (["scaled"] * 3, ["scaled"] * 5),
    "autoscaler_at_max": (["scaled"] * 3, ["scaled"] * 5),
    "healthy": (
        ["fixed", "fixed", "fixed", "scaled", "scaled", "scaled"],
        [
            "fixed",
            "scaled",
            "fixed",
            "scaled",
            "fixed",
            "scaled",
            "fixed",
            "scaled",
            "fixed",
            "scaled",
        ],
    ),
}

# The scaled setup. One server can handle SLOTS / SERVICE_TIME = 40 requests per second.
SERVICE_TIME = 0.1
SLOTS = 4
UP_IN_FLIGHT = 3
MIN_SERVERS = 2


@dataclass(frozen=True)
class Plan:
    number: int
    attempt: int
    split: Split
    fault: str
    setup: Setup
    rate: float  # requests per second at first
    later_rate: float  # after the fault started
    ramp: float  # seconds between the two
    start: float  # when the fault starts, in seconds from the start of the window
    missing: float  # share of requests for missing pages
    target: str | None  # the affected server
    delay: float = 0
    error_rate: float = 0
    flap_down: float = 0  # seconds with failing, then with passing health checks
    flap_up: float = 0
    # Fixed setup, per server
    service_time: float = SERVICE_TIME
    slots: tuple[int, ...] = ()
    weights: tuple[int, ...] = ()
    # Scaled setup
    algorithm: str = "weighted_round_robin"
    servers: int = 3
    max_servers: int = 3

    def rate_at(self, second: float) -> float:
        done = min(1, max(0, (second - self.start) / self.ramp))
        return self.rate + (self.later_rate - self.rate) * done


def incidents() -> list[tuple[int, Split, str, Setup]]:
    """All incidents in the order of recording. It is random, so time says nothing."""
    result: list[tuple[Split, str, Setup]] = []
    for fault, (dev, test) in SETUPS.items():
        result += [("dev", fault, setup) for setup in dev]
        result += [("test", fault, setup) for setup in test]
    random.Random(SEED).shuffle(result)
    return [(number, *item) for number, item in enumerate(result)]


def make(number: int, attempt: int) -> Plan:
    _, split, fault, setup = incidents()[number]
    rng = random.Random(f"{SEED}-{number}-{attempt}")
    common: dict[str, Any] = {
        "number": number,
        "attempt": attempt,
        "split": split,
        "fault": fault,
        "setup": setup,
        "start": round(rng.uniform(8, 18), 1),
        "ramp": round(rng.uniform(0.5, 6), 1),
        "missing": rng.choice([0, 0.02, 0.05]) if setup == "fixed" else 0,
        **_symptoms(fault, rng),
    }
    growth = rng.uniform(1, 1.5)
    return (_fixed if setup == "fixed" else _scaled)(fault, growth, common, rng)


def _symptoms(fault: str, rng: random.Random) -> dict[str, float]:
    if fault == "slow_server":
        return {"delay": rng.uniform(4, 19)}  # times the service time, added to it
    if fault == "http_500s":
        return {"error_rate": round(rng.uniform(0.2, 0.9), 2)}
    if fault == "flapping_health":
        return {"flap_down": round(rng.uniform(4, 5.5), 1), "flap_up": round(rng.uniform(3, 5), 1)}
    return {}


def _fixed(fault: str, growth: float, common: dict[str, Any], rng: random.Random) -> Plan:
    service_time = rng.choice([0.03, 0.05, 0.08])
    sizes = rng.choice([[4, 2, 1], [3, 2, 1], [5, 3, 1], [4, 3, 1]])
    rng.shuffle(sizes)
    weights = list(sizes)
    slots = [2 * size for size in sizes]
    capacity = sum(slots) / service_time
    rate = capacity * rng.uniform(0.3, 0.45)
    target = None
    if fault == "bad_weights":
        small, big = sizes.index(min(sizes)), sizes.index(max(sizes))
        weights[small], weights[big] = weights[big], weights[small]
        target = f"s{small + 1}"
        # Enough to give the small server 1.1 to 1.6 times what it can handle.
        share = weights[small] / sum(weights)
        rate = rng.uniform(1.1, 1.6) * slots[small] / service_time / share
        growth = 1
    elif fault != "healthy":
        target = f"s{rng.randrange(3) + 1}"
    return Plan(
        **{**common, "delay": round(common.get("delay", 0) * service_time, 3)},
        rate=round(rate, 1),
        later_rate=round(rate * growth, 1),
        target=target,
        service_time=service_time,
        slots=tuple(slots),
        weights=tuple(weights),
    )


def _scaled(fault: str, growth: float, common: dict[str, Any], rng: random.Random) -> Plan:
    per_server = SLOTS / SERVICE_TIME
    max_servers = rng.randint(3, 7)
    servers = MIN_SERVERS
    if fault == "healthy" and rng.random() < 0.4:
        servers = max_servers = 3  # at the maximum, but with little to do
    rate = MIN_SERVERS * per_server * rng.uniform(0.3, 0.45)
    later = rate * growth
    if fault == "traffic_spike":
        later = rate * rng.uniform(3, 4)
        needed = int(later * SERVICE_TIME / UP_IN_FLIGHT) + 1
        max_servers = rng.randint(max(needed + 1, 4), 7)
    elif fault == "autoscaler_at_max":
        max_servers = rng.randint(3, 5)
        later = max_servers * per_server * rng.uniform(1.1, 1.4)
    needs_target = fault in ("server_killed", "slow_server", "http_500s")
    return Plan(
        **{**common, "delay": round(common.get("delay", 0) * SERVICE_TIME, 3)},
        rate=round(rate, 1),
        later_rate=round(later, 1),
        target=f"s{rng.randint(1, servers)}" if needs_target else None,
        algorithm=rng.choice(["least_connections", "round_robin"]),
        servers=servers,
        max_servers=max_servers,
    )
