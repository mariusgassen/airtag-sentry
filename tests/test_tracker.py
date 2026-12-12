import contextlib
import datetime as dt
import os
import types

import psycopg
import pytest

from airtag_sentry import tracker
from airtag_sentry.db import (
    AppSettings,
    GeocodedPoint,
    OwnerLocation,
    create_named_place,
    get_conn,
    get_geocoded_point,
    list_owner_devices,
    record_owner_device_location,
    set_owner_device_away_alert_enabled,
    set_owner_device_enabled,
    set_owner_device_primary,
    store_geocoded_point,
    upsert_owner_devices,
)
from airtag_sentry.geocode import GeocodeResult
from airtag_sentry.migrate import upgrade_to_head

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://airtag:airtag@localhost:5432/airtag_sentry_test"
)
os.environ.setdefault("TEST_DATABASE_URL", TEST_DATABASE_URL)


@pytest.fixture()
def conn():
    """Real Postgres connection, test_db.py-style: this module's geocoding
    tests exercise genuine DB round-tripping (geocoded_points) rather than
    just call wiring, so a mock connection wouldn't do."""
    try:
        with get_conn(TEST_DATABASE_URL) as connection:
            upgrade_to_head()
            with connection.cursor() as cur:
                cur.execute(
                    "TRUNCATE geocoded_points, owner_devices, owner_device_locations, alerts, "
                    "named_places RESTART IDENTITY CASCADE"
                )
            connection.commit()
            yield connection
    except psycopg.OperationalError:
        pytest.skip(f"Postgres not reachable at {TEST_DATABASE_URL}; start it to run this test.")


@pytest.mark.parametrize(
    "status, expected",
    [
        (0b00_000000, "full"),
        (0b01_000000, "medium"),
        (0b10_000000, "low"),
        (0b11_000000, "very_low"),
        (0b11_101010, "very_low"),  # lower bits (device type etc.) don't affect the reading
    ],
)
def test_battery_level_decodes_top_two_bits_of_status_byte(status, expected):
    """FindMy.py's LocationReport.status is the raw status byte; battery is its
    top 2 bits, per the library's own scanner.BATTERY_LEVEL encoding (only
    exposed there as a property, not on LocationReport - see tracker.py)."""
    assert tracker._battery_level(status) == expected


def test_poll_once_still_updates_owner_devices_when_airtag_session_missing(monkeypatch):
    """Regression test: owner-device tracking and AirTag tracking are two
    independent Apple sessions (see owner_tracking.py's module docstring),
    but poll_once used to call restore_account() unconditionally as its very
    first line - so a user who connected only owner tracking (not AirTags)
    got a FileNotFoundError on every poll and owner-device locations were
    never recorded, contradicting the "entirely optional/independent"
    contract."""

    @contextlib.contextmanager
    def fake_get_conn(database_url):
        yield object()

    monkeypatch.setattr(tracker, "get_conn", fake_get_conn)
    monkeypatch.setattr(tracker, "get_settings", lambda conn: object())
    monkeypatch.setattr(tracker, "build_notifiers", lambda cfg, conn: [])
    monkeypatch.setattr(tracker, "build_ha_publisher", lambda cfg, conn: None)
    monkeypatch.setattr(tracker, "is_connected", lambda cfg: False)

    def fail_restore_account(cfg):
        raise AssertionError("restore_account() must not be called when no AirTag session exists")

    monkeypatch.setattr(tracker, "restore_account", fail_restore_account)

    def fail_list_airtags(conn):
        raise AssertionError("list_airtags() must not be called when no AirTag session exists")

    monkeypatch.setattr(tracker, "list_airtags", fail_list_airtags)
    monkeypatch.setattr(tracker, "_evaluate_device_away_alerts", lambda cfg, conn, notifiers, settings: None)

    calls = []
    monkeypatch.setattr(
        tracker, "_update_owner_devices", lambda cfg, conn, ha_publisher: calls.append((cfg, conn))
    )

    cfg = types.SimpleNamespace(database_url="unused")
    assert tracker.poll_once(cfg) is True

    assert len(calls) == 1
    assert calls[0][0] is cfg


def _settings(**overrides) -> AppSettings:
    defaults = dict(
        polling_interval_minutes=15,
        movement_distance_threshold_meters=100,
        movement_stillstand_hours=24,
        movement_stillstand_movement_meters=15,
        movement_alert_on_backfill=False,
        movement_away_distance_meters=150,
        owner_location_max_age_minutes=60,
        movement_max_speed_kmh=200,
        history_cluster_radius_meters=50,
        color_palette="pastel",
        map_tile_provider="auto",
        notify_on_distance_threshold=True,
        notify_on_stillstand_movement=True,
        notify_on_left_behind=True,
        notify_on_autonomous_movement=True,
    )
    defaults.update(overrides)
    return AppSettings(**defaults)


@pytest.mark.parametrize(
    "reason, field",
    [
        ("distance_threshold", "notify_on_distance_threshold"),
        ("stillstand_movement", "notify_on_stillstand_movement"),
        ("left_behind", "notify_on_left_behind"),
        ("autonomous_movement", "notify_on_autonomous_movement"),
        ("low_battery", "notify_on_low_battery"),
    ],
)
def test_should_notify_reads_the_matching_settings_field(reason, field):
    assert tracker._should_notify(_settings(**{field: True}), reason) is True
    assert tracker._should_notify(_settings(**{field: False}), reason) is False


