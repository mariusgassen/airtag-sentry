import type { Airtag, AlertEntry, OwnerDevice, TimelineVisit } from '../api'
import { summarizeVisitsByPlace } from '../appHelpers'
import { airtagColor } from '../airtagColor'
import {
  capitalize,
  deviceLabel,
  formatAlertReason,
  formatClusterRange,
  formatDayHeading,
  formatDuration,
  formatRelative,
} from '../format'
import { mapsUrl } from '../maps'
import { staticMapTileUrl } from '../staticMapTile'
import { AirtagAvatar } from './AirtagAvatar'
import { HistoryStepper } from './AirtagDetail'
import { DeviceAvatar } from './DeviceAvatar'
import { BellIcon, ClockIcon, LocationArrowIcon, MapPinIcon } from './icons'

/** Which single object (if any) the feed/map pane are narrowed to - see
 * App.tsx's handleTimelineFilterChange. */
export type TimelineFilter = { type: 'airtag' | 'device'; id: string } | null
export type TimelineMode = 'visits' | 'alarms' | 'stats'

/** Groups newest-first items (already sorted that way by backend)
 * into calendar-day buckets, preserving order within and across days. */
function groupByDay<T>(items: T[], getTimestamp: (item: T) => string): { heading: string; items: T[] }[] {
  const groups: { heading: string; items: T[] }[] = []
  for (const item of items) {
    const heading = formatDayHeading(getTimestamp(item))
    const current = groups[groups.length - 1]
    if (current?.heading === heading) {
      current.items.push(item)
    } else {
      groups.push({ heading, items: [item] })
    }
  }
  return groups
}

/** Opens visit.label's Nominatim/POI page when there's a real matched place
 * (a geofence's or POI's OSM data), so "more info" has somewhere real to go
 * beyond the coordinates - falls back to the same Maps deep link the map
 * popups use (see maps.ts) when there's nothing more specific. */
function placeInfoUrl(visit: TimelineVisit): string {
  return mapsUrl(visit.lat, visit.lon, visit.label ?? visit.object_name)
}

function VisitRow({ visit, onSelect }: { visit: TimelineVisit; onSelect: () => void }) {
  const isStay = visit.count > 1
  return (
    <div
      title={
        isStay
          ? `${new Date(visit.start).toLocaleString()} – ${new Date(visit.end).toLocaleString()}`
          : new Date(visit.start).toLocaleString()
      }
      className="flex w-full items-center gap-2 border-t border-[var(--divider)] px-4 py-2.5 first:border-t-0 hover:bg-white/5"
    >
      <button type="button" onClick={onSelect} className="flex min-w-0 flex-1 items-center gap-3 text-left">
        {visit.object_type === 'airtag' ? (
          <AirtagAvatar airtag={{ id: visit.object_id, icon: visit.object_icon, color: visit.object_color }} size={40} />
        ) : (
          <DeviceAvatar
            device={{
              id: visit.object_id,
              icon: visit.object_icon,
              color: visit.object_color,
              device_type: visit.object_device_type ?? '',
              name: visit.object_name,
            }}
            size={40}
          />
        )}
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span className="block truncate text-[0.95rem] font-medium">{visit.label ?? visit.object_name}</span>
            {visit.label && (
              <span className="shrink-0 text-[0.8rem] text-[var(--text-secondary)]">· {visit.object_name}</span>
            )}
          </span>
          {visit.address && (
            <span className="flex items-center gap-1 truncate text-[0.8rem] text-[var(--text-secondary)]">
              <MapPinIcon className="h-3 w-3 shrink-0" />
              <span className="truncate">{visit.address}</span>
            </span>
          )}
          <span className="flex items-center gap-1 text-[0.8rem] text-[var(--text-secondary)]">
            <ClockIcon className="h-3 w-3 shrink-0" />
            {isStay
              ? `${formatClusterRange(visit.start, visit.end)} · ${visit.count}×`
              : capitalize(formatRelative(visit.start))}
          </span>
        </span>
      </button>
      <a
        href={placeInfoUrl(visit)}
        target="_blank"
        rel="noopener noreferrer"
        aria-label="In Maps öffnen"
        title="In Maps öffnen"
        className="flex shrink-0 items-center gap-0.5 rounded-lg px-2 py-1 text-[0.78rem] text-[var(--accent)] hover:bg-[var(--surface-2)]"
      >
        <LocationArrowIcon className="h-3 w-3 shrink-0" />
        Maps
      </a>
      <button type="button" onClick={onSelect} aria-label="Auf Karte anzeigen" className="shrink-0">
        <img
          src={staticMapTileUrl(visit.lat, visit.lon)}
          alt=""
          loading="lazy"
          className="h-12 w-12 rounded-lg object-cover"
        />
      </button>
    </div>
  )
}

