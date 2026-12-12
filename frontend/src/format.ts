export function formatRelative(iso: string): string {
  const diffMs = Date.now() - new Date(iso).getTime()
  const minutes = Math.round(diffMs / 60000)
  if (minutes < 1) return 'gerade eben'
  if (minutes < 60) return `vor ${minutes} Minute${minutes === 1 ? '' : 'n'}`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `vor ${hours} Stunde${hours === 1 ? '' : 'n'}`
  const days = Math.round(hours / 24)
  if (days < 7) return `vor ${days} Tag${days === 1 ? '' : 'en'}`
  return new Date(iso).toLocaleDateString()
}

/** formatRelative()'s output reads correctly lowercase mid-sentence (e.g.
 * "Zuletzt gesehen vor 5 Minuten"); capitalize it when shown standalone. */
export function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** "14:03–15:47" for a multi-point history cluster (see clustering.ts) that
 * stayed within the same day, or "14.9.2026 23:50 – 15.9.2026 00:12" when a
 * stay straddled midnight - callers pass the two timestamps in chronological
 * order regardless of which array direction they came from (Report vs
 * OwnerLocation, see CLAUDE.md). */
export function formatClusterRange(earliestIso: string, latestIso: string): string {
  const earliest = new Date(earliestIso)
  const latest = new Date(latestIso)
  const time = (d: Date) => d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (earliest.toDateString() === latest.toDateString()) {
    return `${time(earliest)}–${time(latest)}`
  }
  const dateTime = (d: Date) => `${d.toLocaleDateString()} ${time(d)}`
  return `${dateTime(earliest)} – ${dateTime(latest)}`
}

/** Day heading for a date-grouped list (TimelinePage's "Google Timeline"
 * style feed) - "Heute"/"Gestern" for the two most recent days, otherwise a
 * full weekday + date so a scroll further back still reads unambiguously. */
export function formatDayHeading(iso: string): string {
  const date = new Date(iso)
  const today = new Date()
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const diffDays = Math.round((startOfDay(today) - startOfDay(date)) / 86_400_000)
  if (diffDays === 0) return 'Heute'
  if (diffDays === 1) return 'Gestern'
  return date.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
}

/** Human-readable labels for Alert.reason values from the backend
 * (airtag_sentry/movement.py / tracker.py). */
export const ALERT_REASON_LABELS: Record<string, string> = {
  distance_threshold: 'Bewegung',
  stillstand_movement: 'Bewegung nach Stillstand',
  left_behind: 'Zurückgelassen',
  autonomous_movement: 'Eigenständige Bewegung',
  low_battery: 'Batteriestand niedrig',
}

export function formatAlertReason(reason: string): string {
  return ALERT_REASON_LABELS[reason] ?? reason
}

/** The name to show for an owner device: its user-chosen display_name, or -
 * if unset - the Apple-synced technical name (see rename_owner_device). */
export function deviceLabel(device: { name: string; display_name: string | null }): string {
  return device.display_name ?? device.name
}

/** Human-readable labels for Report.battery_level values from the backend
 * (FindMy.py's status byte, decoded in tracker.py). */
export const AIRTAG_BATTERY_LABELS: Record<string, string> = {
  full: 'Voll',
  medium: 'Mittel',
  low: 'Niedrig',
  very_low: 'Sehr niedrig',
}

export function formatAirtagBattery(level: string): string {
  return AIRTAG_BATTERY_LABELS[level] ?? level
}

/** Whether a battery reading is low enough to call out visually - AirTags'
 * qualitative "low"/"very_low" levels, or an owner device below 20%. */
export function isLowBattery(level: string | number): boolean {
  return typeof level === 'number' ? level < 0.2 : level === 'low' || level === 'very_low'
}

/** OwnerLocation.battery_level is a 0.0-1.0 fraction (pyicloud); battery_status
 * is Apple's raw charging-state string, appended when it's actually charging. */
export function formatDeviceBattery(level: number, status: string | null): string {
  const percent = `${Math.round(level * 100)} %`
  return status === 'Charging' ? `${percent} (lädt)` : percent
}

/** Compact human-readable dwell duration (e.g. "45 Min.", "2 Std. 15 Min."). */
export function formatDuration(ms: number): string {
  const totalMinutes = Math.max(0, Math.round(ms / 60_000))
  if (totalMinutes < 60) return `${totalMinutes} Min.`
  const totalHours = Math.floor(totalMinutes / 60)
  const mins = totalMinutes % 60
  if (totalHours < 24) {
    return mins > 0 ? `${totalHours} Std. ${mins} Min.` : `${totalHours} Std.`
  }
  const days = Math.floor(totalHours / 24)
  const hours = totalHours % 24
  return hours > 0 ? `${days} ${days === 1 ? 'Tag' : 'Tage'} ${hours} Std.` : `${days} ${days === 1 ? 'Tag' : 'Tage'}`
}

/** Formats an active snooze timestamp ("bis 18:30" or "bis 14.12., 09:00"), or null if expired/unset. */
export function formatSnoozeUntil(iso: string | null): string | null {
  if (!iso) return null
  const date = new Date(iso)
  if (!Number.isFinite(date.getTime()) || date.getTime() <= Date.now()) return null
  const today = new Date()
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (date.toDateString() === today.toDateString()) {
    return `bis ${time}`
  }
  return `bis ${date.toLocaleDateString()} ${time}`
}