def test_is_snoozed_checks_future_timestamp():
    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    assert tracker._is_snoozed(types.SimpleNamespace(alerts_snoozed_until=None), now) is False
    assert (
        tracker._is_snoozed(
            types.SimpleNamespace(alerts_snoozed_until=now - dt.timedelta(minutes=1)), now
        )
        is False
    )
    assert (
        tracker._is_snoozed(
            types.SimpleNamespace(alerts_snoozed_until=now + dt.timedelta(minutes=1)), now
        )
        is True
    )


def _owner_location(recorded_at: dt.datetime) -> OwnerLocation:
    return OwnerLocation(
        id=1, device_id="d1", recorded_at=recorded_at, lat=52.5, lon=13.4, horizontal_accuracy=5.0
    )


def test_owner_location_for_away_check_skips_live_fetch_when_reading_is_fresh(monkeypatch):
    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    fresh = _owner_location(now - dt.timedelta(minutes=5))
    monkeypatch.setattr(tracker, "primary_owner_device_location_near", lambda conn, ts: fresh)

    def fail_fetch(cfg, conn):
        raise AssertionError("must not do a live Apple fetch when the cached reading is fresh enough")

    monkeypatch.setattr(tracker, "fetch_owner_device_locations", fail_fetch)

    result = tracker._owner_location_for_away_check(cfg=object(), conn=object(), near_timestamp=now, max_age_minutes=60)

    assert result is fresh


def test_owner_location_for_away_check_does_a_live_fetch_when_reading_is_stale(monkeypatch):
    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    stale = _owner_location(now - dt.timedelta(hours=2))
    refreshed = _owner_location(now - dt.timedelta(minutes=1))

    lookups = [stale, refreshed]
    monkeypatch.setattr(tracker, "primary_owner_device_location_near", lambda conn, ts: lookups.pop(0))
    monkeypatch.setattr(tracker, "fetch_owner_device_locations", lambda cfg, conn: [refreshed])
    recorded = []
    monkeypatch.setattr(tracker, "record_owner_device_location", lambda conn, loc: recorded.append(loc))

    result = tracker._owner_location_for_away_check(cfg=object(), conn=object(), near_timestamp=now, max_age_minutes=60)

    assert recorded == [refreshed]
    assert result is refreshed


def test_owner_location_for_away_check_falls_back_to_stale_reading_on_fetch_failure(monkeypatch):
    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    stale = _owner_location(now - dt.timedelta(hours=2))
    monkeypatch.setattr(tracker, "primary_owner_device_location_near", lambda conn, ts: stale)

    def fail_fetch(cfg, conn):
        raise RuntimeError("Apple session expired")

    monkeypatch.setattr(tracker, "fetch_owner_device_locations", fail_fetch)

    result = tracker._owner_location_for_away_check(cfg=object(), conn=object(), near_timestamp=now, max_age_minutes=60)

    assert result is stale


def test_poll_once_skips_and_returns_false_when_already_running(monkeypatch):
    """A manual "refresh now" (web/app.py's /api/poll-now) and the scheduled
    background poll (scheduler.py) call poll_once() from different threads
    with no other coordination - an overlapping run must no-op rather than
    interleave writes to the same Apple session file or double-fire alerts."""

    def fail_get_conn(database_url):
        raise AssertionError("poll_once() must not do any work while the lock is held")

    monkeypatch.setattr(tracker, "get_conn", fail_get_conn)

    cfg = types.SimpleNamespace(database_url="unused")
    tracker._poll_lock.acquire()
    try:
        assert tracker.poll_once(cfg) is False
    finally:
        tracker._poll_lock.release()


def test_poll_once_geocodes_newly_inserted_report_coordinates(monkeypatch, conn):
    # Uses the real conn fixture (test_db.py-style) since this is exercising
    # genuine DB round-tripping (geocoded_points), not just call wiring.
    from airtag_sentry import tracker as tracker_module

    monkeypatch.setattr(tracker_module, "get_conn", lambda _url: conn)
    monkeypatch.setattr(tracker_module, "is_connected", lambda _cfg: False)  # skip the AirTag session entirely
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", lambda _cfg, _conn: [])
    monkeypatch.setattr(tracker_module, "build_notifiers", lambda _cfg, _conn: [])
    monkeypatch.setattr(tracker_module, "build_ha_publisher", lambda _cfg, _conn: None)

    geocode_calls = []

    def fake_reverse_geocode(lat, lon):
        geocode_calls.append((lat, lon))
        return GeocodeResult(address="12 Main St", poi_name="REWE")

    monkeypatch.setattr(tracker_module, "reverse_geocode", fake_reverse_geocode)

    tracker_module._geocode_new_points(conn, [(49.8728, 8.6512), (49.8728, 8.6512)])

    # Same rounded coordinate twice -> one real geocode call, cached after that.
    assert geocode_calls == [(49.8728, 8.6512)]
    assert get_geocoded_point(conn, 49.8728, 8.6512) == GeocodedPoint(
        lat_rounded=49.8728, lon_rounded=8.6512, address="12 Main St", poi_name="REWE"
    )


def test_geocode_new_points_skips_already_cached_coordinates(monkeypatch, conn):
    from airtag_sentry import tracker as tracker_module

    store_geocoded_point(conn, 49.8728, 8.6512, "Cached Address", "Cached POI")

    def fail_if_called(*_a, **_k):
        raise AssertionError("reverse_geocode should not be called for an already-cached coordinate")

    monkeypatch.setattr(tracker_module, "reverse_geocode", fail_if_called)

    tracker_module._geocode_new_points(conn, [(49.8728, 8.6512)])


# --- _evaluate_device_away_alerts ---
#
# Real Postgres (test_db.py-style): this exercises genuine DB round-tripping
# (owner_devices/owner_device_locations/alerts), not just call wiring.


