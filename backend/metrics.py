"""Request and vision-call counters, served at /metrics in the Prometheus text format.

Labels hold the route pattern, never the path or query: a path carries memory ids and a search
query says what the owner is looking for. Counters live in memory and restart from zero with the
process, which is what Prometheus expects of a counter.
"""
from __future__ import annotations

import threading

# Search answers in tens of milliseconds, a vision call in seconds; both have to be readable.
BUCKETS_S = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


class Timings:
    """A duration histogram for each label set."""

    def __init__(self, name: str, about: str, labels: tuple[str, ...]) -> None:
        self.name, self.about, self.labels = name, about, labels
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, ...], tuple[list[int], list[float]]] = {}

    def observe(self, seconds: float, *values: str) -> None:
        if len(values) != len(self.labels):
            raise ValueError(f"{self.name} needs the labels {self.labels}, got {values}")
        with self._lock:
            counts, total = self._rows.setdefault(values, ([0] * (len(BUCKETS_S) + 1), [0.0]))
            counts[sum(seconds > edge for edge in BUCKETS_S)] += 1
            total[0] += seconds

    def lines(self) -> list[str]:
        out = [f"# HELP {self.name} {self.about}", f"# TYPE {self.name} histogram"]
        with self._lock:
            for values, (counts, total) in sorted(self._rows.items()):
                pairs = ",".join(f'{k}="{v}"' for k, v in zip(self.labels, values))
                seen = 0
                for edge, count in zip((*map(str, BUCKETS_S), "+Inf"), counts):
                    seen += count
                    out.append(f'{self.name}_bucket{{{pairs},le="{edge}"}} {seen}')
                out.append(f"{self.name}_sum{{{pairs}}} {total[0]:.6f}")
                out.append(f"{self.name}_count{{{pairs}}} {seen}")
        return out


http = Timings("recall_http_request_seconds", "Time to answer an HTTP request.", ("method", "route", "status"))
vision = Timings("recall_vision_call_seconds", "Time of a Gemini vision call.", ("outcome",))


def render() -> str:
    return "\n".join([*http.lines(), *vision.lines()]) + "\n"
