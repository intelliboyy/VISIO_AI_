import { Ionicons } from '@expo/vector-icons'
import { StatusBar } from 'expo-status-bar'
import { useCallback, useEffect, useState } from 'react'
import { ActivityIndicator, AppState, Image, Pressable, StyleSheet, Text, View } from 'react-native'
import { SafeAreaProvider, useSafeAreaInsets } from 'react-native-safe-area-context'
import { AuthError, authApi, configureApi, fetchAuthStatus, setTokenHandlers, signOut } from './src/api'
import { Banner } from './src/components'
import { pendingQueue } from './src/queue'
import CaptureScreen from './src/screens/CaptureScreen'
import DashboardScreen from './src/screens/DashboardScreen'
import LoginScreen from './src/screens/LoginScreen'
import SettingsScreen from './src/screens/SettingsScreen'
import { sessionStore } from './src/storage'
import { colors, radius, spacing } from './src/theme'
import type { Tokens, User } from './src/types'

type Phase = 'boot' | 'login' | 'ready'
type Tab = 'dashboard' | 'capture' | 'settings'

function Shell() {
  const insets = useSafeAreaInsets()
  const [phase, setPhase] = useState<Phase>('boot')
  const [base, setBase] = useState('')
  const [tokens, setTokens] = useState<Tokens | null>(null)
  const [user, setUser] = useState<User | null>(null)
  const [tab, setTab] = useState<Tab>('dashboard')
  const [pendingCount, setPendingCount] = useState(0)
  const [notice, setNotice] = useState<string | null>(null)
  const [toast, setToast] = useState<{ tone: 'success' | 'warning' | 'error'; text: string } | null>(null)

  const refreshPending = useCallback(async () => {
    setPendingCount(await pendingQueue.count())
  }, [])

  const goLogin = useCallback((message?: string) => {
    signOut()
    setTokens(null)
    setUser(null)
    setPhase('login')
    setNotice(message ?? null)
  }, [])

  useEffect(() => {
    setTokenHandlers(
      (next) => {
        setTokens(next)
        void sessionStore.saveTokens(next)
      },
      () => goLogin('Your session expired. Sign in again.'),
    )
  }, [goLogin])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const saved = await sessionStore.load()
      if (cancelled) return
      setBase(saved.base)
      configureApi(saved.base, saved.tokens)
      if (saved.tokens) {
        setTokens(saved.tokens)
        setUser(saved.user)
        try {
          const me = await authApi.me()
          if (cancelled) return
          setUser(me)
          await sessionStore.saveUser(me)
          setPhase('ready')
        } catch (error) {
          if (cancelled) return
          if (error instanceof AuthError) {
            await sessionStore.clear()
            setTokens(null)
            setUser(null)
            setNotice('Your session expired. Sign in again.')
            setPhase('login')
          } else {
            setPhase('ready')                       // server temporarily unreachable: keep the cached session
          }
        }
      } else {
        try {
          const status = await fetchAuthStatus(saved.base)
          if (cancelled) return
          setPhase(status.auth_enabled ? 'login' : 'ready')
          if (status.setup_required) setNotice('Create the administrator account on the Sentinel server first.')
        } catch {
          if (!cancelled) {
            setPhase('login')
            setNotice('Cannot reach the saved server. Check the address and Wi-Fi.')
          }
        }
      }
      if (!cancelled) void refreshPending()
    })()
    return () => {
      cancelled = true
    }
  }, [refreshPending])

  useEffect(() => {
    if (phase !== 'ready') return
    const subscription = AppState.addEventListener('change', (state) => {
      if (state !== 'active') return
      void (async () => {
        await refreshPending()
        if ((await pendingQueue.count()) > 0) {
          const result = await pendingQueue.flush()
          await refreshPending()
          if (result.sent) {
            setToast({ tone: 'success', text: `${result.sent} queued report${result.sent === 1 ? '' : 's'} uploaded` })
          }
        }
      })()
    })
    return () => subscription.remove()
  }, [phase, refreshPending])

  useEffect(() => {
    if (!toast) return
    const timer = setTimeout(() => setToast(null), 4200)
    return () => clearTimeout(timer)
  }, [toast])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(null), 6000)
    return () => clearTimeout(timer)
  }, [notice])

  function handleReady(nextBase: string, nextTokens: Tokens | null, nextUser: User | null) {
    configureApi(nextBase, nextTokens)
    setBase(nextBase)
    setTokens(nextTokens)
    setUser(nextUser)
    setNotice(null)
    setPhase('ready')
    setTab('dashboard')
    void refreshPending()
  }

  function handleBaseSaved(nextBase: string) {
    configureApi(nextBase, tokens)
    setBase(nextBase)
    void sessionStore.saveBase(nextBase)
    setToast({ tone: 'success', text: 'Server address saved' })
  }

  function handleLogout() {
    signOut()
    void sessionStore.clear()
    setTokens(null)
    setUser(null)
    setTab('dashboard')
    setPhase('login')
  }

  if (phase === 'boot') {
    return (
      <View style={styles.boot}>
        <Image source={require('./assets/icon.png')} style={styles.bootLogo} resizeMode="contain" />
        <Text style={styles.bootTitle}>Sentinel Field</Text>
        <ActivityIndicator color={colors.accent} style={{ marginTop: 18 }} />
      </View>
    )
  }

  if (phase === 'login') {
    return <LoginScreen initialBase={base} notice={notice} onReady={handleReady} />
  }

  return (
    <View style={styles.shell}>
      <View style={styles.screen}>
        {tab === 'dashboard' ? (
          <DashboardScreen
            active
            user={user}
            pendingCount={pendingCount}
            onQueueChanged={refreshPending}
            onCapture={() => setTab('capture')}
            onSettings={() => setTab('settings')}
          />
        ) : null}
        {tab === 'capture' ? (
          <CaptureScreen
            onQueueChanged={refreshPending}
            onSent={(id) => {
              setTab('dashboard')
              setToast({ tone: 'success', text: `Report ${id} sent` })
            }}
          />
        ) : null}
        {tab === 'settings' ? (
          <SettingsScreen
            base={base}
            user={user}
            pendingCount={pendingCount}
            onBaseSaved={handleBaseSaved}
            onQueueChanged={refreshPending}
            onLogout={handleLogout}
          />
        ) : null}
      </View>

      {toast ? (
        <View style={[styles.toast, { top: insets.top + spacing.sm }]}>
          <Banner
            tone={toast.tone}
            icon={toast.tone === 'success' ? 'checkmark-circle-outline' : toast.tone === 'warning' ? 'cloud-offline-outline' : 'alert-circle-outline'}
          >
            {toast.text}
          </Banner>
        </View>
      ) : null}

      <View style={[styles.tabBar, { paddingBottom: Math.max(insets.bottom, spacing.sm) }]}>
        <TabButton icon="grid-outline" activeIcon="grid" label="Dashboard" active={tab === 'dashboard'} onPress={() => setTab('dashboard')} />
        <TabButton icon="camera-outline" activeIcon="camera" label="Capture" active={tab === 'capture'} onPress={() => setTab('capture')} />
        <TabButton
          icon="settings-outline"
          activeIcon="settings"
          label="Settings"
          active={tab === 'settings'}
          onPress={() => setTab('settings')}
          badge={pendingCount}
        />
      </View>
    </View>
  )
}

