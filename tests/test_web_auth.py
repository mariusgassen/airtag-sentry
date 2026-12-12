import contextlib
import dataclasses
import datetime as dt
import hashlib
import shutil
import time
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from airtag_sentry.config import load_config
from airtag_sentry.db import (
    AirtagRecord,
    HaApiToken,
    NamedPlace,
    OwnerAppleCredentials,
    OwnerDevice,
    OwnerLocation,
    Report,
)
from airtag_sentry.web import app as app_module


@pytest.fixture(autouse=True, scope="module")
def _static_dir():
    """create_app() mounts StaticFiles(STATIC_DIR) unconditionally; the frontend
    build normally provides it. Stand in a placeholder when it's absent so this
    module doesn't require a frontend build just to test the auth routes."""
    created = not app_module.STATIC_DIR.exists()
    if created:
        app_module.STATIC_DIR.mkdir(parents=True)
        (app_module.STATIC_DIR / "index.html").write_text("<html></html>")
    yield
    if created:
        shutil.rmtree(app_module.STATIC_DIR)


@pytest.fixture()
def cfg(monkeypatch):
    monkeypatch.setenv("POSTGRES_USER", "airtag")
    monkeypatch.setenv("POSTGRES_PASSWORD", "change-me")
    monkeypatch.setenv("POSTGRES_DB", "airtag_sentry")
    monkeypatch.setenv("OIDC_ISSUER", "https://authentik.example.com/application/o/airtag-sentry/")
    monkeypatch.setenv("OIDC_CLIENT_ID", "client-id")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("OIDC_ALLOWED_USERNAME", "octocat")
    monkeypatch.setenv("SESSION_SECRET_KEY", "session-secret")
    monkeypatch.setenv(
        "AIRTAG_KEY_ENCRYPTION_KEY", "PTx2A3nrHR9wKR_hqK0YtxHZgHqEeZOo8VvV3XwZjxA="
    )
    return load_config()


@pytest.fixture()
def client(cfg):
    app = app_module.create_app(cfg)
    # Real discovery (fetching /.well-known/openid-configuration from
    # Authentik) is lazy - it only happens on the first real login attempt.
    # Pre-seed it here (with `_loaded_at` already set) so tests exercise
    # authlib's real state/PKCE/nonce handling without ever hitting the
    # network; only the actual token exchange and userinfo calls are
    # stubbed per-test via _mock_oidc.
    app.state.oauth.authentik.server_metadata.update(
        {
            "issuer": "https://authentik.example.com/application/o/airtag-sentry/",
            "authorization_endpoint": "https://authentik.example.com/application/o/authorize/",
            "token_endpoint": "https://authentik.example.com/application/o/token/",
            "userinfo_endpoint": "https://authentik.example.com/application/o/userinfo/",
            "_loaded_at": time.time(),
        }
    )
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def _extract_state(auth_login_resp) -> str:
    location = auth_login_resp.headers["location"]
    return parse_qs(urlparse(location).query)["state"][0]


def _mock_oidc(client, monkeypatch, username: str = "octocat"):
    """Stub the two calls that actually leave the process during the OIDC
    exchange (token endpoint + userinfo endpoint), while leaving authlib's
    own state/PKCE/nonce validation in authorize_access_token() to run for
    real - that's what the state-handling regression tests below exercise."""
    authentik = client.app.state.oauth.authentik
    monkeypatch.setattr(
        authentik,
        "fetch_access_token",
        AsyncMock(return_value={"access_token": "tok", "token_type": "Bearer"}),
    )
    monkeypatch.setattr(
        authentik, "userinfo", AsyncMock(return_value={"preferred_username": username})
    )


def _login(client, monkeypatch, username: str = "octocat") -> None:
    _mock_oidc(client, monkeypatch, username=username)
    state = _extract_state(client.get("/auth/login"))
    client.get(f"/auth/callback?code=abc&state={state}")


def test_login_then_callback_succeeds(client, monkeypatch):
    _mock_oidc(client, monkeypatch)
    state = _extract_state(client.get("/auth/login"))

    resp = client.get(f"/auth/callback?code=abc&state={state}")

    assert resp.status_code == 302
    assert resp.headers["location"] == "/"


def test_login_page_is_never_cached(client):
    resp = client.get("/login")

    assert resp.headers["cache-control"] == "no-store"