function AlertRow({ alert, onSelect }: { alert: AlertEntry; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      title={new Date(alert.timestamp).toLocaleString()}
      className="flex w-full items-center gap-3 border-t border-[var(--divider)] px-4 py-2.5 text-left first:border-t-0 hover:bg-white/5"
    >
      {alert.object_type === 'airtag' ? (
        <AirtagAvatar airtag={{ id: alert.object_id, icon: alert.object_icon, color: alert.object_color }} size={40} />
      ) : (
        <DeviceAvatar
          device={{
            id: alert.object_id,
            icon: alert.object_icon,
            color: alert.object_color,
            device_type: alert.object_device_type ?? '',
            name: alert.object_name,
          }}
          size={40}
        />
      )}
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5">
          <BellIcon className="h-3.5 w-3.5 shrink-0 text-[var(--destructive)]" />
          <span className="block truncate text-[0.95rem] font-medium text-[var(--destructive)]">
            {formatAlertReason(alert.reason)}
          </span>
          <span className="shrink-0 text-[0.8rem] text-[var(--text-secondary)]">· {alert.object_name}</span>
        </span>
        <span className="mt-0.5 flex items-center gap-2 text-[0.8rem] text-[var(--text-secondary)]">
          <span className="flex items-center gap-1">
            <ClockIcon className="h-3 w-3 shrink-0" />
            {capitalize(formatRelative(alert.timestamp))}
          </span>
          <span>· {Math.round(alert.distance_meters)} m</span>
        </span>
      </span>
      {alert.lat != null && alert.lon != null && (
        <img
          src={staticMapTileUrl(alert.lat, alert.lon)}
          alt=""
          loading="lazy"
          className="h-12 w-12 shrink-0 rounded-lg object-cover"
        />
      )}
    </button>
  )
}

