import type { AlertEntry, TimelineVisit } from './api'

export type SheetState = 'minimized' | 'default' | 'expanded'

export interface PlaceSummary {
  key: string
  label: string
  address: string | null
  stops: number
  totalDurationMs: number
  lastVisited: string
  sampleVisit: TimelineVisit
}

export function summarizeVisitsByPlace(visits: TimelineVisit[]): PlaceSummary[] {
  const map = new Map<string, PlaceSummary>()
  for (const visit of visits) {
    const label = visit.label ?? visit.address ?? 'Unbekannter Ort'
    const key = visit.place_id != null ? `place:${visit.place_id}` : `label:${label}`
    const startMs = new Date(visit.start).getTime()
    const endMs = new Date(visit.end).getTime()
    const durationMs = Number.isFinite(startMs) && Number.isFinite(endMs) ? Math.max(0, endMs - startMs) : 0
    const existing = map.get(key)
    if (existing) {
      existing.stops += 1
      existing.totalDurationMs += durationMs
      if (new Date(visit.end).getTime() > new Date(existing.lastVisited).getTime()) {
        existing.lastVisited = visit.end
        existing.sampleVisit = visit
      }
    } else {
      map.set(key, {
        key,
        label,
        address: visit.address,
        stops: 1,
        totalDurationMs: durationMs,
        lastVisited: visit.end,
        sampleVisit: visit,
      })
    }
  }
  return Array.from(map.values()).sort(
    (a, b) => b.totalDurationMs - a.totalDurationMs || b.stops - a.stops,
  )
}

const CLICK_THRESHOLD_PX = 6
const SNAP_THRESHOLD_PX = 40

export function resolveNextSheetState(start: SheetState, delta: number): SheetState {
  if (Math.abs(delta) < CLICK_THRESHOLD_PX) {
    return start === 'default' ? 'expanded' : 'default'
  }
  if (delta > SNAP_THRESHOLD_PX) {
    return start === 'minimized' ? 'default' : 'expanded'
  }
  if (delta < -SNAP_THRESHOLD_PX) {
    return start === 'expanded' ? 'default' : 'minimized'
  }
  return start
}

export function parseDeepLink(search: string): { detail: 'airtag' | 'device'; id: string } | null {
  const params = new URLSearchParams(search)
  const type = params.get('type')
  const id = params.get('id')
  if ((type === 'airtag' || type === 'device') && id) {
    return { detail: type, id }
  }
  return null
}

export function findMatchingVisitForAlert(
  timeline: TimelineVisit[],
  alert: AlertEntry,
): TimelineVisit | undefined {
  const refTimestamp = alert.anchor_timestamp ?? alert.timestamp
  const refMs = new Date(refTimestamp).getTime()
  return timeline.find(
    (v) =>
      v.object_type === alert.object_type &&
      v.object_id === alert.object_id &&
      ((alert.anchor_id != null && v.anchor_id === alert.anchor_id) ||
        (alert.anchor_recorded_at != null && v.anchor_recorded_at === alert.anchor_recorded_at) ||
        (Number.isFinite(refMs) &&
          new Date(v.start).getTime() <= refMs &&
          refMs <= new Date(v.end).getTime())),
  )
}