def test_second_login_link_supersedes_the_first(client, monkeypatch):
    # authlib's Starlette integration keeps only the most recently minted
    # state per session (it drops older _state_authentik_* keys itself, to
    # bound the signed session cookie's size) - unlike the old hand-rolled
    # GitHub flow, which had to tolerate many concurrent pending states
    # because every hit to /login (including background PWA wake-ups
    # redirected there while logged out) minted a fresh one. That's no
    # longer true here: only an explicit click on /auth/login's button mints
    # a state, so this single-slot behavior is a non-issue in practice, not
    # a regression to guard against - this test just documents it.
    _mock_oidc(client, monkeypatch)

    first_state = _extract_state(client.get("/auth/login"))
    second_state = _extract_state(client.get("/auth/login"))
    assert first_state != second_state

    stale = client.get(f"/auth/callback?code=abc&state={first_state}")
    assert stale.status_code == 403

    current = client.get(f"/auth/callback?code=abc&state={second_state}")
    assert current.status_code == 302
    assert current.headers["location"] == "/"


def test_callback_rejects_unknown_state(client, monkeypatch):
    _mock_oidc(client, monkeypatch)
    client.get("/auth/login")

    resp = client.get("/auth/callback?code=abc&state=forged")

    assert resp.status_code == 403


def test_callback_state_is_single_use(client, monkeypatch):
    _mock_oidc(client, monkeypatch)
    state = _extract_state(client.get("/auth/login"))

    first = client.get(f"/auth/callback?code=abc&state={state}")
    assert first.status_code == 302

    replay = client.get(f"/auth/callback?code=abc&state={state}")
    assert replay.status_code == 403


def test_callback_rejects_a_disallowed_account(client, monkeypatch):
    _mock_oidc(client, monkeypatch, username="someone-else")
    state = _extract_state(client.get("/auth/login"))

    resp = client.get(f"/auth/callback?code=abc&state={state}")

    assert resp.status_code == 403


def test_background_fetch_to_protected_path_gets_401_not_login_redirect(client):
    # A service worker's precache fetch sends Sec-Fetch-Mode other than
    # "navigate". It must never be redirected to /login (which would
    # regenerate the OAuth state), just rejected outright.
    resp = client.get("/", headers={"sec-fetch-mode": "cors"})

    assert resp.status_code == 401


def test_repeated_background_fetches_do_not_evict_in_flight_state(client, monkeypatch):
    # fetch() follows redirects by default, so a real service worker's
    # background hit to a protected path would chase the 302 all the way to
    # /login - which no longer touches any OAuth state at all (that only
    # happens on /auth/login), so this can't evict an in-flight login.
    _mock_oidc(client, monkeypatch)
    state = _extract_state(client.get("/auth/login"))

    for _ in range(10):
        client.get("/", headers={"sec-fetch-mode": "cors"}, follow_redirects=True)

    resp = client.get(f"/auth/callback?code=abc&state={state}")

    assert resp.status_code == 302


def test_real_navigation_to_protected_path_still_redirects_to_login(client):
    resp = client.get("/", headers={"sec-fetch-mode": "navigate", "sec-fetch-user": "?1"})

    assert resp.status_code == 302
    assert resp.headers["location"] == "/login"


def test_navigation_without_user_gesture_still_redirects_to_login(client):
    # iOS periodically wakes an installed PWA in the background (for
    # push/badge refresh) and does a real top-level navigation to "/" with
    # no user present - still Sec-Fetch-Mode: navigate, but never carrying
    # Sec-Fetch-User: ?1. A plain browser reload of "/" *also* never carries
    # Sec-Fetch-User: ?1 (it's a reload, not a link/bookmark activation), so
    # gating the redirect on that header 401'd real users reloading the
    # dashboard instead of sending them to /login. Both cases now redirect.
    resp = client.get("/", headers={"sec-fetch-mode": "navigate"})

    assert resp.status_code == 302
    assert resp.headers["location"] == "/login"


def test_repeated_background_navigations_do_not_evict_in_flight_state(client, monkeypatch):
    _mock_oidc(client, monkeypatch)
    state = _extract_state(client.get("/auth/login"))

    for _ in range(10):
        client.get("/", headers={"sec-fetch-mode": "navigate"}, follow_redirects=True)

    resp = client.get(f"/auth/callback?code=abc&state={state}")

    assert resp.status_code == 302