def _setup_primary_and_device(conn, device_id="laptop", away_alert_enabled=True):
    seen_at = dt.datetime(2026, 1, 1, 7, 0, tzinfo=dt.timezone.utc)
    upsert_owner_devices(
        conn,
        [
            {"id": "primary", "name": "iPhone", "device_type": "iPhone"},
            {"id": device_id, "name": "MacBook", "device_type": "Mac"},
        ],
        seen_at=seen_at,
    )
    set_owner_device_enabled(conn, "primary", True)
    set_owner_device_primary(conn, "primary")
    set_owner_device_enabled(conn, device_id, True)
    set_owner_device_away_alert_enabled(conn, device_id, away_alert_enabled)


def _record(conn, device_id: str, recorded_at: dt.datetime, lat: float, lon: float) -> OwnerLocation:
    return record_owner_device_location(
        conn,
        OwnerLocation(id=None, device_id=device_id, recorded_at=recorded_at, lat=lat, lon=lon, horizontal_accuracy=5.0),
    )


def _fail_fetch(cfg, conn):
    raise AssertionError("must not do a live Apple fetch - all test readings are already fresh enough")


def _fake_cfg() -> types.SimpleNamespace:
    return types.SimpleNamespace(display_timezone=dt.timezone.utc)


def test_away_message_shows_both_object_and_owner_positions():
    """The whole point: a false positive (GPS drift, an address the owner
    doesn't recognize) should be sortable from the notification alone,
    without opening the app - see the user's own framing: "this is here"
    vs "you were there"."""
    from airtag_sentry import tracker as tracker_module

    message = tracker_module._away_message(
        "MacBook",
        "left_behind",
        620.0,
        52.5,
        13.4,
        dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc),
        "Musterstr. 1",
        52.51,
        13.41,
        dt.datetime(2026, 1, 1, 8, 55, tzinfo=dt.timezone.utc),
        "Bahnhofstr. 5",
        dt.timezone.utc,
    )

    assert message.startswith("Du hast dich 620 m von MacBook entfernt.")
    assert "MacBook ist hier:" in message
    assert "Musterstr. 1" in message
    assert "https://maps.google.com/?q=52.5,13.4" in message
    assert "Du warst hier:" in message
    assert "Bahnhofstr. 5" in message
    assert "https://maps.google.com/?q=52.51,13.41" in message


def test_away_message_autonomous_movement_headline():
    from airtag_sentry import tracker as tracker_module

    message = tracker_module._away_message(
        "Rucksack",
        "autonomous_movement",
        900.0,
        52.5,
        13.4,
        dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc),
        None,
        52.4,
        13.3,
        dt.datetime(2026, 1, 1, 8, 58, tzinfo=dt.timezone.utc),
        None,
        dt.timezone.utc,
    )

    assert message.startswith("Rucksack hat sich eigenständig bewegt und ist jetzt 900 m von dir entfernt.")
    assert "Rucksack ist hier:" in message
    assert "Du warst hier:" in message


def test_evaluate_device_away_alerts_noop_without_primary_device(monkeypatch, conn):
    from airtag_sentry import tracker as tracker_module

    upsert_owner_devices(
        conn, [{"id": "laptop", "name": "MacBook", "device_type": "Mac"}], seen_at=dt.datetime.now(dt.timezone.utc)
    )
    set_owner_device_enabled(conn, "laptop", True)
    set_owner_device_away_alert_enabled(conn, "laptop", True)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings())

    assert notified == []
    assert list_owner_devices(conn)  # sanity: the device still exists, just no primary


def test_evaluate_device_away_alerts_skips_device_not_opted_in(monkeypatch, conn):
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn, away_alert_enabled=False)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    now = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", now, 52.5, 13.4)
    _record(conn, "laptop", now, 52.6, 13.5)  # far away, but not opted in

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings())

    assert notified == []


def test_evaluate_device_away_alerts_skips_primary_device_itself(monkeypatch, conn):
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    set_owner_device_away_alert_enabled(conn, "primary", True)  # shouldn't matter - primary is never evaluated
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    now = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", now, 52.5, 13.4)

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings())

    assert notified == []


def test_evaluate_device_away_alerts_skips_first_ever_reading_by_default(monkeypatch, conn):
    """Mirrors AirTags' own movement_alert_on_backfill guard - a device's very
    first-ever recorded location shouldn't immediately alert just because
    away_alert_enabled was switched on while it happened to be elsewhere."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    now = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", now, 52.5, 13.4)
    _record(conn, "laptop", now, 52.6, 13.5)  # first-ever reading, already far away

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings(movement_alert_on_backfill=False))

    assert notified == []


def test_evaluate_device_away_alerts_still_records_when_notify_setting_off(monkeypatch, conn):
    """The per-reason notify_on_* setting only gates the push, same as
    _poll_airtag - the alert itself is still recorded either way."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)
    _record(conn, "primary", t1, 52.5, 13.4)  # primary stays
    _record(conn, "laptop", t1, 52.51, 13.4)  # laptop itself moved - autonomous_movement

    tracker_module._evaluate_device_away_alerts(
        object(), conn, [], _settings(notify_on_autonomous_movement=False)
    )

    assert notified == []
    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("autonomous_movement", "laptop")]