function FilterChip({
  label,
  color,
  selected,
  onClick,
}: {
  label: string
  color?: string
  selected: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1.5 text-[0.8rem] font-medium ${
        selected
          ? 'border-[var(--accent)] bg-[var(--accent)]/15 text-[var(--accent)]'
          : 'border-[var(--divider)] text-[var(--text-secondary)]'
      }`}
    >
      {color && <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: color }} />}
      <span className="max-w-[8rem] truncate">{label}</span>
    </button>
  )
}

// null = "all available history" - GET /api/timeline's own default (see
// App.tsx's timelineRangeDays); 'today' is client-side only (see below) -
// the backend only understands a day-count lookback, which for "today"
// would mean a rolling 24h window in the *server's* UTC clock rather than
// the viewer's own local calendar day, silently clipping or including the
// wrong hours depending on timezone and time of day.
export type TimelineRange = number | null | 'today'

const RANGE_OPTIONS: { label: string; value: TimelineRange }[] = [
  { label: 'Alle', value: null },
  { label: 'Heute', value: 'today' },
  { label: '7 Tage', value: 7 },
  { label: '30 Tage', value: 30 },
  { label: '90 Tage', value: 90 },
]

/** Aggregate, cross-object "Google Timeline" style feed - every AirTag's and
 * every tracked owner device's stays (see GET /api/timeline) and alert log
 * (GET /api/alerts), grouped by calendar day and shown newest-first. */
export function TimelinePage({
  visits,
  alerts,
  mode,
  onModeChange,
  airtags,
  devices,
  filter,
  onFilterChange,
  onSelectVisit,
  onSelectAlert,
  rangeDays,
  onRangeChange,
  stepOlder,
  stepNewer,
  stepPosition,
}: {
  visits: TimelineVisit[]
  alerts: AlertEntry[]
  mode: TimelineMode
  onModeChange: (mode: TimelineMode) => void
  airtags: Airtag[]
  devices: OwnerDevice[]
  filter: TimelineFilter
  onFilterChange: (filter: TimelineFilter) => void
  onSelectVisit: (visit: TimelineVisit) => void
  onSelectAlert: (alert: AlertEntry) => void
  // A numeric/null range is already applied server-side (see App.tsx's
  // refreshTimeline) - `visits`/`alerts` contain that range's data already.
  // 'today' is applied here instead (see TimelineRange's comment).
  rangeDays: TimelineRange
  onRangeChange: (range: TimelineRange) => void
  // Desktop-sidebar stepper (HistoryStepper, see AirtagDetail.tsx) for
  // whichever object `filter` currently narrows the feed to.
  stepOlder?: (() => void) | null
  stepNewer?: (() => void) | null
  stepPosition?: { current: number; total: number } | null
}) {
  const filteredVisits = filter
    ? visits.filter((v) => v.object_type === filter.type && v.object_id === filter.id)
    : visits
  const rangeFilteredVisits =
    rangeDays === 'today' ? filteredVisits.filter((v) => formatDayHeading(v.start) === 'Heute') : filteredVisits
  const visitGroups = groupByDay(rangeFilteredVisits, (v) => v.start)

  const filteredAlerts = filter
    ? alerts.filter((a) => a.object_type === filter.type && a.object_id === filter.id)
    : alerts
  const rangeFilteredAlerts =
    rangeDays === 'today' ? filteredAlerts.filter((a) => formatDayHeading(a.timestamp) === 'Heute') : filteredAlerts
  const alertGroups = groupByDay(rangeFilteredAlerts, (a) => a.timestamp)
  const placeSummaries = summarizeVisitsByPlace(rangeFilteredVisits)

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between gap-2 px-4 pb-2 pt-[0.9rem]">
        <h1 className="text-[1.7rem] font-bold tracking-tight">Zeitachse</h1>
        <HistoryStepper stepOlder={stepOlder} stepNewer={stepNewer} stepPosition={stepPosition} />
      </div>
      <div className="mb-2 px-4">
        <div className="inline-flex rounded-lg bg-[var(--surface-2)] p-0.5">
          <button
            type="button"
            onClick={() => onModeChange('visits')}
            className={`rounded-md px-3 py-1 text-[0.8rem] font-medium ${
              mode === 'visits' ? 'bg-[var(--surface)] text-[var(--text)]' : 'text-[var(--text-secondary)]'
            }`}
          >
            Aufenthalte
          </button>
          <button
            type="button"
            onClick={() => onModeChange('alarms')}
            className={`rounded-md px-3 py-1 text-[0.8rem] font-medium ${
              mode === 'alarms' ? 'bg-[var(--surface)] text-[var(--text)]' : 'text-[var(--text-secondary)]'
            }`}
          >
            Alarme{rangeFilteredAlerts.length > 0 ? ` (${rangeFilteredAlerts.length})` : ''}
          </button>
          <button
            type="button"
            onClick={() => onModeChange('stats')}
            className={`rounded-md px-3 py-1 text-[0.8rem] font-medium ${
              mode === 'stats' ? 'bg-[var(--surface)] text-[var(--text)]' : 'text-[var(--text-secondary)]'
            }`}
          >
            Statistik
          </button>
        </div>
      </div>
      {(airtags.length > 0 || devices.length > 0) && (
        <div className="mb-1 flex gap-2 overflow-x-auto px-4 pb-2">
          <FilterChip label="Alle" selected={filter === null} onClick={() => onFilterChange(null)} />
          {/* Devices before AirTags, matching ObjectsList.tsx's own group
              order (Geräte, then AirTags) - both already read the same
              backend-ordered `devices`/`airtags` arrays (see CLAUDE.md's
              AirTag/device parity section). */}
          {devices.map((d) => (
            <FilterChip
              key={d.id}
              label={deviceLabel(d)}
              color={d.color ?? airtagColor(d.id)}
              selected={filter?.type === 'device' && filter.id === d.id}
              onClick={() => onFilterChange({ type: 'device', id: d.id })}
            />
          ))}
          {airtags.map((a) => (
            <FilterChip
              key={a.id}
              label={a.name}
              color={a.color ?? airtagColor(a.id)}
              selected={filter?.type === 'airtag' && filter.id === a.id}
              onClick={() => onFilterChange({ type: 'airtag', id: a.id })}
            />
          ))}
        </div>
      )}
      <div className="mb-1 flex gap-2 overflow-x-auto px-4 pb-2">
        {RANGE_OPTIONS.map((opt) => (
          <FilterChip
            key={opt.label}
            label={opt.label}
            selected={rangeDays === opt.value}
            onClick={() => onRangeChange(opt.value)}
          />
        ))}
      </div>
      <div className="flex-1 overflow-y-auto px-2 pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
        {mode === 'visits' ? (
          visitGroups.length === 0 ? (
            <div className="mx-1 rounded-2xl bg-[var(--surface)] p-6 text-center text-sm text-[var(--text-secondary)]">
              {filter || rangeDays ? 'Keine Standortverläufe für diese Auswahl.' : 'Noch keine Standortverläufe vorhanden.'}
            </div>
          ) : (
            visitGroups.map((group) => (
              <div key={group.heading} className="mb-4">
                <p className="mb-2 px-2 text-[0.75rem] font-medium uppercase tracking-wide text-[var(--text-secondary)]">
                  {group.heading}
                </p>
                <div className="overflow-hidden rounded-2xl bg-[var(--surface)]">
                  {group.items.map((visit) => (
                    <VisitRow
                      key={`${visit.object_type}-${visit.object_id}-${visit.start}`}
                      visit={visit}
                      onSelect={() => onSelectVisit(visit)}
                    />
                  ))}
                </div>
              </div>
            ))
          )
        ) : mode === 'alarms' ? (
          alertGroups.length === 0 ? (
            <div className="mx-1 rounded-2xl bg-[var(--surface)] p-6 text-center text-sm text-[var(--text-secondary)]">
              {filter || rangeDays ? 'Keine Alarme für diese Auswahl.' : 'Noch keine Alarme aufgezeichnet.'}
            </div>
          ) : (
            alertGroups.map((group) => (
              <div key={group.heading} className="mb-4">
                <p className="mb-2 px-2 text-[0.75rem] font-medium uppercase tracking-wide text-[var(--text-secondary)]">
                  {group.heading}
                </p>
                <div className="overflow-hidden rounded-2xl bg-[var(--surface)]">
                  {group.items.map((alert) => (
                    <AlertRow key={alert.id} alert={alert} onSelect={() => onSelectAlert(alert)} />
                  ))}
                </div>
              </div>
            ))
          )
        ) : placeSummaries.length === 0 ? (
          <div className="mx-1 rounded-2xl bg-[var(--surface)] p-6 text-center text-sm text-[var(--text-secondary)]">
            {filter || rangeDays ? 'Keine Aufenthalte für diese Auswahl.' : 'Noch keine Standortverläufe vorhanden.'}
          </div>
        ) : (
          <div className="overflow-hidden rounded-2xl bg-[var(--surface)]">
            {placeSummaries.map((summary) => (
              <button
                key={summary.key}
                type="button"
                onClick={() => onSelectVisit(summary.sampleVisit)}
                className="flex w-full items-center gap-3 border-t border-[var(--divider)] px-4 py-2.5 text-left first:border-t-0 hover:bg-white/5"
              >
                <MapPinIcon className="h-5 w-5 shrink-0 text-[var(--accent)]" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[0.95rem] font-medium">{summary.label}</span>
                  {summary.address && summary.address !== summary.label && (
                    <span className="block truncate text-[0.8rem] text-[var(--text-secondary)]">
                      {summary.address}
                    </span>
                  )}
                  <span className="block text-[0.8rem] text-[var(--text-secondary)]">
                    {summary.stops} {summary.stops === 1 ? 'Aufenthalt' : 'Aufenthalte'} ·{' '}
                    {formatDuration(summary.totalDurationMs)} · zuletzt {formatRelative(summary.lastVisited)}
                  </span>
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