def test_health_is_reachable_without_a_session(client, monkeypatch):
    # Coolify's Docker healthcheck probes this directly, with no session cookie.
    # Stub the DB round-trip so this test doesn't need a real Postgres (this
    # file's `cfg` fixture uses made-up Postgres creds, like every other test
    # here) - the real round-trip is exercised by test_health_reports_503_*
    # below and by test_db.py's live-Postgres suite.
    monkeypatch.setattr(
        app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock(execute=lambda *a: None))
    )

    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_health_reports_503_when_database_is_unreachable(cfg):
    broken_cfg = dataclasses.replace(
        cfg, database_url=cfg.database_url.replace(cfg.database_url.rsplit("/", 1)[-1], "does-not-exist")
    )
    client = TestClient(
        app_module.create_app(broken_cfg), base_url="https://testserver", follow_redirects=False
    )

    resp = client.get("/health")

    assert resp.status_code == 503


def test_poll_now_route_requires_a_session(client):
    resp = client.post("/api/poll-now")
    assert resp.status_code == 401


def test_poll_now_route_triggers_an_immediate_poll(client, monkeypatch):
    _login(client, monkeypatch)
    calls = []
    monkeypatch.setattr(app_module.tracker, "poll_once", lambda cfg: calls.append(cfg) or True)

    resp = client.post("/api/poll-now")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert len(calls) == 1


def test_poll_now_route_surfaces_a_poll_failure(client, monkeypatch):
    _login(client, monkeypatch)

    def _boom(_cfg):
        raise RuntimeError("Apple session expired")

    monkeypatch.setattr(app_module.tracker, "poll_once", _boom)

    resp = client.post("/api/poll-now")

    assert resp.status_code == 502
    assert "Apple session expired" in resp.json()["detail"]


def test_poll_now_route_sanitizes_credentials_and_tokens_in_error_detail(client, monkeypatch):
    _login(client, monkeypatch)

    def _boom(_cfg):
        raise RuntimeError(
            "POST https://user:secret@proxy.internal/bot12345:AASECRET/sendMessage "
            "Authorization: Bearer tok_123 failed\nTraceback line 2"
        )

    monkeypatch.setattr(app_module.tracker, "poll_once", _boom)

    resp = client.post("/api/poll-now")

    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "secret" not in detail
    assert "AASECRET" not in detail
    assert "tok_123" not in detail
    assert "Traceback line 2" not in detail
    assert "://***@proxy.internal/bot***" in detail
    assert "Bearer ***" in detail


def test_notifications_test_route_requires_a_session(client):
    resp = client.post("/api/notifications/test")
    assert resp.status_code == 401


def test_notifications_test_route_reports_no_channels_when_none_configured(client, monkeypatch):
    _login(client, monkeypatch)
    # Every other test in this module avoids a real DB round-trip by
    # monkeypatching get_conn - the cfg fixture's DATABASE_URL isn't a real,
    # reachable database in CI.
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(app_module, "build_notifiers", lambda cfg, conn: [])

    resp = client.post("/api/notifications/test")

    assert resp.status_code == 200
    assert resp.json() == {"results": []}