def test_evaluate_device_away_alerts_fires_on_new_away_transition(monkeypatch, conn):
    """The device itself moved (its own position changed) while the primary
    stayed put - classified as autonomous_movement, not left_behind (see
    CLAUDE.md's "you left it" vs "it left you" constraint)."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(tracker_module, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)  # together
    _record(conn, "primary", t1, 52.5, 13.4)  # primary stays
    _record(conn, "laptop", t1, 52.51, 13.4)  # laptop now ~1.1km away, and its own position changed

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())

    assert len(notified) == 1
    title, message = notified[0]
    assert title == "Eigenständige Bewegung"
    assert "MacBook" in message
    assert "eigenständig" in message
    # both positions shown, not just the device's, so a false positive is
    # obvious from the notification alone - see CLAUDE.md
    assert "MacBook ist hier:" in message
    assert "Du warst hier:" in message
    assert "52.51,13.4" in message  # the device's own position
    assert "52.5,13.4" in message  # the primary's position at the same time

    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("autonomous_movement", "laptop")]


def test_evaluate_device_away_alerts_classifies_left_behind_when_device_is_stationary(monkeypatch, conn):
    """The device's own position never changed - it's the primary who moved
    away from it - classified as left_behind, not autonomous_movement."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(tracker_module, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)  # together
    _record(conn, "laptop", t1, 52.5, 13.4)  # laptop itself never moves
    _record(conn, "primary", t1, 52.51, 13.4)  # primary moved away from it

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())

    assert len(notified) == 1
    title, message = notified[0]
    assert title == "Zurückgelassen"
    assert "MacBook" in message

    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("left_behind", "laptop")]


def test_evaluate_device_away_alerts_suppresses_left_behind_at_a_named_place(monkeypatch, conn):
    """Leaving a device behind at a known place (home, office, ...) is
    routine - the alert is still recorded, but no push."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    create_named_place(conn, "Zuhause", 52.5, 13.4, 50.0)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)
    _record(conn, "laptop", t1, 52.5, 13.4)  # laptop stays at "Zuhause"
    _record(conn, "primary", t1, 52.51, 13.4)  # primary left without it

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings())

    assert notified == []  # at a named place - routine, no push
    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("left_behind", "laptop")]  # still recorded


def test_evaluate_device_away_alerts_does_not_suppress_autonomous_movement_at_a_named_place(monkeypatch, conn):
    """The named-place exception only applies to left_behind - autonomous
    movement is worth knowing about regardless of where it started (see
    CLAUDE.md's "you left it" vs "it left you" constraint)."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    create_named_place(conn, "Zuhause", 52.5, 13.4, 50.0)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(tracker_module, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)  # together, at "Zuhause"
    _record(conn, "primary", t1, 52.5, 13.4)  # primary stays home
    _record(conn, "laptop", t1, 52.51, 13.4)  # laptop itself moved away from "Zuhause"

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())

    assert len(notified) == 1
    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("autonomous_movement", "laptop")]


