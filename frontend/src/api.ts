export interface Airtag {
  id: string
  name: string
  has_key: boolean
  icon: string | null
  color: string | null
  // Whether this AirTag raises a "moved without you" alert - mirrors
  // OwnerDevice's own away_alert_enabled. See AirtagDetail.tsx.
  away_alert_enabled: boolean
  // False = hidden (not polled/listed), key and history kept. Settings ->
  // Apple-Konten -> Eigene Geräte toggles it, mirroring OwnerDevice.enabled.
  enabled: boolean
  alerts_snoozed_until: string | null
  notify_telegram: boolean
  notify_webpush: boolean
}

export interface Report {
  id: number
  timestamp: string
  lat: number
  lon: number
  accuracy: number | null
  confidence: number | null
  // "full" | "medium" | "low" | "very_low" - decoded from FindMy.py's status
  // byte in tracker.py, see format.ts's AIRTAG_BATTERY_LABELS.
  battery_level: string | null
}

export interface ReportStay {
  anchor_id: number
  start: string
  end: string
  count: number
  lat: number
  lon: number
  label: string | null
  place_id: number | null
  battery_level: string | null
}

export interface ReportHistory {
  raw: Report[]
  stays: ReportStay[]
}

export interface Status {
  airtag_id: string
  airtag_name: string
  last_report: { timestamp: string; lat: number; lon: number; battery_level: string | null } | null
  last_alert: { reason: string; timestamp: string } | null
  poll_interval_minutes: number
}

export interface AppSettings {
  polling_interval_minutes: number
  movement_distance_threshold_meters: number
  movement_stillstand_hours: number
  movement_stillstand_movement_meters: number
  movement_alert_on_backfill: boolean
  movement_away_distance_meters: number
  owner_location_max_age_minutes: number
  movement_max_speed_kmh: number
  history_cluster_radius_meters: number
  color_palette: 'vivid' | 'pastel' | 'pastel_white'
  map_tile_provider: 'auto' | 'osm'
  notify_on_distance_threshold: boolean
  notify_on_stillstand_movement: boolean
  // Split from a single notify_on_moved_without_owner - left_behind (you
  // moved away from a stationary object, routine) and autonomous_movement
  // (the object moved on its own, the actual signal this app exists to
  // catch) are independently toggleable. See CLAUDE.md.
  notify_on_left_behind: boolean
  notify_on_autonomous_movement: boolean
  // FindMy.py report confidence (1-3) below which an AirTag report never
  // drives an alert; 1 = off. See movement.is_low_confidence.
  movement_min_confidence: number
  // Optional rolling retention window in days (null = keep history forever).
  history_retention_days: number | null
  notify_on_low_battery: boolean
}

export interface OwnerDevice {
  id: string
  name: string
  device_type: string
  enabled: boolean
  is_primary: boolean
  // User-chosen name/icon/color, mirroring Airtag's - null means "unset":
  // display_name falls back to `name` (the Apple-synced technical name),
  // icon/color fall back to the derived glyph/hash-color. See deviceLabel().
  display_name: string | null
  icon: string | null
  color: string | null
  // Whether this device raises a "you left without it" alert - mirrors
  // Airtag's own away_alert_enabled. Ignored while this device is primary
  // (see AirtagDetail.tsx/DeviceDetail.tsx).
  away_alert_enabled: boolean
  alerts_snoozed_until: string | null
  notify_telegram: boolean
  notify_webpush: boolean
  // Only present on GET /api/owner-devices (not on the rename/enable/primary/
  // appearance mutation responses) - whether this device was present in the
  // background poller's most recent *successful* Apple sync. False means
  // Apple stopped listing it (e.g. removed from iCloud/Find My) - treat a
  // missing value the same as true (unknown yet, not flagged).
  on_account?: boolean
  last_alert?: { reason: string; timestamp: string } | null
}

