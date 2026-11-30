"""Alert edge persistence and event-feed contract regressions for issue #389."""
import sqlite3
from unittest.mock import patch

import pytest

import app


@pytest.fixture
def alert_key():
    key = "test:alert-events-389"
    app._clear(key)
    with app.LOCK:
        app.DB.execute("DELETE FROM events WHERE service=?", (key,))
        app.DB.commit()
    yield key
    app._clear(key)
    with app.LOCK:
        app.DB.execute("DELETE FROM events WHERE service=?", (key,))
        app.DB.commit()


def _events_for(key):
    with app.LOCK:
        return app.DB.execute(
            "SELECT ts, service, kind, detail FROM events WHERE service=? ORDER BY ts",
            (key,),
        ).fetchall()


def test_emit_persists_one_readable_event_per_alert_edge(alert_key):
    settings = {**app.SETTING_DEFAULTS}
    with patch("app.dispatch_alert", return_value=[("test", True, "")]) as dispatch:
        app._emit(settings, alert_key, "critical", "GPU telemetry lost", "NVML stopped responding")
        app._emit(settings, alert_key, "critical", "GPU telemetry lost", "NVML stopped responding")

    rows = _events_for(alert_key)
    assert len(rows) == 1
    assert rows[0][1:] == (
        alert_key,
        "alert:critical",
        "GPU telemetry lost: NVML stopped responding",
    )
    dispatch.assert_called_once()

    app._clear(alert_key)
    # events has a unique (ts, service, kind) index; model a later occurrence
    # rather than two transitions inside the same integer-second bucket.
    with patch("app.time.time", return_value=rows[0][0] + 1), \
         patch("app.dispatch_alert", return_value=[("test", True, "")]):
        app._emit(settings, alert_key, "critical", "GPU telemetry lost", "NVML stopped responding")
    assert len(_events_for(alert_key)) == 2


def test_event_persistence_failure_does_not_block_notification(alert_key):
    settings = {**app.SETTING_DEFAULTS}
    with patch("backend.db.repos.system.insert_event", side_effect=sqlite3.OperationalError("disk full")), \
         patch("app.dispatch_alert", return_value=[("test", True, "")]) as dispatch:
        app._emit(settings, alert_key, "critical", "Host unreachable", "probe timed out")
    dispatch.assert_called_once()


def test_api_data_exposes_persisted_alert_events(alert_key):
    settings = {**app.SETTING_DEFAULTS}
    with patch("app.dispatch_alert", return_value=[("test", True, "")]):
        app._emit(settings, alert_key, "warning", "Container unhealthy", "healthcheck failed")

    response = app.app.test_client().get("/api/data?range=1h")
    assert response.status_code == 200
    event = next(e for e in response.get_json()["events"] if e["service"] == alert_key)
    assert event["kind"] == "alert:warning"
    assert event["detail"] == "Container unhealthy: healthcheck failed"


def test_existing_event_dedup_index_supports_time_range_queries():
    with app.LOCK:
        columns = [row[2] for row in app.DB.execute("PRAGMA index_info(uniq_event)")]
    assert columns[0] == "ts"


def test_maintenance_suppressed_alert_is_not_persisted(alert_key):
    now = int(app.time.time())
    window_id = app.create_maintenance_window(
        label="test suppression", kind="test", pattern="alert-events-389",
        start_ts=now - 1, end_ts=now + 60,
    )
    try:
        with patch("app.dispatch_alert", return_value=[("test", True, "")]) as dispatch:
            app._emit(dict(app.SETTING_DEFAULTS), alert_key, "critical", "Suppressed", "planned work")
        assert _events_for(alert_key) == []
        assert alert_key not in app._NOTIFIED
        dispatch.assert_not_called()
    finally:
        app.delete_maintenance_window(window_id)
