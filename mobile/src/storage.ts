import * as SecureStore from 'expo-secure-store'
import type { Tokens, User } from './types'

export { normalizeBase } from './address'

const BASE_KEY = 'sentinel.base'
const TOKENS_KEY = 'sentinel.tokens'
const USER_KEY = 'sentinel.user'

/** Android emulator reaches the host machine at 10.0.2.2; a physical phone needs the computer's LAN address. */
export const DEFAULT_BASE = 'http://10.0.2.2:8000/api/v1'

async function read(key: string): Promise<string | null> {
  try {
    return await SecureStore.getItemAsync(key)
  } catch {
    return null
  }
}

async function write(key: string, value: string | null): Promise<void> {
  try {
    if (value === null) await SecureStore.deleteItemAsync(key)
    else await SecureStore.setItemAsync(key, value)
  } catch {
    /* secure storage unavailable: the session simply won't survive a restart */
  }
}

export const sessionStore = {
  async load(): Promise<{ base: string; tokens: Tokens | null; user: User | null }> {
    const [base, tokens, user] = await Promise.all([read(BASE_KEY), read(TOKENS_KEY), read(USER_KEY)])
    return {
      base: base || DEFAULT_BASE,
      tokens: tokens ? (JSON.parse(tokens) as Tokens) : null,
      user: user ? (JSON.parse(user) as User) : null,
    }
  },
  saveBase: (base: string) => write(BASE_KEY, base),
  saveTokens: (tokens: Tokens | null) => write(TOKENS_KEY, tokens ? JSON.stringify(tokens) : null),
  saveUser: (user: User | null) => write(USER_KEY, user ? JSON.stringify(user) : null),
  async clear(): Promise<void> {
    await Promise.all([write(TOKENS_KEY, null), write(USER_KEY, null)])
  },
}
