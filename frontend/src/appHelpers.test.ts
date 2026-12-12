import { describe, expect, it } from 'vitest'
import type { AlertEntry, TimelineVisit } from './api'
import {
  findMatchingVisitForAlert,
  parseDeepLink,
  resolveNextSheetState,
  summarizeVisitsByPlace,
} from './appHelpers'

describe('appHelpers', () => {
  it('resolves sheet tap and drag transitions one step at a time', () => {
    expect(resolveNextSheetState('default', 0)).toBe('expanded')
    expect(resolveNextSheetState('expanded', 2)).toBe('default')
    expect(resolveNextSheetState('minimized', -1)).toBe('default')
    expect(resolveNextSheetState('minimized', 100)).toBe('default')
    expect(resolveNextSheetState('default', 100)).toBe('expanded')
    expect(resolveNextSheetState('expanded', -100)).toBe('default')
    expect(resolveNextSheetState('default', -100)).toBe('minimized')
  })

  it('parses deep links for airtags and owner devices', () => {
    expect(parseDeepLink('?type=airtag&id=bike')).toEqual({ detail: 'airtag', id: 'bike' })
    expect(parseDeepLink('?type=device&id=abc%2F123')).toEqual({ detail: 'device', id: 'abc/123' })
    expect(parseDeepLink('?type=other&id=1')).toBeNull()
    expect(parseDeepLink('')).toBeNull()
  })

  it('matches alert to stay using anchor_timestamp even when alert arrived late', () => {
    const visit: TimelineVisit = {
      object_type: 'airtag',
      object_id: 'bike',
      object_name: 'Fahrrad',
      object_icon: null,
      object_color: null,
      object_device_type: null,
      anchor_id: 10,
      anchor_recorded_at: null,
      start: '2026-03-15T10:00:00Z',
      end: '2026-03-15T12:00:00Z',
      count: 4,
      lat: 52.5,
      lon: 13.4,
      label: 'Zuhause',
      address: 'Musterstr. 1',
      poi_name: null,
      place_id: 1,
    }
    const delayedAlert: AlertEntry = {
      id: 99,
      timestamp: '2026-03-15T12:30:00Z',
      reason: 'left_behind',
      distance_meters: 220,
      object_type: 'airtag',
      object_id: 'bike',
      object_name: 'Fahrrad',
      object_icon: null,
      object_color: null,
      object_device_type: null,
      lat: 52.5,
      lon: 13.4,
      anchor_id: 12,
      anchor_recorded_at: null,
      anchor_timestamp: '2026-03-15T11:15:00Z',
    }
    expect(findMatchingVisitForAlert([visit], delayedAlert)).toBe(visit)
  })

  it('summarizes visits by place sorted by total dwell duration', () => {
    const visits: TimelineVisit[] = [
      {
        object_type: 'airtag',
        object_id: 'bike',
        object_name: 'Fahrrad',
        object_icon: null,
        object_color: null,
        object_device_type: null,
        anchor_id: 1,
        anchor_recorded_at: null,
        start: '2026-03-15T08:00:00Z',
        end: '2026-03-15T09:00:00Z',
        count: 2,
        lat: 52.5,
        lon: 13.4,
        label: 'Büro',
        address: 'Work St 1',
        poi_name: null,
        place_id: 2,
      },
      {
        object_type: 'airtag',
        object_id: 'bike',
        object_name: 'Fahrrad',
        object_icon: null,
        object_color: null,
        object_device_type: null,
        anchor_id: 2,
        anchor_recorded_at: null,
        start: '2026-03-15T10:00:00Z',
        end: '2026-03-15T13:00:00Z',
        count: 3,
        lat: 52.52,
        lon: 13.41,
        label: 'Zuhause',
        address: 'Home St 2',
        poi_name: null,
        place_id: 1,
      },
      {
        object_type: 'airtag',
        object_id: 'bike',
        object_name: 'Fahrrad',
        object_icon: null,
        object_color: null,
        object_device_type: null,
        anchor_id: 3,
        anchor_recorded_at: null,
        start: '2026-03-15T14:00:00Z',
        end: '2026-03-15T15:00:00Z',
        count: 2,
        lat: 52.5,
        lon: 13.4,
        label: 'Büro',
        address: 'Work St 1',
        poi_name: null,
        place_id: 2,
      },
    ]

    const summary = summarizeVisitsByPlace(visits)
    expect(summary).toHaveLength(2)
    expect(summary[0].label).toBe('Zuhause')
    expect(summary[0].totalDurationMs).toBe(3 * 3600_000)
    expect(summary[1].label).toBe('Büro')
    expect(summary[1].stops).toBe(2)
    expect(summary[1].totalDurationMs).toBe(2 * 3600_000)
  })
})
