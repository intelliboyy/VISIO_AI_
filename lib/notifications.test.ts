import { describe, expect, it } from 'vitest'
import { addNotification, groupEventTypes, isAlertSeverity, markAllRead, noDepartmentMessage, NO_DEPARTMENT_MESSAGE, seedNotifications, toggleType, unreadCount } from './notifications'

const ev = (id: string, severity = 'high') => ({ id, type: 'ppe_missing', severity, camera_id: 'CAM-1', ts: '2026-01-01T00:00:00Z' })

describe('notification list', () => {
  it('adds newest first, de-duplicates and caps', () => {
    let list = seedNotifications([ev('E2'), ev('E1')])
    expect(unreadCount(list)).toBe(0)
    list = addNotification(list, ev('E3'))
    expect(list.map((n) => n.id)).toEqual(['E3', 'E2', 'E1'])
    expect(unreadCount(list)).toBe(1)
    expect(addNotification(list, ev('E3'))).toBe(list)
    expect(addNotification(list, ev('E4'), 3).map((n) => n.id)).toEqual(['E4', 'E3', 'E2'])
  })
  it('marks everything read', () => {
    const list = addNotification([], ev('E1'))
    expect(unreadCount(list)).toBe(1)
    expect(unreadCount(markAllRead(list))).toBe(0)
    const read = markAllRead(list)
    expect(markAllRead(read)).toBe(read)
  })
  it('alerts for high and critical only', () => {
    expect(['info', 'low', 'medium', 'high', 'critical'].filter(isAlertSeverity)).toEqual(['high', 'critical'])
  })
})

describe('event type helpers', () => {
  it('groups in first-seen order', () => {
    const g = groupEventTypes([{ id: 'a', label: 'A', group: 'X' }, { id: 'b', label: 'B', group: 'Y' }, { id: 'c', label: 'C', group: 'X' }])
    expect(g.map((x) => [x.group, x.items.map((i) => i.id)])).toEqual([['X', ['a', 'c']], ['Y', ['b']]])
  })
  it('toggles membership', () => {
    expect(toggleType(['a'], 'b')).toEqual(['a', 'b'])
    expect(toggleType(['a', 'b'], 'a')).toEqual(['b'])
  })
})

describe('noDepartmentMessage', () => {
  it('only for non-admins without a department', () => {
    expect(noDepartmentMessage({ role: 'viewer', department: null })).toBe(NO_DEPARTMENT_MESSAGE)
    expect(noDepartmentMessage({ role: 'operator', department: undefined })).toBe(NO_DEPARTMENT_MESSAGE)
    expect(noDepartmentMessage({ role: 'viewer', department: 'plant-head' })).toBeNull()
    expect(noDepartmentMessage({ role: 'admin', department: null })).toBeNull()
    expect(noDepartmentMessage(null)).toBeNull()
  })
})