def test_notifications_test_route_sends_through_each_configured_channel(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    class _FakeNotifier:
        def __init__(self, should_fail):
            self._should_fail = should_fail

        def send(self, title, message):
            if self._should_fail:
                raise RuntimeError("delivery failed")

    class WorkingNotifier(_FakeNotifier):
        def __init__(self):
            super().__init__(should_fail=False)

    class BrokenNotifier(_FakeNotifier):
        def __init__(self):
            super().__init__(should_fail=True)

    monkeypatch.setattr(
        app_module, "build_notifiers", lambda cfg, conn: [WorkingNotifier(), BrokenNotifier()]
    )

    resp = client.post("/api/notifications/test")

    assert resp.status_code == 200
    assert resp.json() == {
        "results": [
            {"channel": "working", "ok": True},
            {"channel": "broken", "ok": False, "error": "delivery failed"},
        ]
    }


def test_fingerprinted_asset_is_cached_immutably(client, monkeypatch):
    # Vite fingerprints everything under /assets/ with a content hash, so a
    # given filename's content never changes - safe to cache forever.
    _login(client, monkeypatch)

    assets_dir = app_module.STATIC_DIR / "assets"
    created_assets_dir = not assets_dir.exists()
    assets_dir.mkdir(exist_ok=True)
    asset = assets_dir / "index-deadbeef.js"
    asset.write_text("console.log('hi')")
    try:
        resp = client.get("/assets/index-deadbeef.js")
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"
    finally:
        asset.unlink()
        if created_assets_dir:
            assets_dir.rmdir()


def test_app_shell_is_never_cached(client, monkeypatch):
    # index.html is unhashed and points the browser at the current
    # fingerprinted asset filenames. Vite's emptyOutDir deletes the old
    # assets on every build, so a browser holding a stale cached index.html
    # after a new deploy gets 404s on its own <script>/<link> tags until a
    # hard refresh - it must always be revalidated.
    _login(client, monkeypatch)

    resp = client.get("/")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-cache"


def test_service_worker_script_is_never_cached(client):
    sw = app_module.STATIC_DIR / "sw.js"
    sw.write_text("// service worker")
    try:
        resp = client.get("/sw.js")
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-cache"
    finally:
        sw.unlink()


def test_owner_devices_route_reads_persisted_devices_without_a_live_apple_call(client, monkeypatch):
    # Regression test: GET /api/owner-devices used to do a *live* Apple call on
    # every request (owner_tracking.list_owner_devices) with no caching - a
    # lapsed pyicloud session, a transient network error, or Apple rate
    # limiting all blanked the dashboard's whole device list, since the
    # frontend treats a failed fetch as "no devices" (see tasks/todo.md).
    # Identity is now persisted by the background poller instead
    # (owner_tracking.fetch_owner_device_locations), so this route just reads
    # Postgres and can't fail because of Apple at all.
    _login(client, monkeypatch)

    monkeypatch.setattr(
        app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock())
    )

    # owner_tracking.list_owner_devices (the old live-Apple-call path) was
    # removed entirely - nothing to stub out here, this route now only ever
    # touches Postgres.
    last_sync = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(
        app_module,
        "db_list_owner_devices",
        lambda _conn: [
            # Seen in the most recent successful sync (same timestamp).
            OwnerDevice(
                id="d1", name="MacBook", device_type="Mac", enabled=True, is_primary=False, last_seen_at=last_sync
            ),
            # Not seen in the most recent sync (stale last_seen_at) - e.g.
            # removed from iCloud.
            OwnerDevice(
                id="d2",
                name="iPad",
                device_type="iPad",
                enabled=False,
                is_primary=False,
                last_seen_at=last_sync - dt.timedelta(hours=1),
            ),
        ],
    )
    monkeypatch.setattr(
        app_module,
        "get_owner_apple_credentials",
        lambda _conn: OwnerAppleCredentials(
            apple_id="owner@example.com", encrypted_password="enc", last_sync_at=last_sync, last_sync_error=None
        ),
    )
    monkeypatch.setattr(app_module, "latest_alerts_by_owner_device", lambda _conn: {})

    resp = client.get("/api/owner-devices")

    assert resp.status_code == 200
    body = resp.json()
    assert [d["id"] for d in body] == ["d1", "d2"]
    assert [d["on_account"] for d in body] == [True, False]