def test_evaluate_device_away_alerts_does_not_repeat_while_still_away(monkeypatch, conn):
    """owner_device_locations gets a fresh row every poll regardless of
    movement (unlike deduped AirTag reports) - re-evaluating the same
    still-away device every poll must not re-notify each time."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(tracker_module, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 8, 30, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)
    _record(conn, "primary", t1, 52.5, 13.4)
    _record(conn, "laptop", t1, 52.51, 13.4)  # away starts here

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())
    assert len(notified) == 1

    _record(conn, "primary", t2, 52.5, 13.4)
    _record(conn, "laptop", t2, 52.51, 13.4)  # still away, unchanged

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())
    assert len(notified) == 1  # no repeat


def test_evaluate_device_away_alerts_suppresses_notification_when_already_reunited(monkeypatch, conn):
    """Device counterpart of owner_already_reunited's regression case (PR
    #119): the historical away-check is correct at the time it happened, but
    if the primary device's freshest known location shows you're already
    back with the object by the time the push is about to send, skip it -
    the alert row is still recorded either way."""
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(tracker_module, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker_module, "notify_all", lambda notifiers, title, message, **_kw: notified.append((title, message)))

    t_home = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t_office = dt.datetime(2026, 1, 1, 8, 15, tzinfo=dt.timezone.utc)
    t_laptop_reading = dt.datetime(2026, 1, 1, 8, 30, tzinfo=dt.timezone.utc)
    t_home_again = dt.datetime(2026, 1, 1, 8, 50, tzinfo=dt.timezone.utc)

    _record(conn, "primary", t_home, 52.5, 13.4)
    _record(conn, "laptop", t_home, 52.5, 13.4)  # together at home
    _record(conn, "primary", t_office, 52.51, 13.4)  # primary leaves for the office without the laptop
    _record(conn, "laptop", t_laptop_reading, 52.5, 13.4)  # laptop itself never moves - still home
    _record(conn, "primary", t_home_again, 52.5, 13.4)  # primary is already back home by the time we evaluate

    tracker_module._evaluate_device_away_alerts(object(), conn, [], _settings())

    assert notified == []  # already reunited - push suppressed
    with conn.cursor() as cur:
        cur.execute("SELECT reason, owner_device_id FROM alerts")
        assert cur.fetchall() == [("left_behind", "laptop")]  # but still recorded


def test_poll_once_does_not_retry_owner_fetch_after_initial_failure(monkeypatch):
    """When _update_owner_devices fails (e.g. lapsed Apple session), poll_once
    must pass allow_live_fetch=False to _evaluate_device_away_alerts and
    _poll_airtag so a single poll cycle cannot hit Apple multiple times."""
    from findmy import LoginState

    @contextlib.contextmanager
    def fake_get_conn(_url):
        yield object()

    monkeypatch.setattr(tracker, "get_conn", fake_get_conn)
    monkeypatch.setattr(tracker, "get_settings", lambda conn: _settings())
    monkeypatch.setattr(tracker, "build_notifiers", lambda cfg, conn: [])
    monkeypatch.setattr(tracker, "build_ha_publisher", lambda cfg, conn: None)
    monkeypatch.setattr(tracker, "_update_owner_devices", lambda cfg, conn, ha: False)

    seen_flags = {}

    def fake_eval_devices(cfg, conn, notifiers, settings, *, allow_live_fetch=True):
        seen_flags["devices_allow_live_fetch"] = allow_live_fetch

    def fake_poll_airtag(cfg, account, airtag, conn, notifiers, settings, ha, *, allow_live_owner_fetch=True):
        seen_flags["airtag_allow_live_owner_fetch"] = allow_live_owner_fetch

    class _FakeAccount:
        login_state = LoginState.LOGGED_IN

        def to_json(self, path):
            pass

    monkeypatch.setattr(tracker, "_evaluate_device_away_alerts", fake_eval_devices)
    monkeypatch.setattr(tracker, "is_connected", lambda cfg: True)
    monkeypatch.setattr(tracker, "is_airtag_login_in_progress", lambda: False)
    monkeypatch.setattr(tracker, "get_airtag_apple_sync_status", lambda conn: None)
    monkeypatch.setattr(tracker, "restore_account", lambda cfg: _FakeAccount())
    monkeypatch.setattr(tracker, "close_airtag_account", lambda acc: None)
    monkeypatch.setattr(tracker, "list_airtags", lambda conn, only_enabled=True: [types.SimpleNamespace(id="a1", name="Keys")])
    monkeypatch.setattr(tracker, "_poll_airtag", fake_poll_airtag)
    monkeypatch.setattr(tracker, "set_airtag_apple_sync_status", lambda *a, **k: None)

    cfg = types.SimpleNamespace(database_url="unused", apple=types.SimpleNamespace(store_path="unused"))
    assert tracker.poll_once(cfg) is True
    assert seen_flags == {"devices_allow_live_fetch": False, "airtag_allow_live_owner_fetch": False}


def test_poll_once_records_airtag_reauth_required_without_overwriting_session(monkeypatch):
    from findmy import LoginState
    from findmy.errors import UnauthorizedError

    @contextlib.contextmanager
    def fake_get_conn(_url):
        yield object()

    monkeypatch.setattr(tracker, "get_conn", fake_get_conn)
    monkeypatch.setattr(tracker, "get_settings", lambda conn: _settings())
    monkeypatch.setattr(tracker, "build_notifiers", lambda cfg, conn: [])
    monkeypatch.setattr(tracker, "build_ha_publisher", lambda cfg, conn: None)
    monkeypatch.setattr(tracker, "_update_owner_devices", lambda cfg, conn, ha: True)
    monkeypatch.setattr(tracker, "_evaluate_device_away_alerts", lambda *a, **k: None)
    monkeypatch.setattr(tracker, "is_connected", lambda cfg: True)
    monkeypatch.setattr(tracker, "is_airtag_login_in_progress", lambda: False)
    monkeypatch.setattr(tracker, "get_airtag_apple_sync_status", lambda conn: None)

    class _FakeAccount:
        login_state = LoginState.LOGGED_IN
        to_json_calls = 0

        def to_json(self, path):
            self.to_json_calls += 1

    account = _FakeAccount()
    closed = []
    monkeypatch.setattr(tracker, "restore_account", lambda cfg: account)
    monkeypatch.setattr(tracker, "close_airtag_account", lambda acc: closed.append(acc))
    monkeypatch.setattr(
        tracker,
        "list_airtags",
        lambda conn, only_enabled=True: [
            types.SimpleNamespace(id="a1", name="Tag 1"),
            types.SimpleNamespace(id="a2", name="Tag 2"),
        ],
    )

    polled = []

    def fail_first_airtag(cfg, acc, airtag, *a, **k):
        polled.append(airtag.id)
        raise UnauthorizedError("token expired")

    monkeypatch.setattr(tracker, "_poll_airtag", fail_first_airtag)

    sync_updates = []
    monkeypatch.setattr(
        tracker,
        "set_airtag_apple_sync_status",
        lambda conn, synced_at, error, *, reauth_required=False: sync_updates.append((error, reauth_required)),
    )

    cfg = types.SimpleNamespace(database_url="unused", apple=types.SimpleNamespace(store_path="unused"))
    assert tracker.poll_once(cfg) is True

    assert polled == ["a1"]  # broke out before polling Tag 2
    assert account.to_json_calls == 0  # did NOT overwrite session with REQUIRE_2FA state
    assert closed == [account]
    assert len(sync_updates) == 1
    assert sync_updates[0][1] is True


def test_poll_once_skips_airtag_poll_when_reauth_required_or_login_in_progress(monkeypatch):
    @contextlib.contextmanager
    def fake_get_conn(_url):
        yield object()

    monkeypatch.setattr(tracker, "get_conn", fake_get_conn)
    monkeypatch.setattr(tracker, "get_settings", lambda conn: _settings())
    monkeypatch.setattr(tracker, "build_notifiers", lambda cfg, conn: [])
    monkeypatch.setattr(tracker, "build_ha_publisher", lambda cfg, conn: None)
    monkeypatch.setattr(tracker, "_update_owner_devices", lambda cfg, conn, ha: True)
    monkeypatch.setattr(tracker, "_evaluate_device_away_alerts", lambda *a, **k: None)
    monkeypatch.setattr(tracker, "is_connected", lambda cfg: True)
    monkeypatch.setattr(
        tracker,
        "restore_account",
        lambda cfg: (_ for _ in ()).throw(AssertionError("restore_account must not be called")),
    )

    cfg = types.SimpleNamespace(database_url="unused")

    monkeypatch.setattr(tracker, "is_airtag_login_in_progress", lambda: True)
    assert tracker.poll_once(cfg) is True

    monkeypatch.setattr(tracker, "is_airtag_login_in_progress", lambda: False)
    monkeypatch.setattr(
        tracker,
        "get_airtag_apple_sync_status",
        lambda conn: types.SimpleNamespace(reauth_required=True),
    )
    assert tracker.poll_once(cfg) is True


def test_poll_once_prunes_old_history_when_retention_days_is_set(monkeypatch):
    @contextlib.contextmanager
    def fake_get_conn(_url):
        yield "fake-conn"

    pruned = []
    monkeypatch.setattr(tracker, "get_conn", fake_get_conn)
    monkeypatch.setattr(tracker, "get_settings", lambda conn: _settings(history_retention_days=30))
    monkeypatch.setattr(tracker, "build_notifiers", lambda cfg, conn: [])
    monkeypatch.setattr(tracker, "build_ha_publisher", lambda cfg, conn: None)
    monkeypatch.setattr(tracker, "_update_owner_devices", lambda cfg, conn, ha: True)
    monkeypatch.setattr(tracker, "_evaluate_device_away_alerts", lambda *a, **k: None)
    monkeypatch.setattr(tracker, "is_connected", lambda cfg: False)
    monkeypatch.setattr(
        tracker,
        "prune_old_history",
        lambda conn, days: pruned.append((conn, days)) or (1, 2, 3),
    )

    cfg = types.SimpleNamespace(database_url="unused")
    assert tracker.poll_once(cfg) is True
    assert pruned == [("fake-conn", 30)]


def test_evaluate_device_away_alerts_uses_cached_geocodes(monkeypatch, conn):
    from airtag_sentry import geocode as geocode_module
    from airtag_sentry import tracker as tracker_module

    _setup_primary_and_device(conn)
    store_geocoded_point(conn, 52.5, 13.4, "Zuhauseweg 1, Berlin", None)
    store_geocoded_point(conn, 52.51, 13.4, "Buerostr. 9, Berlin", None)
    monkeypatch.setattr(tracker_module, "fetch_owner_device_locations", _fail_fetch)
    monkeypatch.setattr(
        geocode_module,
        "reverse_geocode",
        lambda lat, lon: (_ for _ in ()).throw(AssertionError("should hit geocoded_points cache")),
    )
    notified = []
    monkeypatch.setattr(
        tracker_module, "notify_all", lambda notifiers, title, message, **_kwargs: notified.append((title, message))
    )

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    _record(conn, "primary", t0, 52.5, 13.4)
    _record(conn, "laptop", t0, 52.5, 13.4)
    _record(conn, "primary", t1, 52.5, 13.4)
    _record(conn, "laptop", t1, 52.51, 13.4)

    tracker_module._evaluate_device_away_alerts(_fake_cfg(), conn, [], _settings())

    assert len(notified) == 1
    assert "Buerostr. 9, Berlin" in notified[0][1]
    assert "Zuhauseweg 1, Berlin" in notified[0][1]


def test_poll_airtag_publishes_to_ha_even_when_no_new_reports(monkeypatch):
    from unittest.mock import MagicMock

    ts = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    raw_report = types.SimpleNamespace(
        timestamp=ts,
        latitude=52.5,
        longitude=13.4,
        horizontal_accuracy=12.0,
        confidence=3,
        status=0b00_000000,
    )
    account = MagicMock()
    account.fetch_location_history.return_value = [raw_report]

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(tracker, "fetch_reports_before", lambda conn, airtag_id, timestamp: [])
    monkeypatch.setattr(tracker, "count_reports", lambda conn, airtag_id: 1)
    monkeypatch.setattr(tracker, "insert_reports", lambda conn, reports: [])  # all already known

    ha_publisher = MagicMock()
    airtag = types.SimpleNamespace(id="keys", name="Schluessel", away_alert_enabled=False)

    tracker._poll_airtag(_fake_cfg(), account, airtag, object(), [], _settings(), ha_publisher)

    ha_publisher.publish_airtag.assert_called_once_with("keys", "Schluessel", 52.5, 13.4, 12.0, "full")


def test_poll_airtag_publishes_persisted_report_to_ha_when_apple_returns_empty(monkeypatch):
    from unittest.mock import MagicMock

    from airtag_sentry.db import Report

    ts = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    persisted = Report(
        id=42,
        airtag_id="keys",
        timestamp=ts,
        lat=52.5,
        lon=13.4,
        accuracy=15.0,
        confidence=3,
        battery_level="medium",
    )
    account = MagicMock()
    account.fetch_location_history.return_value = []

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(tracker, "fetch_reports", lambda conn, airtag_id, limit=None: [persisted])

    ha_publisher = MagicMock()
    airtag = types.SimpleNamespace(id="keys", name="Schluessel", away_alert_enabled=False)

    tracker._poll_airtag(_fake_cfg(), account, airtag, object(), [], _settings(), ha_publisher)

    ha_publisher.publish_airtag.assert_called_once_with("keys", "Schluessel", 52.5, 13.4, 15.0, "medium")


def test_poll_airtag_batches_prior_report_queries_for_multiple_new_reports(monkeypatch):
    from unittest.mock import MagicMock

    from airtag_sentry.db import Report

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.timezone.utc)
    raw_reports = [
        types.SimpleNamespace(
            timestamp=t1, latitude=52.5, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0
        ),
        types.SimpleNamespace(
            timestamp=t2, latitude=52.505, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0
        ),
    ]
    inserted = [
        Report(id=2, airtag_id="keys", timestamp=t1, lat=52.5, lon=13.4, accuracy=5.0, confidence=3),
        Report(id=3, airtag_id="keys", timestamp=t2, lat=52.505, lon=13.4, accuracy=5.0, confidence=3),
    ]
    prior = [
        Report(id=1, airtag_id="keys", timestamp=t0, lat=52.5, lon=13.4, accuracy=5.0, confidence=3),
        inserted[0],
    ]
    account = MagicMock()
    account.fetch_location_history.return_value = raw_reports

    fetch_before_calls = []

    def fake_fetch_before(conn, airtag_id, timestamp):
        fetch_before_calls.append(timestamp)
        return [r for r in prior if r.timestamp < timestamp]

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(tracker, "fetch_reports_before", fake_fetch_before)
    monkeypatch.setattr(tracker, "count_reports", lambda conn, airtag_id: 1)
    monkeypatch.setattr(tracker, "insert_reports", lambda conn, reports: inserted)
    recorded_alerts = []
    monkeypatch.setattr(tracker, "record_alert", lambda conn, alert: recorded_alerts.append(alert))
    monkeypatch.setattr(tracker, "get_or_fetch_geocode", lambda conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    monkeypatch.setattr(tracker, "notify_all", lambda *a, **k: None)
    monkeypatch.setattr(tracker, "_geocode_new_points", lambda conn, pts: None)

    airtag = types.SimpleNamespace(id="keys", name="Keys", away_alert_enabled=False)
    tracker._poll_airtag(_fake_cfg(), account, airtag, object(), [], _settings(), None)

    # Once before loop for outlier detection (t1) + once lazily for t1..t2 alert evaluation
    assert fetch_before_calls == [t1, t2]
    assert len(recorded_alerts) == 1
    assert recorded_alerts[0].report_id == 3


def test_poll_airtag_skips_alert_evaluation_when_snoozed(monkeypatch):
    from unittest.mock import MagicMock

    from airtag_sentry.db import Report

    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    raw_reports = [
        types.SimpleNamespace(
            timestamp=t1, latitude=52.5, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0b11_000000
        ),
    ]
    inserted = [
        Report(
            id=2, airtag_id="keys", timestamp=t1, lat=52.5, lon=13.4, accuracy=5.0, confidence=3, battery_level="very_low"
        ),
    ]
    account = MagicMock()
    account.fetch_location_history.return_value = raw_reports

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(tracker, "fetch_reports_before", lambda conn, airtag_id, ts: [])
    monkeypatch.setattr(tracker, "count_reports", lambda conn, airtag_id: 1)
    monkeypatch.setattr(tracker, "insert_reports", lambda conn, reports: inserted)
    recorded_alerts = []
    monkeypatch.setattr(tracker, "record_alert", lambda conn, alert: recorded_alerts.append(alert))
    monkeypatch.setattr(tracker, "_geocode_new_points", lambda conn, pts: None)

    airtag = types.SimpleNamespace(
        id="keys",
        name="Keys",
        away_alert_enabled=True,
        alerts_snoozed_until=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
    )
    tracker._poll_airtag(_fake_cfg(), account, airtag, object(), [], _settings(), None)

    assert recorded_alerts == []


def test_poll_airtag_low_battery_fires_once_on_transition(monkeypatch):
    from unittest.mock import MagicMock

    from airtag_sentry.db import Report

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.timezone.utc)
    raw_reports = [
        types.SimpleNamespace(
            timestamp=t1, latitude=52.5, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0b10_000000
        ),
        types.SimpleNamespace(
            timestamp=t2, latitude=52.5, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0b11_000000
        ),
    ]
    inserted = [
        Report(
            id=2, airtag_id="keys", timestamp=t1, lat=52.5, lon=13.4, accuracy=5.0, confidence=3, battery_level="low"
        ),
        Report(
            id=3, airtag_id="keys", timestamp=t2, lat=52.5, lon=13.4, accuracy=5.0, confidence=3, battery_level="very_low"
        ),
    ]
    prior = [
        Report(
            id=1, airtag_id="keys", timestamp=t0, lat=52.5, lon=13.4, accuracy=5.0, confidence=3, battery_level="medium"
        ),
        inserted[0],
    ]
    account = MagicMock()
    account.fetch_location_history.return_value = raw_reports

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(
        tracker,
        "fetch_reports_before",
        lambda conn, airtag_id, ts: [r for r in prior if r.timestamp < ts],
    )
    monkeypatch.setattr(tracker, "count_reports", lambda conn, airtag_id: 1)
    monkeypatch.setattr(tracker, "insert_reports", lambda conn, reports: inserted)
    recorded_alerts = []
    monkeypatch.setattr(tracker, "record_alert", lambda conn, alert: recorded_alerts.append(alert))
    monkeypatch.setattr(tracker, "get_or_fetch_geocode", lambda conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    sent = []
    monkeypatch.setattr(tracker, "notify_all", lambda notifiers, title, msg, **_kw: sent.append((notifiers, title, msg)))
    monkeypatch.setattr(tracker, "_geocode_new_points", lambda conn, pts: None)

    class _TgNotifier:
        channel = "telegram"

    class _WpNotifier:
        channel = "webpush"

    tg, wp = _TgNotifier(), _WpNotifier()
    airtag = types.SimpleNamespace(
        id="keys",
        name="Keys",
        away_alert_enabled=False,
        alerts_snoozed_until=None,
        notify_telegram=True,
        notify_webpush=False,
    )
    tracker._poll_airtag(_fake_cfg(), account, airtag, object(), [tg, wp], _settings(), None)

    assert len(recorded_alerts) == 1
    assert recorded_alerts[0].reason == "low_battery"
    assert recorded_alerts[0].report_id == 2
    assert len(sent) == 1
    assert sent[0][0] == [tg]


def test_poll_airtag_ignores_low_confidence_prior_in_away_check(monkeypatch):
    from unittest.mock import MagicMock

    from airtag_sentry.db import Report

    t0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    t1 = dt.datetime(2026, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.timezone.utc)
    raw_reports = [
        types.SimpleNamespace(
            timestamp=t2, latitude=52.51, longitude=13.4, horizontal_accuracy=5.0, confidence=3, status=0
        ),
    ]
    inserted = [
        Report(id=3, airtag_id="keys", timestamp=t2, lat=52.51, lon=13.4, accuracy=5.0, confidence=3),
    ]
    # t1 is low-confidence (1) far away; t0 is high-confidence (3) at same spot as t2.
    # If t1 were NOT filtered out, it would suppress t2's away check as "already away".
    prior = [
        Report(id=1, airtag_id="keys", timestamp=t0, lat=52.51, lon=13.4, accuracy=5.0, confidence=3),
        Report(id=2, airtag_id="keys", timestamp=t1, lat=52.52, lon=13.4, accuracy=5.0, confidence=1),
    ]
    account = MagicMock()
    account.fetch_location_history.return_value = raw_reports

    monkeypatch.setattr(tracker, "_load_key", lambda cfg, conn, airtag_id: object())
    monkeypatch.setattr(
        tracker,
        "fetch_reports_before",
        lambda conn, airtag_id, ts: [r for r in prior if r.timestamp < ts],
    )
    monkeypatch.setattr(tracker, "count_reports", lambda conn, airtag_id: 2)
    monkeypatch.setattr(tracker, "insert_reports", lambda conn, reports: inserted)
    recorded_alerts = []
    monkeypatch.setattr(tracker, "record_alert", lambda conn, alert: recorded_alerts.append(alert))
    monkeypatch.setattr(tracker, "get_or_fetch_geocode", lambda conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    monkeypatch.setattr(tracker, "notify_all", lambda *a, **k: None)
    monkeypatch.setattr(tracker, "_geocode_new_points", lambda conn, pts: None)
    monkeypatch.setattr(tracker, "_at_named_place", lambda conn, lat, lon: False)

    def fake_owner_near(_conn, ts):
        # At t0 (high confidence): owner was near (52.51, 13.4) -> NOT away.
        # At t1 (low confidence): owner was far -> WOULD look away if t1 wasn't filtered!
        if ts == t0:
            return OwnerLocation(id=1, device_id="d1", recorded_at=t0, lat=52.51, lon=13.4, horizontal_accuracy=5.0)
        return OwnerLocation(id=2, device_id="d1", recorded_at=ts, lat=52.0, lon=13.0, horizontal_accuracy=5.0)

    monkeypatch.setattr(tracker, "primary_owner_device_location_near", fake_owner_near)
    monkeypatch.setattr(
        tracker,
        "primary_owner_device_latest_location",
        lambda _conn: OwnerLocation(id=3, device_id="d1", recorded_at=t2, lat=52.0, lon=13.0, horizontal_accuracy=5.0),
    )

    airtag = types.SimpleNamespace(
        id="keys", name="Keys", away_alert_enabled=True, alerts_snoozed_until=None, notify_telegram=True, notify_webpush=True
    )
    tracker._poll_airtag(
        _fake_cfg(),
        account,
        airtag,
        object(),
        [],
        _settings(movement_min_confidence=2),
        None,
        allow_live_owner_fetch=False,
    )

    assert [a.reason for a in recorded_alerts] == ["left_behind"]


def test_evaluate_device_low_battery_alerts_fires_on_transition_and_respects_snooze(monkeypatch):
    from airtag_sentry.db import OwnerDevice

    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    d1 = OwnerDevice(id="d1", name="iPhone", device_type="iPhone", enabled=True, is_primary=True)
    d2 = OwnerDevice(
        id="d2",
        name="iPad",
        device_type="iPad",
        enabled=True,
        is_primary=False,
        alerts_snoozed_until=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
    )
    loc1 = OwnerLocation(
        id=10,
        device_id="d1",
        recorded_at=now,
        lat=52.5,
        lon=13.4,
        horizontal_accuracy=5.0,
        battery_level=0.15,
        battery_status="Unplugged",
        battery_reported=True,
    )
    prev1 = OwnerLocation(
        id=9,
        device_id="d1",
        recorded_at=now - dt.timedelta(minutes=15),
        lat=52.5,
        lon=13.4,
        horizontal_accuracy=5.0,
        battery_level=0.25,
        battery_status="Unplugged",
        battery_reported=True,
    )
    loc2 = OwnerLocation(
        id=11,
        device_id="d2",
        recorded_at=now,
        lat=52.5,
        lon=13.4,
        horizontal_accuracy=5.0,
        battery_level=0.10,
        battery_status="Unplugged",
        battery_reported=True,
    )

    monkeypatch.setattr(
        tracker,
        "fetch_owner_device_location_history",
        lambda _conn, dev_id, limit=2: [loc1, prev1] if dev_id == "d1" else [loc2],
    )
    recorded = []
    monkeypatch.setattr(tracker, "record_alert", lambda _conn, alert: recorded.append(alert))
    monkeypatch.setattr(tracker, "get_or_fetch_geocode", lambda _conn, lat, lon: GeocodeResult(address=None, poi_name=None))
    notified = []
    monkeypatch.setattr(tracker, "notify_all", lambda _n, title, msg, **_kw: notified.append((title, msg)))

    tracker._evaluate_device_low_battery_alerts(
        _fake_cfg(),
        object(),
        [],
        _settings(),
        {"d1": d1, "d2": d2},
        [loc1, loc2],
    )

    assert len(recorded) == 1
    assert recorded[0].owner_device_id == "d1"
    assert recorded[0].reason == "low_battery"
    assert len(notified) == 1
    assert "15 %" in notified[0][1]

