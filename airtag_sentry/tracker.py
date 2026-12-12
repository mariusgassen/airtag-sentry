"""Core poll: restore Apple session -> fetch location history -> dedupe insert ->
movement check -> notify -> publish to Home Assistant.
"""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import json
import logging
import threading
import time

from findmy import FindMyAccessory, KeyPair, LoginState
from findmy.errors import InvalidCredentialsError, InvalidStateError, UnauthorizedError

from airtag_sentry import keystore
from airtag_sentry.auth import (
    close_account as close_airtag_account,
    is_connected,
    is_login_in_progress as is_airtag_login_in_progress,
    restore_account,
)
from airtag_sentry.config import Config
from airtag_sentry.db import (
    Alert as DbAlert,
)
from airtag_sentry.db import (
    AirtagRecord,
    AppSettings,
    OwnerLocation,
    Report,
    count_reports,
    fetch_owner_device_location_history,
    fetch_reports,
    fetch_reports_before,
    get_airtag_apple_sync_status,
    get_airtag_key,
    get_conn,
    get_geocoded_points_map,
    get_settings,
    insert_reports,
    latest_owner_device_locations,
    list_airtags,
    list_named_places,
    list_owner_devices,
    primary_owner_device_latest_location,
    primary_owner_device_location_near,
    prune_old_history,
    record_alert,
    record_owner_device_location,
    round_coord,
    set_airtag_apple_sync_status,
    store_geocoded_point,
)
from airtag_sentry.geocode import format_location_line, get_or_fetch_geocode, reverse_geocode
from airtag_sentry.movement import (
    MovementConfig,
    device_already_reunited,
    effective_accuracy,
    evaluate_away,
    evaluate_device_away,
    evaluate_movement,
    is_airtag_low_battery,
    is_device_low_battery,
    is_low_confidence,
    is_object_displaced,
    is_speed_outlier,
    owner_already_reunited,
)
from airtag_sentry.notifiers import build_notifiers, filter_notifiers, notify_all
from airtag_sentry.notifiers.homeassistant import HomeAssistantPublisher, build_ha_publisher
from airtag_sentry.owner_tracking import fetch_owner_device_locations
from airtag_sentry.stays import match_place

logger = logging.getLogger(__name__)

# Top 2 bits of FindMy.py's LocationReport.status byte - same encoding as the
# library's own scanner.BATTERY_LEVEL, which only OfflineFindingDevice (local
# BLE scans) exposes as a property; LocationReport only gives the raw byte.
_BATTERY_LEVELS = {0b00: "full", 0b01: "medium", 0b10: "low", 0b11: "very_low"}


def _battery_level(status: int) -> str:
    return _BATTERY_LEVELS[(status >> 6) & 0b11]


_ALERT_TITLES = {
    "distance_threshold": "Unerwartete Bewegung",
    "stillstand_movement": "Bewegung nach Stillstand",
    # Split reasons (see CLAUDE.md's "you left it" vs "it left you"
    # constraint) - left_behind: the object stayed put, you moved away from
    # it (routine). autonomous_movement: the object itself moved without
    # you (the actual signal this app exists to catch).
    "left_behind": "Zurückgelassen",
    "autonomous_movement": "Eigenständige Bewegung",
    "low_battery": "Batteriestand niedrig",
}

# Which AppSettings switch gates a notification for each alert reason (see
# Settings ⚙️ -> Benachrichtigungen). record_alert() below is never gated by
# these - an alert is always recorded (so Verlauf/alert history stays
# complete) whether or not it also sends a Telegram/push notification.
_NOTIFY_SETTINGS_FIELD = {
    "distance_threshold": "notify_on_distance_threshold",
    "stillstand_movement": "notify_on_stillstand_movement",
    "left_behind": "notify_on_left_behind",
    "autonomous_movement": "notify_on_autonomous_movement",
    "low_battery": "notify_on_low_battery",
}


def _should_notify(settings: AppSettings, reason: str) -> bool:
    return getattr(settings, _NOTIFY_SETTINGS_FIELD[reason])


def _is_snoozed(obj, now: dt.datetime | None = None) -> bool:
    snoozed_until = getattr(obj, "alerts_snoozed_until", None)
    if snoozed_until is None:
        return False
    ref = now or dt.datetime.now(dt.timezone.utc)
    return snoozed_until > ref


