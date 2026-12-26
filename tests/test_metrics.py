"""/metrics must count what happened without saying whose things were looked for, or where."""
import re

import pytest
from fastapi.testclient import TestClient
from google.genai import errors

from backend import memory, metrics, perception
from backend.main import RECALL_TOKEN, app

OWNER = {"X-Recall-Token": RECALL_TOKEN}


@pytest.fixture(autouse=True)
def _empty_counters(monkeypatch):
    monkeypatch.setattr(metrics.http, "_rows", {})
    monkeypatch.setattr(metrics.vision, "_rows", {})


def requests_counted() -> dict[str, int]:
    found = re.findall(r"^recall_http_request_seconds_count\{(.+)\} (\d+)$", metrics.render(), re.M)
    return {labels: int(count) for labels, count in found}


def test_metrics_needs_the_token():
    assert TestClient(app).get("/metrics").status_code == 401


def test_a_request_is_counted_under_its_route_and_status():
    client = TestClient(app, headers=OWNER)
    client.get("/health")
    client.get("/health")
    page = client.get("/metrics")
    assert page.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert 'recall_http_request_seconds_count{method="GET",route="/health",status="200"} 2' in page.text


def test_memory_ids_and_search_words_never_reach_the_page(monkeypatch):
    monkeypatch.setattr(memory, "delete_observation", lambda entry_id: False)  # not the owner's real store
    client = TestClient(app, headers=OWNER)
    client.delete("/memory/a-private-id")
    client.get("/api/search?q=")
    client.get("/api/search?q=&hint=passport-drawer")
    assert requests_counted() == {
        'method="DELETE",route="/memory/{entry_id}",status="404"': 1,
        'method="GET",route="/api/search",status="400"': 2,
    }


def test_strangers_cannot_grow_the_page():
    client = TestClient(app)
    for n in range(20):
        client.request(f"MADEUP{n}", f"/guess/{n}")
    assert requests_counted() == {'method="other",route="unmatched",status="401"': 20}


def test_files_that_were_served_are_not_counted_as_unmatched(tmp_path):
    from starlette.staticfiles import StaticFiles
    from starlette.testclient import TestClient as Client

    from backend.main import RequestMetricsMiddleware

    (tmp_path / "app.js").write_text("1")
    served = RequestMetricsMiddleware(StaticFiles(directory=tmp_path))
    Client(served).get("/app.js")
    assert requests_counted() == {'method="GET",route="static",status="200"': 1}


def test_buckets_are_cumulative_and_an_edge_value_belongs_below_it():
    timings = metrics.Timings("t", "about", ("k",))
    for seconds in (0.01, 0.02, 99.0):
        timings.observe(seconds, "x")
    lines = timings.lines()
    assert 't_bucket{k="x",le="0.01"} 1' in lines
    assert 't_bucket{k="x",le="0.025"} 2' in lines
    assert 't_bucket{k="x",le="30.0"} 2' in lines
    assert 't_bucket{k="x",le="+Inf"} 3' in lines
    assert 't_count{k="x"} 3' in lines
    assert 't_sum{k="x"} 99.030000' in lines


class _Gemini:
    """Stands in for the client: hands back a parsed answer, or raises."""

    def __init__(self, answer):
        self.models, self._answer = self, answer

    def generate_content(self, **_):
        if isinstance(self._answer, Exception):
            raise self._answer
        return type("Response", (), {"parsed": self._answer})


@pytest.mark.parametrize(("answer", "outcome"), [
    (perception.Observation(objects=["keys"], location_label="desk", description="Keys on a desk."), "ok"),
    (errors.ClientError(429, {"error": {"message": "quota"}}), "rate_limited"),
    (errors.ServerError(503, {"error": {"message": "busy"}}), "error"),
    (None, "error"),
])
def test_vision_calls_are_counted_by_outcome(monkeypatch, answer, outcome):
    monkeypatch.setattr(perception, "_client", lambda: _Gemini(answer))
    if outcome == "ok":
        assert perception.analyze_frame(b"jpeg")["location_label"] == "desk"
    else:
        with pytest.raises((errors.APIError, ValueError)):
            perception.analyze_frame(b"jpeg")
    assert f'recall_vision_call_seconds_count{{outcome="{outcome}"}} 1' in metrics.render()