def test_owner_device_routes_accept_ids_containing_a_slash(client, monkeypatch):
    # Regression test: Apple's own device ids (pyicloud AppleDevice.id) are
    # opaque base64-ish blobs that can contain a literal "/" - previously
    # these three routes took device_id as a URL *path* segment, and even
    # though the frontend correctly percent-encoded it (encodeURIComponent),
    # ASGI/uvicorn decodes "%2F" back into a literal "/" while building the
    # request path *before* routing runs, splitting one {device_id} segment
    # into two and breaking route matching (a 405, since the split path
    # happened to collide with another route's static segments/methods).
    # device_id now travels in the body (PUT routes) or as a query param (GET
    # history), neither of which treats "/" as a delimiter.
    _login(client, monkeypatch)

    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    slashy_id = "AYPwQofdb4u+u4RpzfkAFj9WaXtGuR3ffJRt3OMwic/XrQDUiWs5dCtra9prAfRuX3bA=="

    seen_enabled = {}
    monkeypatch.setattr(
        app_module.owner_tracking,
        "set_device_enabled",
        lambda _conn, device_id, enabled: seen_enabled.update(device_id=device_id, enabled=enabled)
        or OwnerDevice(id=device_id, name="MacBook", device_type="Mac", enabled=enabled, is_primary=False),
    )
    resp = client.put("/api/owner-devices", json={"device_id": slashy_id, "enabled": True})
    assert resp.status_code == 200
    assert seen_enabled == {"device_id": slashy_id, "enabled": True}

    seen_primary = {}
    monkeypatch.setattr(
        app_module.owner_tracking,
        "set_device_primary",
        lambda _conn, device_id: seen_primary.update(device_id=device_id)
        or OwnerDevice(id=device_id, name="MacBook", device_type="Mac", enabled=True, is_primary=True),
    )
    resp = client.put("/api/owner-devices/primary", json={"device_id": slashy_id})
    assert resp.status_code == 200
    assert seen_primary == {"device_id": slashy_id}

    seen_history = {}
    monkeypatch.setattr(
        app_module,
        "fetch_owner_device_location_history",
        lambda _conn, device_id, limit: seen_history.update(device_id=device_id, limit=limit) or [],
    )
    # GET .../history also computes stays now (see test_web_history.py) -
    # stub the two extra db calls it makes so the Mock() conn above is never
    # touched for them either.
    monkeypatch.setattr(app_module, "get_settings", lambda _conn: Mock(history_cluster_radius_meters=50.0))
    monkeypatch.setattr(app_module, "list_named_places", lambda _conn: [])
    resp = client.get("/api/owner-devices/history", params={"device_id": slashy_id, "limit": 50})
    assert resp.status_code == 200
    assert seen_history == {"device_id": slashy_id, "limit": 50}


def test_owner_devices_order_route_persists_the_given_order(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    seen_order = {}
    monkeypatch.setattr(
        app_module.owner_tracking,
        "set_devices_order",
        lambda _conn, device_ids: seen_order.update(device_ids=device_ids),
    )

    resp = client.put("/api/owner-devices/order", json={"device_ids": ["d2", "d1"]})

    assert resp.status_code == 200
    assert seen_order == {"device_ids": ["d2", "d1"]}


def test_ha_state_requires_bearer_token(client):
    resp = client.get("/api/ha/state")
    assert resp.status_code == 401


def test_ha_state_rejects_wrong_token(client, monkeypatch):
    correct_hash = hashlib.sha256(b"correct-token").hexdigest()
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(
        app_module,
        "get_ha_api_token",
        lambda _conn: HaApiToken(token_hash=correct_hash, created_at=dt.datetime.now(dt.timezone.utc)),
    )

    resp = client.get("/api/ha/state", headers={"authorization": "Bearer wrong-token"})

    assert resp.status_code == 401


def test_ha_state_returns_airtags_and_owner_devices_for_correct_token(client, monkeypatch):
    token_hash = hashlib.sha256(b"correct-token").hexdigest()
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(
        app_module,
        "get_ha_api_token",
        lambda _conn: HaApiToken(token_hash=token_hash, created_at=dt.datetime.now(dt.timezone.utc)),
    )
    monkeypatch.setattr(app_module, "list_airtags", lambda _conn, **_kw: [AirtagRecord(id="bike", name="Fahrrad")])
    monkeypatch.setattr(
        app_module,
        "latest_reports_by_airtag",
        lambda _conn: {
            "bike": Report(
                id=1,
                airtag_id="bike",
                timestamp=dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc),
                lat=52.5,
                lon=13.4,
                accuracy=5.0,
                confidence=2,
                battery_level="low",
            )
        },
    )
    monkeypatch.setattr(
        app_module,
        "db_list_owner_devices",
        lambda _conn: [
            OwnerDevice(id="d1", name="iPhone", device_type="iPhone", enabled=True, is_primary=True)
        ],
    )
    monkeypatch.setattr(
        app_module,
        "latest_owner_device_locations",
        lambda _conn: [
            OwnerLocation(
                id=1,
                device_id="d1",
                recorded_at=dt.datetime(2026, 1, 1, 12, 5, tzinfo=dt.timezone.utc),
                lat=52.6,
                lon=13.5,
                horizontal_accuracy=8.0,
                battery_level=0.73,
            )
        ],
    )

    resp = client.get("/api/ha/state", headers={"authorization": "Bearer correct-token"})

    assert resp.status_code == 200
    objects = resp.json()["objects"]
    airtag_obj = next(o for o in objects if o["id"] == "airtag_bike")
    assert airtag_obj["type"] == "airtag"
    assert airtag_obj["battery_level"] == "low"
    assert airtag_obj["battery_percent"] is None

    device_obj = next(o for o in objects if o["id"] == "device_d1")
    assert device_obj["type"] == "owner_device"
    assert device_obj["name"] == "iPhone"
    assert device_obj["battery_percent"] == 73
    assert device_obj["battery_level"] is None