def _send_object_notification(
    notifiers: list,
    obj,
    title: str,
    message: str,
    *,
    data: dict[str, object] | None = None,
) -> None:
    if not notifiers:
        notify_all(notifiers, title, message, data=data)
        return
    routed = filter_notifiers(
        notifiers,
        notify_telegram=getattr(obj, "notify_telegram", True),
        notify_webpush=getattr(obj, "notify_webpush", True),
    )
    if not routed:
        logger.info("Notification '%s' suppressed by per-object channel routing.", title)
        return
    notify_all(routed, title, message, data=data)


def _at_named_place(conn, lat: float, lon: float) -> bool:
    """Whether (lat, lon) falls within one of the user's configured named
    places (Settings -> Orte). Used to suppress a "left_behind" push at an
    expected, routine spot (home, office) without suppressing the more
    urgent autonomous_movement case, which fires regardless of where the
    object started - see CLAUDE.md's "you left it" vs "it left you"
    constraint."""
    return match_place(lat, lon, list_named_places(conn)) is not None


def _away_message(
    object_name: str,
    reason: str,
    away_distance: float,
    object_lat: float,
    object_lon: float,
    object_timestamp: dt.datetime,
    object_address: str | None,
    owner_lat: float,
    owner_lon: float,
    owner_timestamp: dt.datetime,
    owner_address: str | None,
    tz: dt.tzinfo,
) -> str:
    """Shared left_behind/autonomous_movement notification body for both
    AirTags and owner devices. Always shows *both* positions - where the
    object is and where the owner was at the same moment - instead of just
    the object's, so a false positive (GPS drift that only looks like
    separation, or the owner just not recognizing an address) is something
    to sanity-check from the notification itself, without opening the app.
    `owner_lat`/`owner_lon`/`owner_timestamp` must be the reading actually
    used for the away comparison (time-matched to `object_timestamp`, not
    the owner's current position - see evaluate_away/evaluate_device_away),
    so "Du warst hier" is truthfully where the owner was, not where they
    are now.
    """
    headline = (
        f"{object_name} hat sich eigenständig bewegt und ist jetzt {away_distance:.0f} m von dir entfernt."
        if reason == "autonomous_movement"
        else f"Du hast dich {away_distance:.0f} m von {object_name} entfernt."
    )
    return (
        f"{headline}\n\n"
        f"{object_name} ist hier:\n"
        f"{format_location_line(object_lat, object_lon, object_timestamp, object_address, tz)}\n\n"
        "Du warst hier:\n"
        f"{format_location_line(owner_lat, owner_lon, owner_timestamp, owner_address, tz)}"
    )


def _load_key(cfg: Config, conn, airtag_id: str):
    stored = get_airtag_key(conn, airtag_id)
    if stored is None:
        raise RuntimeError(
            f"No key stored for airtag '{airtag_id}' - add one via the dashboard's "
            "Manage AirTags panel."
        )
    plaintext = keystore.decrypt(cfg.key_encryption_key, stored.encrypted_data)
    if stored.key_type == "accessory_json":
        return FindMyAccessory.from_json(json.loads(plaintext))
    return KeyPair.from_b64(plaintext)


def _geocode_new_points(conn, points: list[tuple[float, float]]) -> None:
    """Best-effort: geocodes any of `points` not already in geocoded_points,
    deduping by the same ~1m rounding the cache uses so a stay's several
    pings only trigger one real Nominatim call. Runs on the background
    scheduler thread, never blocking the web app - a failed lookup just
    leaves that coordinate ungeocoded until it's seen again."""
    unique_by_key: dict[tuple[float, float], tuple[float, float]] = {}
    for lat, lon in points:
        unique_by_key.setdefault(round_coord(lat, lon), (lat, lon))
    if not unique_by_key:
        return
    cached = get_geocoded_points_map(conn, unique_by_key.values())
    for key, (lat, lon) in unique_by_key.items():
        if key in cached:
            continue
        try:
            result = reverse_geocode(lat, lon)
        except Exception:
            logger.exception("Reverse geocoding failed for (%s, %s).", lat, lon)
            continue
        if result.address is not None or result.poi_name is not None:
            store_geocoded_point(conn, lat, lon, result.address, result.poi_name)


