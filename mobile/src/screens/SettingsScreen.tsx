import { Ionicons } from '@expo/vector-icons'
import { useState } from 'react'
import { Alert, StyleSheet, Text, View } from 'react-native'
import { errorMessage, fetchAuthStatus } from '../api'
import { Banner, Card, Field, GhostButton, Pill, PrimaryButton, Screen, SectionHeader } from '../components'
import { pendingQueue } from '../queue'
import { normalizeBase } from '../storage'
import { colors, radius, spacing } from '../theme'
import type { User } from '../types'

export default function SettingsScreen({
  base,
  user,
  pendingCount,
  onBaseSaved,
  onQueueChanged,
  onLogout,
}: {
  base: string
  user: User | null
  pendingCount: number
  onBaseSaved: (base: string) => void
  onQueueChanged: () => void
  onLogout: () => void
}) {
  const [draft, setDraft] = useState(base)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ tone: 'success' | 'error' | 'warning'; text: string } | null>(null)

  async function saveAndTest() {
    setBusy(true)
    setMessage(null)
    try {
      const normalized = normalizeBase(draft)
      const status = await fetchAuthStatus(normalized)
      onBaseSaved(normalized)
      setDraft(normalized)
      setMessage({
        tone: 'success',
        text: status.auth_enabled
          ? `Connected. Sign-in is required${status.setup_required ? ' — create the administrator on the server first' : ''}.`
          : 'Connected. Sign-in is disabled on this server.',
      })
    } catch (caught) {
      setMessage({ tone: 'error', text: errorMessage(caught) })
    } finally {
      setBusy(false)
    }
  }

  async function retryQueue() {
    if (!pendingCount) return
    setBusy(true)
    setMessage(null)
    try {
      const result = await pendingQueue.flush()
      onQueueChanged()
      setMessage({
        tone: result.failed ? 'warning' : 'success',
        text: result.sent
          ? `${result.sent} report${result.sent === 1 ? '' : 's'} uploaded${result.failed ? `, ${result.failed} still waiting` : ''}.`
          : result.rejected
            ? `${result.rejected} report${result.rejected === 1 ? '' : 's'} were rejected by the server and removed.`
            : 'Still offline. The reports stay safely on this phone.',
      })
    } catch (caught) {
      setMessage({ tone: 'error', text: errorMessage(caught) })
    } finally {
      setBusy(false)
    }
  }

  function clearQueue() {
    Alert.alert('Delete queued reports?', 'Their photos and notes will be removed from this phone.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: async () => {
          await pendingQueue.clear()
          onQueueChanged()
          setMessage({ tone: 'warning', text: 'Queued reports deleted.' })
        },
      },
    ])
  }

  function logout() {
    Alert.alert('Sign out of Sentinel Field?', 'Queued reports stay on this phone.', [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Sign out', style: 'destructive', onPress: onLogout },
    ])
  }

  return (
    <Screen>
      <View style={styles.header}>
        <Text style={styles.kicker}>SETTINGS</Text>
        <Text style={styles.title}>Connection & device</Text>
      </View>

      {message ? (
        <Banner
          tone={message.tone}
          icon={message.tone === 'success' ? 'checkmark-circle-outline' : message.tone === 'warning' ? 'alert-circle-outline' : 'close-circle-outline'}
        >
          {message.text}
        </Banner>
      ) : null}

      <Card>
        <SectionHeader title="Server" />
        <Field
          label="SENTINEL SERVER ADDRESS"
          value={draft}
          onChangeText={setDraft}
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="url"
          placeholder="http://192.168.1.20:8000"
          hint="Include /api/v1 if your reverse proxy needs it; otherwise it is added automatically."
        />
        <PrimaryButton label="Save & test connection" icon="wifi-outline" onPress={saveAndTest} loading={busy} />
      </Card>

      <Card>
        <SectionHeader title="Signed in" />
        <View style={styles.userRow}>
          <View style={styles.avatar}>
            <Text style={styles.avatarText}>{(user?.name || user?.username || 'S').slice(0, 1).toUpperCase()}</Text>
          </View>
          <View style={styles.userInfo}>
            <Text style={styles.userName}>{user?.name || user?.username || 'Sign-in disabled'}</Text>
            <Text style={styles.userMeta}>
              {user ? `@${user.username} · ${user.role}` : 'This server does not require a sign-in'}
            </Text>
            {user?.department_name ? <Text style={styles.userMeta}>{user.department_name}</Text> : null}
          </View>
          <Pill
            label={user ? user.role.toUpperCase() : 'OPEN'}
            color={user?.role === 'admin' ? colors.critical : user?.role === 'operator' ? colors.accent : colors.textMuted}
            background={user?.role === 'admin' ? colors.dangerSoft : colors.accentSoft}
          />
        </View>
        {user ? <GhostButton label="Sign out" icon="log-out-outline" onPress={logout} /> : null}
      </Card>

      <Card>
        <SectionHeader title="Offline queue" />
        <View style={styles.queueRow}>
          <View style={styles.queueIcon}>
            <Ionicons name="cloud-upload-outline" size={20} color={pendingCount ? colors.warning : colors.textDim} />
          </View>
          <View style={styles.queueInfo}>
            <Text style={styles.queueValue}>{pendingCount}</Text>
            <Text style={styles.queueLabel}>
              report{pendingCount === 1 ? '' : 's'} waiting to upload. Photos are kept inside the app's private storage.
            </Text>
          </View>
        </View>
        <View style={styles.queueActions}>
          <View style={styles.queueAction}>
            <GhostButton label="Retry now" icon="refresh-outline" onPress={retryQueue} disabled={!pendingCount || busy} />
          </View>
          <View style={styles.queueAction}>
            <GhostButton label="Delete all" icon="trash-outline" onPress={clearQueue} disabled={!pendingCount} />
          </View>
        </View>
      </Card>

      <Card>
        <SectionHeader title="About" />
        <View style={styles.aboutRow}>
          <Text style={styles.aboutLabel}>App</Text>
          <Text style={styles.aboutValue}>Sentinel Field 1.0.0</Text>
        </View>
        <View style={styles.aboutRow}>
          <Text style={styles.aboutLabel}>API</Text>
          <Text style={styles.aboutValue} numberOfLines={1}>{base}</Text>
        </View>
        <View style={styles.aboutRow}>
          <Text style={styles.aboutLabel}>Mode</Text>
          <Text style={styles.aboutValue}>Field capture · camera status dashboard</Text>
        </View>
        <Text style={styles.privacy}>
          Photos, notes and the camera-status snapshot are sent only to the Sentinel server above. The app does not use
          any third-party analytics service.
        </Text>
      </Card>
    </Screen>
  )
}