export interface OwnerLocation {
  device_id: string
  // Only present on /api/owner-device-locations (a per-device history entry
  // already has its device context from the panel showing it).
  name?: string
  icon?: string | null
  color?: string | null
  recorded_at: string
  lat: number
  lon: number
  horizontal_accuracy: number | null
  // 0.0-1.0 fraction from pyicloud's AppleDevice, or null (e.g. Macs don't
  // report one). battery_status is Apple's raw "Charging"/"NotCharging"/
  // "Unplugged" string - see format.ts's formatDeviceBattery.
  battery_level: number | null
  battery_status: string | null
  // Whether *this* fix's own Apple response actually included a battery
  // reading - false means battery_level/battery_status above were carried
  // forward from a previous fix (or, with none yet, are just null) by
  // db.py's record_owner_device_location. Lets the history list show which
  // readings are real vs. inherited, for later visualization (a
  // battery-over-time chart shouldn't treat a filled gap as a real sample).
  battery_reported: boolean
}

export interface LocationStay {
  anchor_recorded_at: string
  start: string
  end: string
  count: number
  lat: number
  lon: number
  label: string | null
  place_id: number | null
  battery_level: number | null
  battery_status: string | null
  battery_reported: boolean
}

export interface LocationHistory {
  raw: OwnerLocation[]
  stays: LocationStay[]
}

export interface TimelineVisit {
  object_type: 'airtag' | 'device'
  object_id: string
  object_name: string
  object_icon: string | null
  object_color: string | null
  // Only set for object_type 'device' (an Apple device_type like "iPhone"/
  // "Mac") - DeviceAvatar needs it to guess a default icon; null for airtags.
  object_device_type: string | null
  // Exactly one of these is set, matching object_type - lets a click on this
  // visit deep-link into the same selectedReportId/selectedLocationKey
  // navigation AirtagDetail/DeviceDetail already use (see MapCard.tsx).
  anchor_id: number | null
  anchor_recorded_at: string | null
  start: string
  end: string
  count: number
  lat: number
  lon: number
  label: string | null
  // Raw Nominatim fields behind `label` (see stays.py's resolve_label) -
  // shown as a subtitle so a visit reads like Google Timeline's "place name
  // + address" pair even when there's no geofence/correction for it yet.
  address: string | null
  poi_name: string | null
  place_id: number | null
}

export interface Timeline {
  visits: TimelineVisit[]
}

/** Every tracked AirTag's and enabled owner device's stays, merged
 * newest-first - see GET /api/timeline. `days` narrows to the last N days;
 * omitted means all available history (the default). */
export async function getTimeline(days?: number | null): Promise<Timeline> {
  const query = days != null ? `?days=${days}` : ''
  return (await apiFetch(`/api/timeline${query}`)).json()
}

export interface AlertEntry {
  id: number
  timestamp: string
  reason: string
  distance_meters: number
  object_type: 'airtag' | 'device'
  object_id: string
  object_name: string
  object_icon: string | null
  object_color: string | null
  object_device_type: string | null
  lat: number | null
  lon: number | null
  anchor_id: number | null
  anchor_recorded_at: string | null
  anchor_timestamp: string | null
}

export async function getAlerts(days?: number | null): Promise<{ alerts: AlertEntry[] }> {
  const query = days != null ? `?days=${days}` : ''
  return (await apiFetch(`/api/alerts${query}`)).json()
}

export interface AppleTwoFactorMethod {
  index: number
  kind: 'trusted_device' | 'sms' | 'unknown'
  phone_number: string | null
}

export interface AppleLoginResult {
  requires_2fa: boolean
  methods: AppleTwoFactorMethod[]
}

export class ApiError extends Error {}

// A hung request (server unreachable, or a response that never arrives) would
// otherwise leave a caller awaiting forever - App.tsx's offline detection
// needs every call to eventually settle so it can distinguish "the server
// said no" (a normal ApiError) from "the server isn't answering at all".
const REQUEST_TIMEOUT_MS = 10_000