def _update_owner_devices(cfg: Config, conn, ha_publisher: HomeAssistantPublisher | None) -> bool:
    """Best-effort refresh of every enabled owner device's location. Never allowed
    to break AirTag polling - a failure here just means this poll's away-correlation
    falls back to whatever was recorded last time (or skips it, if nothing ever was).
    fetch_owner_device_locations() itself returns [] immediately if owner tracking
    was never connected via the dashboard, so no separate "is it configured" check
    is needed here. Returns False when the live Apple sync failed."""
    try:
        locations = fetch_owner_device_locations(cfg, conn)
    except Exception:
        logger.exception("Failed to fetch owner device locations this poll.")
        return False
    if not locations:
        logger.info("No owner device locations available this poll.")
        return True
    devices_by_id = {d.id: d for d in list_owner_devices(conn)} if ha_publisher is not None else {}
    for location in locations:
        record_owner_device_location(conn, location)
        if ha_publisher is not None:
            device = devices_by_id.get(location.device_id)
            name = (device.display_name or device.name) if device else location.device_id
            try:
                ha_publisher.publish_owner_device(
                    location.device_id,
                    name,
                    location.lat,
                    location.lon,
                    location.horizontal_accuracy,
                    location.battery_level,
                )
            except Exception:
                logger.exception("Failed to publish owner device '%s' to Home Assistant.", location.device_id)
    _geocode_new_points(conn, [(loc.lat, loc.lon) for loc in locations])
    return True


def _owner_location_for_away_check(
    cfg: Config,
    conn,
    near_timestamp: dt.datetime,
    max_age_minutes: float,
    *,
    allow_live_fetch: bool = True,
) -> OwnerLocation | None:
    """The primary owner device's reading closest to `near_timestamp`, doing one
    on-demand live Apple fetch first if what's already recorded is missing or
    too old to trust - rather than silently accepting stale data and letting
    evaluate_away() abstain. _update_owner_devices() already refreshes this
    once per poll cycle, but that snapshot can still be older than
    `max_age_minutes` by the time a particular AirTag's movement alert is
    being evaluated (Apple round trips take real wall-clock time); this only
    runs when a movement alert actually fired, so it's a rare extra Apple
    call, not one per report."""
    location = primary_owner_device_location_near(conn, near_timestamp)
    if location is not None and abs(near_timestamp - location.recorded_at) <= dt.timedelta(minutes=max_age_minutes):
        return location
    if not allow_live_fetch:
        return location

    try:
        fresh_locations = fetch_owner_device_locations(cfg, conn)
    except Exception:
        logger.exception("On-demand owner-location refresh failed during away-correlation.")
        return location  # fall back to whatever was already recorded, stale or not
    for fresh_location in fresh_locations:
        record_owner_device_location(conn, fresh_location)
    return primary_owner_device_location_near(conn, near_timestamp)


def _evaluate_device_low_battery_alerts(
    cfg: Config,
    conn,
    notifiers,
    settings: AppSettings,
    devices: dict[str, object],
    latest_locations: list[OwnerLocation],
) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    for location in latest_locations:
        device = devices.get(location.device_id)
        if device is None or _is_snoozed(device, now):
            continue
        if not is_device_low_battery(location):
            continue
        history = fetch_owner_device_location_history(conn, device.id, limit=2)
        previous = history[1] if len(history) > 1 else None
        if previous is None:
            if not settings.movement_alert_on_backfill:
                continue
        elif is_device_low_battery(previous, require_reported=False):
            continue

        percent = round((location.battery_level or 0.0) * 100)
        logger.info("[device %s] Low-battery alert (%d%%).", device.id, percent)
        record_alert(
            conn,
            DbAlert(
                reason="low_battery",
                distance_meters=0.0,
                owner_device_id=device.id,
                owner_location_id=location.id,
            ),
        )
        if not _should_notify(settings, "low_battery"):
            logger.info("[device %s] 'low_battery' recorded but push disabled in settings.", device.id)
            continue
        name = device.display_name or device.name
        address = get_or_fetch_geocode(conn, location.lat, location.lon).address
        message = (
            f"Der Batteriestand von {name} ist niedrig ({percent} %).\n"
            f"{format_location_line(location.lat, location.lon, location.recorded_at, address, cfg.display_timezone)}"
        )
        _send_object_notification(
            notifiers,
            device,
            _ALERT_TITLES["low_battery"],
            message,
            data={"object_type": "device", "object_id": device.id},
        )


