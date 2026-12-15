from datetime import date, timedelta

import pytest

import oncall_config as cfg


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


def _week(start, name, uid):
    return {"week_start": start, "name": name, "slack_user_id": uid}


@pytest.fixture
def worker(monkeypatch):
    """Points the config at a fake Worker; returns the list of requests made."""
    monkeypatch.setenv("ONCALL_API_URL", "https://oncall.example.workers.dev/")
    monkeypatch.setenv("ONCALL_API_TOKEN", "api-token")
    calls = []
    responses = {}

    def fake_get(url, headers, params, timeout):
        calls.append({"url": url, "headers": headers, "params": params})
        return responses["next"]

    monkeypatch.setattr(cfg.requests, "get", fake_get)
    return calls, responses


def test_get_week_start_is_monday():
    assert cfg.get_week_start(date(2026, 12, 14)) == date(2026, 12, 14)  # Monday
    assert cfg.get_week_start(date(2026, 12, 17)) == date(2026, 12, 14)  # Thursday
    assert cfg.get_week_start(date(2026, 12, 20)) == date(2026, 12, 14)  # Sunday
    assert cfg.get_week_start(date(2026, 12, 21)) == date(2026, 12, 21)


def test_get_week_range_spans_monday_to_sunday():
    monday, sunday = cfg.get_week_range(date(2026, 12, 16))
    assert (monday, sunday) == (date(2026, 12, 14), date(2026, 12, 20))


def test_get_current_and_next_asks_the_worker_for_two_weeks(worker):
    calls, responses = worker
    responses["next"] = FakeResponse({"weeks": [
        _week("2026-12-14", "Ahmad Abdel Sater", "U0ACRNBP04R"),
        _week("2026-12-21", "Ralph Rizk", "U0A9K9QTY2X"),
    ]})

    current, nxt = cfg.get_current_and_next(date(2026, 12, 16))

    assert current == {"name": "Ahmad Abdel Sater", "slack_user_id": "U0ACRNBP04R"}
    assert nxt == {"name": "Ralph Rizk", "slack_user_id": "U0A9K9QTY2X"}
    assert calls == [{
        "url": "https://oncall.example.workers.dev/api/schedule",
        "headers": {"Authorization": "Bearer api-token"},
        "params": {"from": "2026-12-14", "weeks": 2},
    }]


def test_get_person_for_week(worker):
    calls, responses = worker
    responses["next"] = FakeResponse({"weeks": [_week("2026-12-21", "Hussein Yassine", "U09G7RFKQDN")]})
    assert cfg.get_person_for_week(date(2026, 12, 21))["name"] == "Hussein Yassine"
    assert calls[0]["params"] == {"from": "2026-12-21", "weeks": 1}


def test_worker_error_raises_rather_than_guessing(worker):
    _, responses = worker
    responses["next"] = FakeResponse({"error": "unauthorized"}, status_code=401)
    with pytest.raises(RuntimeError, match="HTTP 401"):
        cfg.get_person_for_week(date(2026, 12, 21))


def test_week_with_nobody_on_call_raises(worker):
    _, responses = worker
    responses["next"] = FakeResponse({"weeks": [
        {"week_start": "2026-12-21", "name": None, "slack_user_id": None},
    ]})
    with pytest.raises(RuntimeError, match="Nobody is on call"):
        cfg.get_person_for_week(date(2026, 12, 21))


def test_missing_configuration_raises(monkeypatch):
    monkeypatch.delenv("ONCALL_API_URL", raising=False)
    monkeypatch.delenv("ONCALL_API_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="ONCALL_API_URL"):
        cfg.get_person_for_week(date(2026, 12, 21))