def test_ha_token_routes_require_a_session(client):
    assert client.get("/api/ha/token/status").status_code == 401
    assert client.post("/api/ha/token").status_code == 401
    assert client.delete("/api/ha/token").status_code == 401


def test_ha_token_generate_returns_plaintext_once_and_persists_only_a_hash(client, monkeypatch):
    _login(client, monkeypatch)
    stored = {}
    monkeypatch.setattr(
        app_module,
        "get_conn",
        lambda _url: contextlib.nullcontext(Mock()),
    )
    monkeypatch.setattr(
        app_module, "set_ha_api_token_hash", lambda _conn, token_hash: stored.update(token_hash=token_hash)
    )

    resp = client.post("/api/ha/token")

    assert resp.status_code == 200
    token = resp.json()["token"]
    assert stored["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


def test_favicon_is_servable_without_a_session(client):
    # Browsers/bookmark tools request /favicon.ico directly, independent of
    # the page's own <link rel="icon"> and outside any authenticated fetch
    # context - it must not be redirected behind login like the app shell.
    favicon = app_module.STATIC_DIR / "favicon.ico"
    favicon.write_bytes(b"\x00\x00\x01\x00")
    try:
        resp = client.get("/favicon.ico", headers={"sec-fetch-mode": "navigate"})
        assert resp.status_code == 200
    finally:
        favicon.unlink()


def test_get_places_returns_persisted_places(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(
        app_module,
        "list_named_places",
        lambda _conn: [NamedPlace(id=1, name="Home", lat=49.87, lon=8.65, radius_meters=75.0)],
    )

    resp = client.get("/api/places")

    assert resp.status_code == 200
    assert resp.json() == [{"id": 1, "name": "Home", "lat": 49.87, "lon": 8.65, "radius_meters": 75.0}]


def test_create_place_rejects_empty_name(client, monkeypatch):
    _login(client, monkeypatch)

    resp = client.post("/api/places", json={"name": "  ", "lat": 0, "lon": 0, "radius_meters": 50})

    assert resp.status_code == 400


def test_create_place_route(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(
        app_module,
        "create_named_place",
        lambda _conn, name, lat, lon, radius_meters: NamedPlace(
            id=1, name=name, lat=lat, lon=lon, radius_meters=radius_meters
        ),
    )

    resp = client.post("/api/places", json={"name": "Home", "lat": 49.87, "lon": 8.65, "radius_meters": 75.0})

    assert resp.status_code == 200
    assert resp.json() == {"id": 1, "name": "Home", "lat": 49.87, "lon": 8.65, "radius_meters": 75.0}


def test_update_place_route_404s_for_unknown_id(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(app_module, "update_named_place", lambda *a, **k: None)

    resp = client.put("/api/places/999", json={"name": "Home", "lat": 0, "lon": 0, "radius_meters": 50})

    assert resp.status_code == 404


def test_delete_place_route(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    deleted_ids = []
    monkeypatch.setattr(app_module, "delete_named_place", lambda _conn, place_id: deleted_ids.append(place_id))

    resp = client.delete("/api/places/1")

    assert resp.status_code == 200
    assert deleted_ids == [1]


def test_set_geocode_correction_rejects_empty_name(client, monkeypatch):
    _login(client, monkeypatch)

    resp = client.put("/api/geocode/correction", json={"lat": 0, "lon": 0, "corrected_name": "  "})

    assert resp.status_code == 400


def test_set_geocode_correction_route(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    calls = []
    monkeypatch.setattr(
        app_module,
        "set_place_label_correction",
        lambda _conn, lat, lon, corrected_name: calls.append((lat, lon, corrected_name)),
    )

    resp = client.put(
        "/api/geocode/correction", json={"lat": 49.87, "lon": 8.65, "corrected_name": "My Store"}
    )

    assert resp.status_code == 200
    assert calls == [(49.87, 8.65, "My Store")]


def test_delete_geocode_correction_route(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    calls = []
    monkeypatch.setattr(
        app_module, "delete_place_label_correction", lambda _conn, lat, lon: calls.append((lat, lon))
    )

    resp = client.delete("/api/geocode/correction?lat=49.87&lon=8.65")

    assert resp.status_code == 200
    assert calls == [(49.87, 8.65)]


def test_geocode_search_route(client, monkeypatch):
    _login(client, monkeypatch)
    from airtag_sentry.geocode import GeocodeSearchResult

    monkeypatch.setattr(
        app_module,
        "search_address",
        lambda query: [GeocodeSearchResult(display_name=f"Result for {query}", lat=49.87, lon=8.65)],
    )

    resp = client.get("/api/geocode/search?q=Mornewegstra%C3%9Fe")

    assert resp.status_code == 200
    assert resp.json() == [{"display_name": "Result for Mornewegstraße", "lat": 49.87, "lon": 8.65}]


def test_geocode_search_route_skips_lookup_for_a_short_query(client, monkeypatch):
    _login(client, monkeypatch)

    def fail_if_called(_query):
        raise AssertionError("search_address should not be called for a query under MIN length")

    monkeypatch.setattr(app_module, "search_address", fail_if_called)

    resp = client.get("/api/geocode/search?q=ab")

    assert resp.status_code == 200
    assert resp.json() == []


def test_apple_status_reports_reauth_required_when_sync_failed_or_session_invalid(client, monkeypatch):
    from airtag_sentry.db import AirtagAppleSyncStatus

    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    monkeypatch.setattr(app_module.auth, "is_connected", lambda _cfg: False)
    resp = client.get("/api/apple/status")
    assert resp.status_code == 200
    assert resp.json() == {"connected": False, "reauth_required": False, "last_sync_error": None}

    monkeypatch.setattr(app_module.auth, "is_connected", lambda _cfg: True)
    monkeypatch.setattr(app_module.auth, "has_valid_session", lambda _cfg: False)
    monkeypatch.setattr(app_module, "get_airtag_apple_sync_status", lambda _conn: None)
    resp = client.get("/api/apple/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["connected"] is True
    assert body["reauth_required"] is True
    assert body["last_sync_error"]

    monkeypatch.setattr(app_module.auth, "has_valid_session", lambda _cfg: True)
    monkeypatch.setattr(
        app_module,
        "get_airtag_apple_sync_status",
        lambda _conn: AirtagAppleSyncStatus(
            last_sync_at=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc),
            last_sync_error="token revoked",
            reauth_required=True,
        ),
    )
    resp = client.get("/api/apple/status")
    assert resp.status_code == 200
    assert resp.json() == {
        "connected": True,
        "reauth_required": True,
        "last_sync_error": "token revoked",
    }


def test_apple_cancel_and_disconnect_routes(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    events = []
    monkeypatch.setattr(app_module.auth, "cancel_login", lambda: events.append("cancel_airtag"))
    monkeypatch.setattr(app_module.owner_tracking, "cancel_owner_login", lambda: events.append("cancel_owner"))
    monkeypatch.setattr(app_module.auth, "disconnect", lambda _cfg: events.append("disconnect_airtag"))
    monkeypatch.setattr(app_module, "clear_airtag_apple_sync_status", lambda _conn: events.append("clear_sync"))
    monkeypatch.setattr(
        app_module.owner_tracking,
        "disconnect",
        lambda cfg, conn: events.append(("disconnect_owner", cfg is not None, conn is not None)),
    )

    assert client.post("/api/apple/cancel").status_code == 200
    assert client.post("/api/apple/owner/cancel").status_code == 200
    assert client.delete("/api/apple").status_code == 200
    assert client.delete("/api/apple/owner").status_code == 200

    assert events == [
        "cancel_airtag",
        "cancel_owner",
        "disconnect_airtag",
        "clear_sync",
        ("disconnect_owner", True, True),
    ]


def test_apple_2fa_submit_clears_airtag_sync_status(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))

    calls = []
    monkeypatch.setattr(app_module.auth, "submit_2fa_code", lambda _cfg, code: calls.append(("submit", code)))
    monkeypatch.setattr(app_module, "clear_airtag_apple_sync_status", lambda _conn: calls.append("clear_sync"))

    resp = client.post("/api/apple/2fa/submit", json={"code": "123456"})
    assert resp.status_code == 200
    assert calls == [("submit", "123456"), "clear_sync"]


def test_airtag_and_owner_device_snooze_and_notification_routes(client, monkeypatch):
    _login(client, monkeypatch)
    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(
        app_module,
        "list_airtags",
        lambda _conn: [AirtagRecord(id="bike", name="Fahrrad")],
    )
    monkeypatch.setattr(
        app_module,
        "set_airtag_snooze",
        lambda _conn, airtag_id, until: AirtagRecord(
            id=airtag_id, name="Fahrrad", alerts_snoozed_until=until
        ),
    )
    monkeypatch.setattr(
        app_module,
        "set_airtag_notification_channels",
        lambda _conn, airtag_id, tg, wp: AirtagRecord(
            id=airtag_id, name="Fahrrad", notify_telegram=tg, notify_webpush=wp
        ),
    )
    monkeypatch.setattr(
        app_module.owner_tracking,
        "set_device_snooze",
        lambda _conn, dev_id, until: OwnerDevice(
            id=dev_id, name="iPhone", device_type="iPhone", enabled=True, is_primary=False, alerts_snoozed_until=until
        ),
    )
    monkeypatch.setattr(
        app_module.owner_tracking,
        "set_device_notification_channels",
        lambda _conn, dev_id, tg, wp: OwnerDevice(
            id=dev_id,
            name="iPhone",
            device_type="iPhone",
            enabled=True,
            is_primary=False,
            notify_telegram=tg,
            notify_webpush=wp,
        ),
    )

    r1 = client.patch("/api/airtags/bike/snooze", json={"duration_minutes": 60})
    assert r1.status_code == 200
    assert r1.json()["alerts_snoozed_until"] is not None

    r2 = client.patch("/api/airtags/bike/snooze", json={"duration_minutes": None})
    assert r2.status_code == 200
    assert r2.json()["alerts_snoozed_until"] is None

    r3 = client.patch(
        "/api/airtags/bike/notifications", json={"notify_telegram": False, "notify_webpush": True}
    )
    assert r3.status_code == 200
    assert r3.json() == {"id": "bike", "notify_telegram": False, "notify_webpush": True}

    r4 = client.patch("/api/owner-devices/snooze", json={"device_id": "d/1", "duration_minutes": 240})
    assert r4.status_code == 200
    assert r4.json()["alerts_snoozed_until"] is not None

    r5 = client.patch(
        "/api/owner-devices/notifications",
        json={"device_id": "d/1", "notify_telegram": True, "notify_webpush": False},
    )
    assert r5.status_code == 200
    assert r5.json()["notify_telegram"] is True
    assert r5.json()["notify_webpush"] is False


def test_validation_bounds_on_mqtt_port_and_place_coordinates(client, monkeypatch):
    _login(client, monkeypatch)

    bad_mqtt = client.post("/api/notifications/mqtt", json={"host": "broker.local", "port": 70000})
    assert bad_mqtt.status_code == 422

    bad_place = client.post(
        "/api/places", json={"name": "Invalid", "lat": 95.0, "lon": 10.0, "radius_meters": 50}
    )
    assert bad_place.status_code == 422


def test_telegram_webhook_runs_in_threadpool(client, cfg, monkeypatch):
    from airtag_sentry.db import TelegramCredentials

    monkeypatch.setattr(app_module, "get_conn", lambda _url: contextlib.nullcontext(Mock()))
    encrypted = app_module.keystore.encrypt(cfg.key_encryption_key, "bot-tok")
    monkeypatch.setattr(
        app_module,
        "get_telegram_credentials",
        lambda _conn: TelegramCredentials(
            bot_token_encrypted=encrypted,
            chat_id="12345",
            bot_commands_enabled=True,
            webhook_secret="sec-123",
        ),
    )
    handled = []
    monkeypatch.setattr(
        app_module.telegram_bot,
        "handle_update",
        lambda _conn, tok, chat_id, update, _tz: handled.append((tok, chat_id, update)),
    )

    resp = client.post(
        "/api/telegram/webhook",
        headers={"x-telegram-bot-api-secret-token": "sec-123"},
        json={"message": {"chat": {"id": 12345}, "text": "/help"}},
    )
    assert resp.status_code == 200
    assert handled == [("bot-tok", "12345", {"message": {"chat": {"id": 12345}, "text": "/help"}})]