def _evaluate_device_away_alerts(
    cfg: Config,
    conn,
    notifiers,
    settings: AppSettings,
    *,
    allow_live_fetch: bool = True,
) -> None:
    """"Left behind" / "autonomous movement" alerts for non-primary owner
    devices (a laptop, AirPods) - the device-side counterpart to
    _poll_airtag's away-check for AirTags (see CLAUDE.md's AirTag/device
    parity constraint, and its "you left it" vs "it left you" constraint).
    Runs once per poll, after _update_owner_devices has refreshed every
    enabled device's location, reusing the same movement_away_distance_meters/
    owner_location_max_age_minutes settings AirTags already use.

    Opt-in per device (device.away_alert_enabled) - introducing this
    shouldn't suddenly start alerting on every device in the account. The
    primary device is never evaluated, since it *is* "you" (see
    owner_tracking.py).

    Unlike AirTag reports (deduped on (airtag_id, timestamp), so a given
    report is only ever evaluated once), owner_device_locations is an
    append-only history with one row per poll regardless of movement - so
    this only fires on the transition *into* "away", by checking whether the
    device's previous recorded location was already away too, rather than
    re-notifying every poll for as long as it stays away. That same previous
    reading also tells left_behind and autonomous_movement apart: if the
    device's own position hasn't moved since it, the owner is the one who
    moved away from it; if it has, the device moved on its own.

    An alert is always recorded once a transition is detected, same as
    _poll_airtag - the per-reason notify_on_* setting only gates the push,
    not whether the alert itself is kept in history.
    """
    devices = {d.id: d for d in list_owner_devices(conn)}
    latest_locations = latest_owner_device_locations(conn)
    if allow_live_fetch:
        _evaluate_device_low_battery_alerts(cfg, conn, notifiers, settings, devices, latest_locations)
    if not any(d.is_primary for d in devices.values()):
        return

    movement_cfg = MovementConfig(
        distance_threshold_meters=settings.movement_distance_threshold_meters,
        stillstand_hours=settings.movement_stillstand_hours,
        stillstand_movement_meters=settings.movement_stillstand_movement_meters,
        alert_on_backfill=settings.movement_alert_on_backfill,
        away_distance_threshold_meters=settings.movement_away_distance_meters,
        owner_location_max_age_minutes=settings.owner_location_max_age_minutes,
        max_speed_kmh=settings.movement_max_speed_kmh,
        min_confidence=settings.movement_min_confidence,
    )

    now = dt.datetime.now(dt.timezone.utc)
    for location in latest_locations:
        device = devices.get(location.device_id)
        if device is None or device.is_primary or not device.away_alert_enabled:
            continue
        if _is_snoozed(device, now):
            logger.info("[device %s] Alerts snoozed - skipping away evaluation.", device.id)
            continue

        history = fetch_owner_device_location_history(conn, device.id, limit=2)
        previous = history[1] if len(history) > 1 else None
        if previous is None:
            if not settings.movement_alert_on_backfill:
                continue  # first-ever reading for this device - same backfill guard AirTags use
        else:
            previous_primary = primary_owner_device_location_near(conn, previous.recorded_at)
            if evaluate_device_away(previous, previous_primary, movement_cfg) is not None:
                continue  # already away last poll too - not a new "left without" event

        primary_location = _owner_location_for_away_check(
            cfg,
            conn,
            location.recorded_at,
            movement_cfg.owner_location_max_age_minutes,
            allow_live_fetch=allow_live_fetch,
        )
        away_distance = evaluate_device_away(location, primary_location, movement_cfg)
        if away_distance is None:
            logger.debug("[device %s] Not away from the primary device - no alert.", device.id)
            continue

        object_moved = previous is not None and is_object_displaced(
            location.lat,
            location.lon,
            location.horizontal_accuracy,
            previous.lat,
            previous.lon,
            previous.horizontal_accuracy,
            movement_cfg,
        )
        reason = "autonomous_movement" if object_moved else "left_behind"
        logger.info("[device %s] Away alert '%s' at %.0f m from the primary device.", device.id, reason, away_distance)
        record_alert(
            conn,
            DbAlert(
                reason=reason,
                distance_meters=away_distance,
                owner_device_id=device.id,
                owner_location_id=location.id,
            ),
        )
        if not _should_notify(settings, reason):
            logger.info("[device %s] '%s' recorded but push disabled in settings.", device.id, reason)
            continue
        current_primary_location = primary_owner_device_latest_location(conn)
        if device_already_reunited(location, current_primary_location, movement_cfg):
            logger.info("[device %s] '%s' not pushed - owner is already back near it.", device.id, reason)
            continue
        if reason == "left_behind" and _at_named_place(conn, location.lat, location.lon):
            logger.info("[device %s] '%s' not pushed - left at a named place.", device.id, reason)
            continue  # left at a known place (home, office, ...) - routine, not worth a push

        name = device.display_name or device.name
        address = get_or_fetch_geocode(conn, location.lat, location.lon).address
        owner_address = get_or_fetch_geocode(conn, primary_location.lat, primary_location.lon).address
        message = _away_message(
            name,
            reason,
            away_distance,
            location.lat,
            location.lon,
            location.recorded_at,
            address,
            primary_location.lat,
            primary_location.lon,
            primary_location.recorded_at,
            owner_address,
            cfg.display_timezone,
        )
        _send_object_notification(
            notifiers,
            device,
            _ALERT_TITLES[reason],
            message,
            data={"object_type": "device", "object_id": device.id},
        )
        logger.info("[device %s] '%s' push sent.", device.id, reason)