const styles = StyleSheet.create({
  header: { gap: 3 },
  kicker: { color: colors.accent, fontSize: 10.5, fontWeight: '800', letterSpacing: 1.6 },
  title: { color: colors.text, fontSize: 26, fontWeight: '900', letterSpacing: -0.6 },
  userRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  avatar: {
    width: 46,
    height: 46,
    borderRadius: radius.md,
    backgroundColor: colors.accentSoft,
    alignItems: 'center',
    justifyContent: 'center',
  },
  avatarText: { color: colors.accent, fontSize: 19, fontWeight: '900' },
  userInfo: { flex: 1, gap: 2 },
  userName: { color: colors.text, fontSize: 15, fontWeight: '800' },
  userMeta: { color: colors.textDim, fontSize: 11.5 },
  queueRow: { flexDirection: 'row', gap: spacing.md, alignItems: 'flex-start' },
  queueIcon: {
    width: 42,
    height: 42,
    borderRadius: radius.md,
    backgroundColor: colors.cardAlt,
    alignItems: 'center',
    justifyContent: 'center',
  },
  queueInfo: { flex: 1, gap: 2 },
  queueValue: { color: colors.text, fontSize: 22, fontWeight: '900' },
  queueLabel: { color: colors.textMuted, fontSize: 11.5, lineHeight: 17 },
  queueActions: { flexDirection: 'row', gap: spacing.sm },
  queueAction: { flex: 1 },
  aboutRow: { flexDirection: 'row', justifyContent: 'space-between', gap: spacing.md },
  aboutLabel: { color: colors.textDim, fontSize: 12, fontWeight: '600' },
  aboutValue: { flex: 1, color: colors.textMuted, fontSize: 12, textAlign: 'right' },
  privacy: { color: colors.textDim, fontSize: 11, lineHeight: 17 },
})
