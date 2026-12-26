"""Backend smoke suite - app import + RECALL_TOKEN auth on HTTP routes and /ws.

Offline, no GEMINI_API_KEY needed: perception/memory only touch Gemini/ChromaDB on
first *use*, not on import (see backend/perception.py::_client, backend/memory.py::_col).
"""
import logging
import os

import pytest
from fastapi.testclient import TestClient

from backend import memory, tools
from backend.main import RECALL_TOKEN, app

GOOD_TOKEN = os.environ["RECALL_TOKEN"]
assert RECALL_TOKEN == GOOD_TOKEN  # sanity: module read the same env var conftest set


def test_app_imports():
    assert app.title == "Recall"


def test_health_without_token_is_401():
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


def test_browser_without_token_gets_401_page_not_app():
    client = TestClient(app)
    resp = client.get("/", headers={"Accept": "text/html,application/xhtml+xml"})
    assert resp.status_code == 401
    assert "This instance is private." in resp.text
    assert "recall_token" not in resp.headers.get("set-cookie", "")
    assert GOOD_TOKEN not in resp.text


def test_browser_html_post_without_token_stays_json_401():
    client = TestClient(app)
    resp = client.delete("/memory", headers={"Accept": "text/html"})
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


def test_health_with_wrong_token_is_401():
    client = TestClient(app)
    resp = client.get("/health", headers={"X-Recall-Token": "not-the-token"})
    assert resp.status_code == 401


def test_health_with_header_token_is_200():
    client = TestClient(app)
    resp = client.get("/health", headers={"X-Recall-Token": GOOD_TOKEN})
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_query_token_authenticates_and_sets_cookie_for_later_requests():
    client = TestClient(app)
    first = client.get(f"/health?token={GOOD_TOKEN}")
    assert first.status_code == 200
    assert client.cookies.get("recall_token") == GOOD_TOKEN

    # No token supplied this time - the cookie set above must carry the session.
    second = client.get("/health")
    assert second.status_code == 200


def test_other_api_routes_require_token():
    client = TestClient(app)
    assert client.get("/memory").status_code == 401
    assert client.get("/api/stats").status_code == 401
    assert client.get("/api/search?q=keys").status_code == 401
    assert client.delete("/memory").status_code == 401


def test_ws_without_token_is_rejected():
    client = TestClient(app)
    try:
        with client.websocket_connect("/ws"):
            assert False, "connection should have been rejected before accept()"
    except Exception:
        pass  # WebSocketDisconnect (or equivalent) is expected


def test_ws_with_token_is_accepted():
    client = TestClient(app)
    with client.websocket_connect(f"/ws?token={GOOD_TOKEN}") as ws:
        ws.close()


@pytest.mark.parametrize("sent, status", [
    (f"Bearer {GOOD_TOKEN}", 200),
    (f"Basic {GOOD_TOKEN}", 401),
    ("Bearer t\u00f6ken", 401),
])
def test_bearer_header(sent, status):
    headers = {b"Authorization": sent.encode("latin-1")}
    assert TestClient(app).get("/health", headers=headers).status_code == status


def test_opening_the_page_with_the_token_moves_it_from_the_address_to_the_cookie():
    client = TestClient(app, follow_redirects=False)
    page = client.get(f"/?token={GOOD_TOKEN}&view=map", headers={"Accept": "text/html"})
    assert (page.status_code, page.headers["location"]) == (303, "/?view=map")
    assert client.cookies.get("recall_token") == GOOD_TOKEN


@pytest.mark.parametrize("logger", ["uvicorn.access", "uvicorn.error"])
def test_token_and_search_words_stay_out_of_the_server_log(logger, caplog):
    log = logging.getLogger(logger)
    log.addHandler(caplog.handler)
    try:
        log.warning('%s - "%s %s"', "1.2.3.4:5", "GET", f"/api/search?q=passport&token={GOOD_TOKEN}")
    finally:
        log.removeHandler(caplog.handler)
    assert '1.2.3.4:5 - "GET /api/search"' in caplog.text
    assert "passport" not in caplog.text and GOOD_TOKEN not in caplog.text


@pytest.mark.parametrize("text", ["5", "[]", "null", '"ping"'])
def test_ws_survives_json_that_is_not_an_object(text):
    with TestClient(app).websocket_connect(f"/ws?token={GOOD_TOKEN}") as ws:
        ws.send_text(text)
        assert ws.receive_json() == {"type": "error", "detail": "a message must be a JSON object"}
        ws.send_text("{")
        assert ws.receive_json()["detail"] == "invalid json"


def test_one_right_credential_is_enough_beside_a_wrong_one():
    other = {"Authorization": "Bearer from-a-proxy"}
    assert TestClient(app).get(f"/health?token={GOOD_TOKEN}", headers=other).status_code == 200
    assert TestClient(app, cookies={"recall_token": GOOD_TOKEN}).get("/health?token=old", headers=other).status_code == 200
    assert TestClient(app, cookies={"recall_token": "old"}).get("/health", headers=other).status_code == 401


def test_the_sign_in_form_posts_the_token_and_sets_the_cookie():
    client = TestClient(app, follow_redirects=False)
    assert '<form action="/sign-in" method="post">' in client.get("/", headers={"Accept": "text/html"}).text
    assert client.post("/sign-in", data={"token": "wrong"}).status_code == 401
    assert client.post("/sign-in", data={"token": GOOD_TOKEN + "x" * 5000}).status_code == 401
    assert client.cookies.get("recall_token") is None
    page = client.post("/sign-in", data={"token": GOOD_TOKEN})
    assert (page.status_code, page.headers["location"]) == (303, "/")
    assert client.get("/health").status_code == 200


def test_a_spoken_question_is_not_logged(monkeypatch, caplog):
    monkeypatch.setattr(memory, "recall_for_tool", lambda query, since=None: {"matches": [], "confident": False})
    with caplog.at_level(logging.INFO):
        tools.handle_tool_call("recall_memory", {"query": "where is my passport"})
    assert "no matches in store" in caplog.text
    assert "passport" not in caplog.text