# Guards against two poll_once() calls racing each other - the scheduled
# background poll (scheduler.py) and a dashboard-triggered manual "refresh
# now" (web/app.py's /api/poll-now) run on different threads with no other
# coordination between them, and overlapping runs could interleave writes to
# the same Apple session file (account.to_json) or double-fire alerts.
_poll_lock = threading.Lock()


def poll_once(cfg: Config) -> bool:
    """Owner-device tracking and AirTag tracking are two independent Apple
    sessions (see owner_tracking.py's module docstring) - connecting only one
    of them must not stop the other from polling. _update_owner_devices() and
    _evaluate_device_away_alerts() both run unconditionally (the latter is a
    no-op without a primary device set); the AirTag session is only
    restored/polled if one has actually been connected via the dashboard.

    Returns False (and does nothing else) if another poll is already running -
    the caller can treat that the same as a completed poll, since the
    in-progress one will have produced equally fresh data by the time it's
    done."""
    if not _poll_lock.acquire(blocking=False):
        logger.info("Skipping poll - one is already in progress.")
        return False
    started = time.monotonic()
    logger.info("Poll started.")
    try:
        with get_conn(cfg.database_url) as conn:
            settings = get_settings(conn)
            notifiers = build_notifiers(cfg, conn)
            ha_publisher = build_ha_publisher(cfg, conn)
            try:
                owner_sync_ok = _update_owner_devices(cfg, conn, ha_publisher) is not False
                if owner_sync_ok:
                    _evaluate_device_away_alerts(cfg, conn, notifiers, settings)
                else:
                    _evaluate_device_away_alerts(cfg, conn, notifiers, settings, allow_live_fetch=False)

                if not is_connected(cfg):
                    logger.info("AirTag tracking not connected - skipping AirTag poll this cycle.")
                    return True

                if is_airtag_login_in_progress():
                    logger.info("AirTag Apple login in progress - skipping AirTag poll this cycle.")
                    return True

                airtag_sync = get_airtag_apple_sync_status(conn)
                if airtag_sync is not None and airtag_sync.reauth_required:
                    logger.info("AirTag Apple session requires re-authentication - skipping AirTag poll.")
                    return True

                account = restore_account(cfg)
                try:
                    if getattr(account, "login_state", LoginState.LOGGED_IN) != LoginState.LOGGED_IN:
                        now = dt.datetime.now(dt.timezone.utc)
                        set_airtag_apple_sync_status(
                            conn,
                            now,
                            "Apple-Sitzung abgelaufen – erneute Anmeldung mit 2FA erforderlich.",
                            reauth_required=True,
                        )
                        logger.warning("Restored AirTag Apple session is not logged in (state=%s).", account.login_state)
                        return True

                    airtags = list_airtags(conn, only_enabled=True)
                    logger.info("Polling %d enabled AirTag(s).", len(airtags))
                    auth_failed = False
                    last_error: str | None = None
                    for airtag in airtags:
                        try:
                            _poll_airtag(
                                cfg,
                                account,
                                airtag,
                                conn,
                                notifiers,
                                settings,
                                ha_publisher,
                                allow_live_owner_fetch=owner_sync_ok,
                            )
                        except (UnauthorizedError, InvalidCredentialsError, InvalidStateError) as exc:
                            auth_failed = True
                            now = dt.datetime.now(dt.timezone.utc)
                            set_airtag_apple_sync_status(conn, now, str(exc), reauth_required=True)
                            logger.warning(
                                "AirTag Apple session expired or requires re-authentication: %s",
                                exc,
                            )
                            break
                        except Exception as exc:
                            last_error = str(exc)
                            logger.exception("Poll failed for airtag '%s' (%s)", airtag.id, airtag.name)

                    now = dt.datetime.now(dt.timezone.utc)
                    if not auth_failed:
                        if getattr(account, "login_state", LoginState.LOGGED_IN) == LoginState.LOGGED_IN:
                            account.to_json(cfg.apple.store_path)  # tokens can rotate on any call
                            set_airtag_apple_sync_status(conn, now, last_error, reauth_required=False)
                        else:
                            set_airtag_apple_sync_status(
                                conn,
                                now,
                                "Apple-Sitzung abgelaufen – erneute Anmeldung mit 2FA erforderlich.",
                                reauth_required=True,
                            )
                finally:
                    close_airtag_account(account)
            finally:
                retention_days = getattr(settings, "history_retention_days", None)
                if retention_days:
                    try:
                        alerts_del, reports_del, locs_del = prune_old_history(
                            conn, retention_days
                        )
                        if alerts_del or reports_del or locs_del:
                            logger.info(
                                "Retention (%d d) pruned %d alert(s), %d report(s), %d owner location(s).",
                                retention_days,
                                alerts_del,
                                reports_del,
                                locs_del,
                            )
                    except Exception:
                        logger.exception("History retention pruning failed.")
                if ha_publisher is not None:
                    ha_publisher.close()
    finally:
        _poll_lock.release()
        logger.info("Poll finished in %.1fs.", time.monotonic() - started)
    return True