function TabButton({
  icon,
  activeIcon,
  label,
  active,
  onPress,
  badge = 0,
}: {
  icon: keyof typeof Ionicons.glyphMap
  activeIcon: keyof typeof Ionicons.glyphMap
  label: string
  active: boolean
  onPress: () => void
  badge?: number
}) {
  return (
    <Pressable accessibilityRole="tab" accessibilityState={{ selected: active }} onPress={onPress} style={styles.tab}>
      <View style={[styles.tabIcon, active ? styles.tabIconActive : null]}>
        <Ionicons name={active ? activeIcon : icon} size={21} color={active ? colors.accent : colors.textDim} />
        {badge ? (
          <View style={styles.badge}>
            <Text style={styles.badgeText}>{badge > 9 ? '9+' : badge}</Text>
          </View>
        ) : null}
      </View>
      <Text style={[styles.tabLabel, { color: active ? colors.accent : colors.textDim }]}>{label}</Text>
    </Pressable>
  )
}

export default function App() {
  return (
    <SafeAreaProvider>
      <StatusBar style="light" />
      <Shell />
    </SafeAreaProvider>
  )
}

const styles = StyleSheet.create({
  shell: { flex: 1, backgroundColor: colors.bg },
  screen: { flex: 1 },
  boot: { flex: 1, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center' },
  bootLogo: { width: 104, height: 104, borderRadius: radius.xl },
  bootTitle: { color: colors.text, fontSize: 24, fontWeight: '900', marginTop: spacing.lg, letterSpacing: -0.5 },
  toast: { position: 'absolute', left: spacing.lg, right: spacing.lg, zIndex: 20 },
  tabBar: {
    flexDirection: 'row',
    backgroundColor: colors.bgElevated,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.borderStrong,
    paddingTop: spacing.sm,
    paddingHorizontal: spacing.sm,
  },
  tab: { flex: 1, alignItems: 'center', gap: 3 },
  tabIcon: { width: 44, height: 30, alignItems: 'center', justifyContent: 'center', borderRadius: radius.pill },
  tabIconActive: { backgroundColor: colors.accentSoft },
  tabLabel: { fontSize: 10, fontWeight: '700', letterSpacing: 0.3 },
  badge: {
    position: 'absolute',
    top: 0,
    right: 3,
    minWidth: 15,
    height: 15,
    paddingHorizontal: 3,
    borderRadius: 8,
    backgroundColor: colors.warning,
    alignItems: 'center',
    justifyContent: 'center',
  },
  badgeText: { color: colors.bg, fontSize: 9, fontWeight: '900' },
})
