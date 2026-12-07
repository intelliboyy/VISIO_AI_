import AsyncStorage from '@react-native-async-storage/async-storage'
import * as FileSystem from 'expo-file-system/legacy'
import { ApiError, AuthError, eventApi } from './api'
import type { PendingEvent, UploadInput } from './types'

const QUEUE_KEY = 'sentinel.pending.v1'
const QUEUE_DIR = `${FileSystem.documentDirectory ?? ''}pending/`

function newId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

async function readQueue(): Promise<PendingEvent[]> {
  try {
    const raw = await AsyncStorage.getItem(QUEUE_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed) ? (parsed as PendingEvent[]) : []
  } catch {
    return []
  }
}

async function writeQueue(items: PendingEvent[]): Promise<void> {
  await AsyncStorage.setItem(QUEUE_KEY, JSON.stringify(items))
}

async function removePhoto(uri: string): Promise<void> {
  try {
    await FileSystem.deleteAsync(uri, { idempotent: true })
  } catch {
    /* already gone */
  }
}

export const pendingQueue = {
  list: readQueue,

  count: async (): Promise<number> => (await readQueue()).length,

  /** Keep the photo in the app's own storage so a queued report survives a restart. */
  async add(input: UploadInput): Promise<PendingEvent> {
    if (!FileSystem.documentDirectory) throw new Error('Device storage is unavailable')
    await FileSystem.makeDirectoryAsync(QUEUE_DIR, { intermediates: true }).catch(() => undefined)
    const id = newId()
    const photoUri = `${QUEUE_DIR}${id}.jpg`
    await FileSystem.copyAsync({ from: input.photoUri, to: photoUri })
    const entry: PendingEvent = { ...input, id, photoUri }
    const items = await readQueue()
    items.unshift(entry)
    await writeQueue(items)
    return entry
  },

  async remove(id: string): Promise<void> {
    const items = await readQueue()
    const entry = items.find((item) => item.id === id)
    if (entry) await removePhoto(entry.photoUri)
    await writeQueue(items.filter((item) => item.id !== id))
  },

  async clear(): Promise<void> {
    const items = await readQueue()
    await Promise.all(items.map((item) => removePhoto(item.photoUri)))
    await writeQueue([])
  },

  /** Upload everything waiting; validation failures are dropped, network/auth failures stay queued. */
  flush: async (): Promise<{ sent: number; failed: number; rejected: number }> => {
    const items = await readQueue()
    let sent = 0
    let failed = 0
    let rejected = 0
    const keep: PendingEvent[] = []
    for (const item of items) {
      try {
        await eventApi.upload(item)
        sent += 1
        await removePhoto(item.photoUri)
      } catch (error) {
        const permanent = error instanceof ApiError && error.status >= 400 && error.status < 500 &&
          ![401, 408, 429].includes(error.status)
        if (permanent) {
          rejected += 1
          await removePhoto(item.photoUri)
        } else {
          failed += 1
          keep.push({ ...item, lastError: error instanceof AuthError ? 'Sign in to send' : (error as Error).message })
        }
      }
    }
    await writeQueue(keep)
    return { sent, failed, rejected }
  },
}