// poll-now (below) runs a live, synchronous Apple poll server-side (all
// AirTags plus every enabled owner device) instead of a plain DB read, so it
// routinely takes longer than REQUEST_TIMEOUT_MS under perfectly normal
// conditions. Using the default timeout for it used to abort the request
// client-side while the server was still busy with that same poll, and
// App.tsx's handleManualRefresh immediately followed up with a fullRefresh()
// that then raced the still-running poll and occasionally timed out too -
// surfacing the offline banner on a manual refresh even though the server
// was reachable the whole time, something the passive background tick never
// triggers since it never calls poll-now.
const POLL_NOW_TIMEOUT_MS = 60_000

// Interactive Apple SRP/2FA handshakes (plus pyicloud HSA2 bridge startup)
// routinely exceed the 10 s default timeout.
const APPLE_AUTH_TIMEOUT_MS = 45_000

async function apiFetch(path: string, init?: RequestInit, timeoutMs = REQUEST_TIMEOUT_MS): Promise<Response> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), timeoutMs)
  const headers = new Headers(init?.headers)
  if (init?.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  let res: Response
  try {
    res = await fetch(path, {
      ...init,
      headers,
      signal: controller.signal,
    })
  } finally {
    window.clearTimeout(timeout)
  }
  if (res.status === 401) {
    window.location.href = '/login'
    // Never resolves - the redirect above takes over the page.
    return new Promise<Response>(() => {})
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(body.detail || `HTTP ${res.status}`)
  }
  return res
}

/** Cheap reachability probe against the public, DB-backed /health route (see
 * web/app.py) - used by App.tsx's offline banner to detect the server coming
 * back without re-fetching every AirTag/device/settings endpoint on every
 * check while it's still down. */
export async function ping(): Promise<void> {
  await apiFetch('/health')
}

/** Triggers an immediate full poll (AirTags + owner devices), independent of
 * the scheduled background interval - see tracker.poll_once via
 * POST /api/poll-now. Callers should re-fetch the usual data endpoints
 * afterwards to pick up whatever this just wrote. */
export async function pollNow(): Promise<void> {
  await apiFetch('/api/poll-now', { method: 'POST' }, POLL_NOW_TIMEOUT_MS)
}

export async function getAirtags(): Promise<Airtag[]> {
  return (await apiFetch('/api/airtags')).json()
}

export async function createAirtag(name: string): Promise<Airtag> {
  return (await apiFetch('/api/airtags', { method: 'POST', body: JSON.stringify({ name }) })).json()
}

export async function renameAirtag(id: string, name: string): Promise<{ id: string; name: string }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    })
  ).json()
}

export async function deleteAirtag(id: string): Promise<void> {
  await apiFetch(`/api/airtags/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

/** Sets ObjectsList.tsx's AirTag display order - mirrors reorderOwnerDevices/
 * db.py's set_airtags_order. Send the whole current list on every reorder. */
export async function reorderAirtags(airtagIds: string[]): Promise<void> {
  await apiFetch('/api/airtags/order', {
    method: 'PUT',
    body: JSON.stringify({ airtag_ids: airtagIds }),
  })
}

export async function setAirtagAppearance(
  id: string,
  icon: string | null,
  color: string | null,
): Promise<{ id: string; icon: string | null; color: string | null }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}/appearance`, {
      method: 'PATCH',
      body: JSON.stringify({ icon, color }),
    })
  ).json()
}

export async function setAirtagEnabled(id: string, enabled: boolean): Promise<{ id: string; enabled: boolean }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}/enabled`, {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    })
  ).json()
}

export async function setAirtagAwayAlertEnabled(
  id: string,
  enabled: boolean,
): Promise<{ id: string; away_alert_enabled: boolean }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}/away-alert`, {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    })
  ).json()
}