def _publish_airtag_to_ha(ha_publisher: HomeAssistantPublisher, airtag: AirtagRecord, latest: Report) -> None:
    try:
        ha_publisher.publish_airtag(
            airtag.id, airtag.name, latest.lat, latest.lon, latest.accuracy, latest.battery_level
        )
    except Exception:
        logger.exception("Failed to publish airtag '%s' to Home Assistant.", airtag.id)


def _poll_airtag(
    cfg: Config,
    account,
    airtag: AirtagRecord,
    conn,
    notifiers,
    settings: AppSettings,
    ha_publisher: HomeAssistantPublisher | None,
    *,
    allow_live_owner_fetch: bool = True,
) -> None:
    key = _load_key(cfg, conn, airtag.id)
    location_reports = account.fetch_location_history(key)

    if not location_reports:
        logger.info("[%s] No location reports returned this poll.", airtag.id)
        if ha_publisher is not None:
            persisted = fetch_reports(conn, airtag.id, limit=1)
            if persisted:
                _publish_airtag_to_ha(ha_publisher, airtag, persisted[-1])
        return

    reports = [
        Report(
            id=None,
            airtag_id=airtag.id,
            timestamp=lr.timestamp,
            lat=lr.latitude,
            lon=lr.longitude,
            accuracy=lr.horizontal_accuracy,
            confidence=lr.confidence,
            battery_level=_battery_level(lr.status),
        )
        for lr in location_reports
    ]
    reports.sort(key=lambda r: r.timestamp)

    movement_cfg = MovementConfig(
        distance_threshold_meters=settings.movement_distance_threshold_meters,
        stillstand_hours=settings.movement_stillstand_hours,
        stillstand_movement_meters=settings.movement_stillstand_movement_meters,
        alert_on_backfill=settings.movement_alert_on_backfill,
        away_distance_threshold_meters=settings.movement_away_distance_meters,
        owner_location_max_age_minutes=settings.owner_location_max_age_minutes,
        max_speed_kmh=settings.movement_max_speed_kmh,
        min_confidence=settings.movement_min_confidence,
    )

    # Flag reports whose implied speed from the last physically-plausible
    # (kept) report is impossible for an AirTag - a bad crowd-sourced
    # Bluetooth relay, not real movement (see movement.is_speed_outlier).
    # Done before insert, against a baseline that starts from what's already
    # in the DB, so a flagged report can never anchor the next comparison.
    baseline_reports = fetch_reports_before(conn, airtag.id, reports[0].timestamp)
    baseline = baseline_reports[-1] if baseline_reports else None
    flagged_reports = []
    for report in reports:
        outlier = is_speed_outlier(report, baseline, movement_cfg)
        flagged_reports.append(dataclasses.replace(report, is_outlier=outlier))
        if not outlier:
            baseline = report
    reports = flagged_reports

    was_empty = count_reports(conn, airtag.id) == 0
    newly_inserted = insert_reports(conn, reports)

    # Publish on every poll (same cadence as _update_owner_devices), even when
    # no brand-new report arrived - otherwise newly connected HA brokers stay
    # missing entities for quiet AirTags until the next crowd-sourced ping.
    if ha_publisher is not None:
        kept = [r for r in reports if not r.is_outlier]
        latest = max(kept, key=lambda r: r.timestamp) if kept else None
        if latest is None:
            persisted = fetch_reports(conn, airtag.id, limit=1)
            latest = persisted[-1] if persisted else None
        if latest is not None:
            _publish_airtag_to_ha(ha_publisher, airtag, latest)

    if not newly_inserted:
        logger.info("[%s] No new reports (all %d already known).", airtag.id, len(reports))
        return

    logger.info("[%s] Inserted %d new report(s).", airtag.id, len(newly_inserted))

    if was_empty and not settings.movement_alert_on_backfill:
        logger.info(
            "[%s] First-ever poll: skipping alerts for the %d backfilled report(s).",
            airtag.id,
            len(newly_inserted),
        )
    elif _is_snoozed(airtag):
        logger.info(
            "[%s] Alerts snoozed - skipping alert evaluation for %d new report(s).",
            airtag.id,
            len(newly_inserted),
        )
    else:
        all_prior: list[Report] | None = None
        prior_timestamps: list[dt.datetime] = []
        for report in newly_inserted:
            if report.is_outlier:
                logger.info(
                    "[%s] Report at %s flagged as a speed outlier - skipping alert evaluation.",
                    airtag.id,
                    report.timestamp,
                )
                continue
            if is_low_confidence(report, movement_cfg):
                logger.info(
                    "[%s] Report at %s has low confidence (%s) - skipping alert evaluation.",
                    airtag.id,
                    report.timestamp,
                    report.confidence,
                )
                continue

            if all_prior is None:
                all_prior = fetch_reports_before(conn, airtag.id, newly_inserted[-1].timestamp)
                prior_timestamps = [r.timestamp for r in all_prior]
            prior_reports = all_prior[: bisect.bisect_left(prior_timestamps, report.timestamp)]
            qualified_prior = [r for r in prior_reports if not is_low_confidence(r, movement_cfg)]
            alert = evaluate_movement(report, qualified_prior, movement_cfg)
            if alert is not None:
                logger.info("[%s] Movement alert '%s' (%.0f m).", airtag.id, alert.reason, alert.distance_meters)
                record_alert(
                    conn,
                    DbAlert(
                        airtag_id=airtag.id,
                        reason=alert.reason,
                        distance_meters=alert.distance_meters,
                        report_id=report.id,
                    ),
                )
                if _should_notify(settings, alert.reason):
                    address = get_or_fetch_geocode(conn, report.lat, report.lon).address
                    message = (
                        f"{airtag.name} hat sich um {alert.distance_meters:.0f} m bewegt.\n"
                        f"{format_location_line(report.lat, report.lon, report.timestamp, address, cfg.display_timezone)}"
                    )
                    _send_object_notification(
                        notifiers,
                        airtag,
                        _ALERT_TITLES[alert.reason],
                        message,
                        data={"object_type": "airtag", "object_id": airtag.id},
                    )
                    logger.info("[%s] '%s' push sent.", airtag.id, alert.reason)
                else:
                    logger.info("[%s] '%s' recorded but push disabled in settings.", airtag.id, alert.reason)

            if is_airtag_low_battery(report) and (
                not qualified_prior or not is_airtag_low_battery(qualified_prior[-1])
            ):
                logger.info("[%s] Low-battery alert (%s).", airtag.id, report.battery_level)
                record_alert(
                    conn,
                    DbAlert(
                        airtag_id=airtag.id,
                        reason="low_battery",
                        distance_meters=0.0,
                        report_id=report.id,
                    ),
                )
                if _should_notify(settings, "low_battery"):
                    battery_label = {"low": "Niedrig", "very_low": "Sehr niedrig"}.get(
                        report.battery_level or "", report.battery_level or ""
                    )
                    address = get_or_fetch_geocode(conn, report.lat, report.lon).address
                    low_msg = (
                        f"Der Batteriestand von {airtag.name} ist niedrig ({battery_label}).\n"
                        f"{format_location_line(report.lat, report.lon, report.timestamp, address, cfg.display_timezone)}"
                    )
                    _send_object_notification(
                        notifiers,
                        airtag,
                        _ALERT_TITLES["low_battery"],
                        low_msg,
                        data={"object_type": "airtag", "object_id": airtag.id},
                    )
                else:
                    logger.info("[%s] 'low_battery' recorded but push disabled in settings.", airtag.id)

            if not airtag.away_alert_enabled:
                continue

            # Deliberately *not* gated on `alert` above - a stationary AirTag
            # (no movement alert) must still be checked against the owner's
            # position, or "you left it behind" could never be detected (see
            # CLAUDE.md's "you left it" vs "it left you" constraint).
            owner_location = _owner_location_for_away_check(
                cfg,
                conn,
                report.timestamp,
                movement_cfg.owner_location_max_age_minutes,
                allow_live_fetch=allow_live_owner_fetch,
            )
            away_distance = evaluate_away(report, owner_location, movement_cfg)
            if away_distance is None:
                logger.debug("[%s] Report at %s not away from the owner - no alert.", airtag.id, report.timestamp)
                continue

            if qualified_prior:
                # AirTags report sporadically, so several new reports often
                # arrive together (or across polls within minutes of each
                # other) describing the same ongoing "away" episode, not a
                # fresh one each time - only alert on the transition *into*
                # away, same as _evaluate_device_away_alerts does for owner
                # devices. Without this, each new report in a catch-up burst
                # re-notified on its own.
                previous_report = qualified_prior[-1]
                previous_owner_location = primary_owner_device_location_near(conn, previous_report.timestamp)
                if evaluate_away(previous_report, previous_owner_location, movement_cfg) is not None:
                    logger.debug("[%s] Already away as of the previous report - not a new event.", airtag.id)
                    continue  # already away as of the last report too - not a new event

            object_moved = bool(qualified_prior) and is_object_displaced(
                report.lat,
                report.lon,
                effective_accuracy(report),
                qualified_prior[-1].lat,
                qualified_prior[-1].lon,
                effective_accuracy(qualified_prior[-1]),
                movement_cfg,
            )
            reason = "autonomous_movement" if object_moved else "left_behind"
            logger.info("[%s] Away alert '%s' at %.0f m from the owner.", airtag.id, reason, away_distance)
            record_alert(
                conn,
                DbAlert(
                    airtag_id=airtag.id,
                    reason=reason,
                    distance_meters=away_distance,
                    report_id=report.id,
                ),
            )
            if not _should_notify(settings, reason):
                logger.info("[%s] '%s' recorded but push disabled in settings.", airtag.id, reason)
                continue
            if owner_already_reunited(report, primary_owner_device_latest_location(conn), movement_cfg):
                logger.info("[%s] '%s' not pushed - owner is already back near it.", airtag.id, reason)
                continue
            if reason == "left_behind" and _at_named_place(conn, report.lat, report.lon):
                logger.info("[%s] '%s' not pushed - left at a named place.", airtag.id, reason)
                continue  # left at a known place (home, office, ...) - routine, not worth a push

            address = get_or_fetch_geocode(conn, report.lat, report.lon).address
            owner_address = get_or_fetch_geocode(conn, owner_location.lat, owner_location.lon).address
            away_message = _away_message(
                airtag.name,
                reason,
                away_distance,
                report.lat,
                report.lon,
                report.timestamp,
                address,
                owner_location.lat,
                owner_location.lon,
                owner_location.recorded_at,
                owner_address,
                cfg.display_timezone,
            )
            _send_object_notification(
                notifiers,
                airtag,
                _ALERT_TITLES[reason],
                away_message,
                data={"object_type": "airtag", "object_id": airtag.id},
            )
            logger.info("[%s] '%s' push sent.", airtag.id, reason)

    _geocode_new_points(conn, [(r.lat, r.lon) for r in newly_inserted if not r.is_outlier])
