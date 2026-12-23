"""
/ask rate limiting (2026-12-23, after a $146 OpenAI credit drain).
A blocked request must never reach answer_question(), so it costs nothing.
"""
import os

import pytest

os.environ.setdefault("SUPABASE_URL", "https://test.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-key")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")

import app as app_module
from rate_limit import AskLimiter


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def test_per_ip_minute_limit_then_recovers():
    clock = Clock()
    lim = AskLimiter(per_ip_minute=2, per_ip_day=100, global_day=100, clock=clock)
    assert lim.check("1.1.1.1") is None
    assert lim.check("1.1.1.1") is None
    assert lim.check("1.1.1.1") == "per-ip-per-minute"
    assert lim.check("2.2.2.2") is None  # other visitors unaffected
    clock.now += 61
    assert lim.check("1.1.1.1") is None


def test_per_ip_day_limit():
    clock = Clock()
    lim = AskLimiter(per_ip_minute=100, per_ip_day=3, global_day=100, clock=clock)
    for _ in range(3):
        assert lim.check("1.1.1.1") is None
        clock.now += 120
    assert lim.check("1.1.1.1") == "per-ip-per-day"
    clock.now += 86400
    assert lim.check("1.1.1.1") is None


def test_global_day_cap_stops_rotating_ips():
    clock = Clock()
    lim = AskLimiter(per_ip_minute=100, per_ip_day=100, global_day=3, clock=clock)
    for i in range(3):
        assert lim.check(f"10.0.0.{i}") is None
    assert lim.check("10.0.0.99") == "global-per-day"


def test_blocked_requests_are_not_counted():
    clock = Clock()
    lim = AskLimiter(per_ip_minute=1, per_ip_day=100, global_day=2, clock=clock)
    assert lim.check("1.1.1.1") is None
    for _ in range(10):
        assert lim.check("1.1.1.1") == "per-ip-per-minute"
    assert lim.check("2.2.2.2") is None  # retries above did not use up the global cap


@pytest.fixture
def client(monkeypatch):
    calls = []

    def fake_answer(**kwargs):
        calls.append(kwargs)
        return "ok"

    monkeypatch.setattr(app_module, "answer_question", fake_answer)
    monkeypatch.setattr(app_module, "_log_resident_question", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(app_module, "_ask_limiter",
                        AskLimiter(per_ip_minute=2, per_ip_day=100, global_day=100))
    app_module.app.config["TESTING"] = True
    c = app_module.app.test_client()
    c.calls = calls
    return c


def test_ask_returns_429_without_calling_openai(client):
    headers = {"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}
    for _ in range(2):
        assert client.post("/ask", json={"question": "fence?"}, headers=headers).status_code == 200
    r = client.post("/ask", json={"question": "fence?"}, headers=headers)
    assert r.status_code == 429
    assert "try again" in r.get_data(as_text=True)
    assert len(client.calls) == 2


def test_ask_json_format_gets_json_error(client):
    headers = {"X-Forwarded-For": "203.0.113.8"}
    for _ in range(2):
        client.post("/ask", json={"question": "q", "output_format": "json"}, headers=headers)
    r = client.post("/ask", json={"question": "q", "output_format": "json"}, headers=headers)
    assert r.status_code == 429
    assert "try again" in r.get_json()["error"]