export async function setAirtagSnooze(
  id: string,
  durationMinutes: number | null,
): Promise<{ id: string; alerts_snoozed_until: string | null }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}/snooze`, {
      method: 'PATCH',
      body: JSON.stringify({ duration_minutes: durationMinutes }),
    })
  ).json()
}

export async function setAirtagNotificationChannels(
  id: string,
  notifyTelegram: boolean,
  notifyWebpush: boolean,
): Promise<{ id: string; notify_telegram: boolean; notify_webpush: boolean }> {
  return (
    await apiFetch(`/api/airtags/${encodeURIComponent(id)}/notifications`, {
      method: 'PATCH',
      body: JSON.stringify({ notify_telegram: notifyTelegram, notify_webpush: notifyWebpush }),
    })
  ).json()
}

export async function setAirtagKeyB64(id: string, privateKeyB64: string): Promise<void> {
  await apiFetch(`/api/airtags/${encodeURIComponent(id)}/key`, {
    method: 'POST',
    body: JSON.stringify({ private_key_b64: privateKeyB64 }),
  })
}

export async function setAirtagKeyJson(id: string, accessoryJson: unknown): Promise<void> {
  await apiFetch(`/api/airtags/${encodeURIComponent(id)}/key`, {
    method: 'POST',
    body: JSON.stringify({ accessory_json: accessoryJson }),
  })
}

export async function deleteAirtagKey(id: string): Promise<void> {
  await apiFetch(`/api/airtags/${encodeURIComponent(id)}/key`, { method: 'DELETE' })
}

export async function getReports(airtagId: string, limit = 500): Promise<ReportHistory> {
  return (
    await apiFetch(`/api/reports?airtag_id=${encodeURIComponent(airtagId)}&limit=${limit}`)
  ).json()
}

export function airtagExportUrl(airtagId: string, format: 'csv' | 'gpx', days?: number | null): string {
  const daysParam = days != null ? `&days=${days}` : ''
  return `/api/reports/export?airtag_id=${encodeURIComponent(airtagId)}&format=${format}${daysParam}`
}

export function ownerDeviceExportUrl(deviceId: string, format: 'csv' | 'gpx', days?: number | null): string {
  const daysParam = days != null ? `&days=${days}` : ''
  return `/api/owner-devices/history/export?device_id=${encodeURIComponent(deviceId)}&format=${format}${daysParam}`
}

export async function getStatus(airtagId: string): Promise<Status> {
  return (await apiFetch(`/api/status?airtag_id=${encodeURIComponent(airtagId)}`)).json()
}

export async function getStatuses(): Promise<Record<string, Status>> {
  return (await apiFetch('/api/statuses')).json()
}

export async function getAddress(lat: number, lon: number): Promise<string | null> {
  const res = await apiFetch(`/api/geocode?lat=${lat}&lon=${lon}`)
  const data: { address: string | null } = await res.json()
  return data.address
}

export interface AddressSearchResult {
  display_name: string
  lat: number
  lon: number
}

export async function searchAddress(query: string): Promise<AddressSearchResult[]> {
  return (await apiFetch(`/api/geocode/search?q=${encodeURIComponent(query)}`)).json()
}

/** Road-following geometry for a trail's points (see useRoutedTrail.ts) -
 * null if OSRM couldn't route them (too many points, request failure), in
 * which case the caller falls back to the straight-line points itself. */
export async function getRoute(points: [number, number][]): Promise<[number, number][] | null> {
  const res = await apiFetch('/api/route', { method: 'POST', body: JSON.stringify({ points }) })
  const data: { points: [number, number][] | null } = await res.json()
  return data.points
}

export async function getSettings(): Promise<AppSettings> {
  return (await apiFetch('/api/settings')).json()
}

export async function updateSettings(settings: AppSettings): Promise<AppSettings> {
  return (
    await apiFetch('/api/settings', { method: 'PUT', body: JSON.stringify(settings) })
  ).json()
}

export async function getOwnerDevices(): Promise<OwnerDevice[]> {
  return (await apiFetch('/api/owner-devices')).json()
}

export async function setOwnerDeviceEnabled(id: string, enabled: boolean): Promise<OwnerDevice> {
  // device_id travels in the body, not the URL path - Apple's device ids can
  // contain a literal "/" (they're opaque base64-ish blobs), which breaks
  // path-based routing even when percent-encoded, since ASGI/proxy layers
  // decode "%2F" back into a delimiter before routing ever sees it.
  return (
    await apiFetch('/api/owner-devices', {
      method: 'PUT',
      body: JSON.stringify({ device_id: id, enabled }),
    })
  ).json()
}

export async function setOwnerDevicePrimary(id: string): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/primary', {
      method: 'PUT',
      body: JSON.stringify({ device_id: id }),
    })
  ).json()
}

export async function clearOwnerDevicePrimary(): Promise<void> {
  await apiFetch('/api/owner-devices/primary', { method: 'DELETE' })
}

/** Sets ObjectsList.tsx's device display order - see db.py's
 * set_owner_devices_order. Send the whole current (enabled-only) list on
 * every reorder, not just a single move. */
export async function reorderOwnerDevices(deviceIds: string[]): Promise<void> {
  await apiFetch('/api/owner-devices/order', {
    method: 'PUT',
    body: JSON.stringify({ device_ids: deviceIds }),
  })
}

export async function renameOwnerDevice(id: string, displayName: string | null): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/rename', {
      method: 'PATCH',
      body: JSON.stringify({ device_id: id, display_name: displayName }),
    })
  ).json()
}

export async function setOwnerDeviceAppearance(
  id: string,
  icon: string | null,
  color: string | null,
): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/appearance', {
      method: 'PATCH',
      body: JSON.stringify({ device_id: id, icon, color }),
    })
  ).json()
}

export async function setOwnerDeviceAwayAlertEnabled(id: string, enabled: boolean): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/away-alert', {
      method: 'PATCH',
      body: JSON.stringify({ device_id: id, enabled }),
    })
  ).json()
}

export async function setOwnerDeviceSnooze(
  id: string,
  durationMinutes: number | null,
): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/snooze', {
      method: 'PATCH',
      body: JSON.stringify({ device_id: id, duration_minutes: durationMinutes }),
    })
  ).json()
}

export async function setOwnerDeviceNotificationChannels(
  id: string,
  notifyTelegram: boolean,
  notifyWebpush: boolean,
): Promise<OwnerDevice> {
  return (
    await apiFetch('/api/owner-devices/notifications', {
      method: 'PATCH',
      body: JSON.stringify({ device_id: id, notify_telegram: notifyTelegram, notify_webpush: notifyWebpush }),
    })
  ).json()
}

export async function getOwnerDeviceLocations(): Promise<OwnerLocation[]> {
  return (await apiFetch('/api/owner-device-locations')).json()
}

export async function getOwnerDeviceHistory(id: string, limit = 200): Promise<LocationHistory> {
  return (
    await apiFetch(
      `/api/owner-devices/history?device_id=${encodeURIComponent(id)}&limit=${limit}`,
    )
  ).json()
}

export async function playOwnerDeviceSound(id: string): Promise<void> {
  await apiFetch('/api/owner-devices/play-sound', {
    method: 'POST',
    body: JSON.stringify({ device_id: id }),
  })
}

export async function getAppleStatus(): Promise<{
  connected: boolean
  reauth_required: boolean
  last_sync_error: string | null
}> {
  return (await apiFetch('/api/apple/status')).json()
}

export async function appleLogin(email: string, password: string): Promise<AppleLoginResult> {
  return (
    await apiFetch(
      '/api/apple/login',
      { method: 'POST', body: JSON.stringify({ email, password }) },
      APPLE_AUTH_TIMEOUT_MS,
    )
  ).json()
}

export async function appleSelectTwoFactorMethod(methodIndex: number): Promise<void> {
  await apiFetch(
    '/api/apple/2fa/select',
    {
      method: 'POST',
      body: JSON.stringify({ method_index: methodIndex }),
    },
    APPLE_AUTH_TIMEOUT_MS,
  )
}

export async function appleSubmitTwoFactorCode(code: string): Promise<void> {
  await apiFetch(
    '/api/apple/2fa/submit',
    { method: 'POST', body: JSON.stringify({ code }) },
    APPLE_AUTH_TIMEOUT_MS,
  )
}

export async function appleCancelLogin(): Promise<void> {
  await apiFetch('/api/apple/cancel', { method: 'POST' })
}

export async function appleImportSession(sessionJson: unknown): Promise<void> {
  await apiFetch('/api/apple/session', {
    method: 'POST',
    body: JSON.stringify({ session_json: sessionJson }),
  })
}

export async function appleDisconnect(): Promise<void> {
  await apiFetch('/api/apple', { method: 'DELETE' })
}

export async function getOwnerAppleStatus(): Promise<{
  connected: boolean
  apple_id: string | null
  primary_device_id: string | null
  primary_device_name: string | null
  // The most recent background poll's live Apple call failure (a lapsed
  // session, a transient network error, ...), if any - cleared again on the
  // next successful sync.
  last_sync_error: string | null
  reauth_required: boolean
  // Current Family Sharing filter, settable via ownerAppleSetIncludeFamily
  // without a re-login - see owner_tracking.set_include_family.
  include_family_devices: boolean
}> {
  return (await apiFetch('/api/apple/owner/status')).json()
}

export async function ownerAppleLogin(
  appleId: string,
  password: string,
  includeFamily = false,
): Promise<AppleLoginResult> {
  return (
    await apiFetch(
      '/api/apple/owner/login',
      {
        method: 'POST',
        body: JSON.stringify({ apple_id: appleId, password, include_family: includeFamily }),
      },
      APPLE_AUTH_TIMEOUT_MS,
    )
  ).json()
}

export async function ownerAppleSubmitTwoFactorCode(code: string): Promise<void> {
  await apiFetch(
    '/api/apple/owner/2fa/submit',
    { method: 'POST', body: JSON.stringify({ code }) },
    APPLE_AUTH_TIMEOUT_MS,
  )
}

export async function ownerAppleCancelLogin(): Promise<void> {
  await apiFetch('/api/apple/owner/cancel', { method: 'POST' })
}

export async function ownerAppleDisconnect(): Promise<void> {
  await apiFetch('/api/apple/owner', { method: 'DELETE' })
}

export async function ownerAppleSetIncludeFamily(includeFamily: boolean): Promise<void> {
  await apiFetch('/api/apple/owner/family', {
    method: 'PATCH',
    body: JSON.stringify({ include_family: includeFamily }),
  })
}

export interface TelegramStatus {
  connected: boolean
  chat_id: string | null
  bot_commands_enabled: boolean
}

export async function getTelegramStatus(): Promise<TelegramStatus> {
  return (await apiFetch('/api/notifications/telegram')).json()
}

export async function setTelegramCredentials(botToken: string, chatId: string): Promise<TelegramStatus> {
  return (
    await apiFetch('/api/notifications/telegram', {
      method: 'POST',
      body: JSON.stringify({ bot_token: botToken, chat_id: chatId }),
    })
  ).json()
}

export async function deleteTelegramCredentials(): Promise<void> {
  await apiFetch('/api/notifications/telegram', { method: 'DELETE' })
}

export async function enableTelegramCommands(): Promise<void> {
  await apiFetch('/api/notifications/telegram/commands', { method: 'POST' })
}

export async function disableTelegramCommands(): Promise<void> {
  await apiFetch('/api/notifications/telegram/commands', { method: 'DELETE' })
}

export interface CartoStatus {
  connected: boolean
  // Unlike TelegramStatus/MqttStatus, this does carry the plaintext secret -
  // see GET /api/maps/carto's docstring for why (the browser, not the
  // backend, is what actually uses it, to build Leaflet tile URLs).
  api_key: string | null
}

export async function getCartoStatus(): Promise<CartoStatus> {
  return (await apiFetch('/api/maps/carto')).json()
}

export async function setCartoApiKey(apiKey: string): Promise<CartoStatus> {
  return (
    await apiFetch('/api/maps/carto', {
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    })
  ).json()
}

export async function deleteCartoApiKey(): Promise<void> {
  await apiFetch('/api/maps/carto', { method: 'DELETE' })
}

export interface MqttStatus {
  connected: boolean
  host: string | null
  port: number | null
  username: string | null
  use_tls: boolean
}

export async function getMqttStatus(): Promise<MqttStatus> {
  return (await apiFetch('/api/notifications/mqtt')).json()
}

export async function setMqttSettings(
  host: string,
  port: number,
  username: string,
  password: string,
  useTls: boolean,
): Promise<MqttStatus> {
  return (
    await apiFetch('/api/notifications/mqtt', {
      method: 'POST',
      body: JSON.stringify({
        host,
        port,
        username: username || null,
        password: password || null,
        use_tls: useTls,
      }),
    })
  ).json()
}

export async function deleteMqttSettings(): Promise<void> {
  await apiFetch('/api/notifications/mqtt', { method: 'DELETE' })
}

export interface NotificationTestResult {
  channel: string
  ok: boolean
  error?: string
}

export async function testNotifications(): Promise<{ results: NotificationTestResult[] }> {
  return (await apiFetch('/api/notifications/test', { method: 'POST' })).json()
}

export interface HaTokenStatus {
  configured: boolean
  created_at: string | null
}

export async function getHaTokenStatus(): Promise<HaTokenStatus> {
  return (await apiFetch('/api/ha/token/status')).json()
}

export async function generateHaToken(): Promise<{ token: string }> {
  return (await apiFetch('/api/ha/token', { method: 'POST' })).json()
}

export async function revokeHaToken(): Promise<void> {
  await apiFetch('/api/ha/token', { method: 'DELETE' })
}

export async function getVapidPublicKey(): Promise<string | null> {
  try {
    const res = await apiFetch('/api/push/vapid-public-key')
    return (await res.json()).publicKey
  } catch {
    return null
  }
}

export async function subscribePush(subscription: PushSubscription): Promise<void> {
  await apiFetch('/api/push/subscribe', { method: 'POST', body: JSON.stringify(subscription.toJSON()) })
}

export async function unsubscribePush(subscription: PushSubscription): Promise<void> {
  await apiFetch('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint: subscription.endpoint }) })
}

export interface Place {
  id: number
  name: string
  lat: number
  lon: number
  radius_meters: number
}

export async function getPlaces(): Promise<Place[]> {
  return (await apiFetch('/api/places')).json()
}

export async function createPlace(input: {
  name: string
  lat: number
  lon: number
  radius_meters: number
}): Promise<Place> {
  return (await apiFetch('/api/places', { method: 'POST', body: JSON.stringify(input) })).json()
}

export async function updatePlace(
  id: number,
  input: { name: string; lat: number; lon: number; radius_meters: number },
): Promise<Place> {
  return (
    await apiFetch(`/api/places/${id}`, { method: 'PUT', body: JSON.stringify(input) })
  ).json()
}

export async function deletePlace(id: number): Promise<void> {
  await apiFetch(`/api/places/${id}`, { method: 'DELETE' })
}

export async function setGeocodeCorrection(
  lat: number,
  lon: number,
  correctedName: string,
): Promise<void> {
  await apiFetch('/api/geocode/correction', {
    method: 'PUT',
    body: JSON.stringify({ lat, lon, corrected_name: correctedName }),
  })
}

export async function clearGeocodeCorrection(lat: number, lon: number): Promise<void> {
  await apiFetch(`/api/geocode/correction?lat=${lat}&lon=${lon}`, { method: 'DELETE' })
}
