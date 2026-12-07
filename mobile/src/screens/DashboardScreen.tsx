import { Ionicons } from '@expo/vector-icons'
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ActivityIndicator,
  Image,
  Modal,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native'
import { absoluteUrl, authHeaders, cameraApi, errorMessage, eventApi } from '../api'
import { Banner, Card, EmptyState, GhostButton, Pill, PrimaryButton, Screen, SectionHeader, StatusDot } from '../components'
import { eventTimestamp, relativeTime, titleCase } from '../format'
import { pendingQueue } from '../queue'
import { colors, eventStatusColor, radius, severityColor, spacing, statusColor } from '../theme'
import type { Camera, EventStats, SentinelEvent, User } from '../types'
import { EVENT_STATUS_LABEL, SEVERITY_LABEL, STATUS_LABEL } from '../types'

const REFRESH_MS = 15000

export default function DashboardScreen({
  active,
  user,
  pendingCount,
  onQueueChanged,
  onCapture,
  onSettings,
}: {
  active: boolean
  user: User | null
  pendingCount: number
  onQueueChanged: () => void
  onCapture: () => void
  onSettings: () => void
}) {
  const [cameras, setCameras] = useState<Camera[]>([])
  const [events, setEvents] = useState<SentinelEvent[]>([])
  const [stats, setStats] = useState<EventStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [selected, setSelected] = useState<SentinelEvent | null>(null)
  const [ackBusy, setAckBusy] = useState(false)
  const [updatedAt, setUpdatedAt] = useState<number | null>(null)

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const [nextCameras, nextEvents, nextStats] = await Promise.all([
        cameraApi.list(),
        eventApi.list(20),
        eventApi.stats('24h'),
      ])
      setCameras(nextCameras)
      setEvents(nextEvents)
      setStats(nextStats)
      setError(null)
      setUpdatedAt(Date.now())
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setLoading(false)
    }
  }, [])

  const retryQueue = useCallback(async () => {
    if (!pendingCount) return
    const result = await pendingQueue.flush()
    onQueueChanged()
    if (result.sent) {
      setNotice(`${result.sent} queued report${result.sent === 1 ? '' : 's'} sent`)
      await load(true)
    } else if (result.rejected) {
      setNotice(`${result.rejected} queued report${result.rejected === 1 ? '' : 's'} could not be accepted and were removed`)
    } else if (result.failed) {
      setNotice('Still offline — the queued reports will retry automatically')
    }
  }, [load, onQueueChanged, pendingCount])

  useEffect(() => {
    if (!active) return
    void load()
    const timer = setInterval(() => void load(true), REFRESH_MS)
    return () => clearInterval(timer)
  }, [active, load])

  useEffect(() => {
    if (!active) return
    void retryQueue()
    // only when the tab becomes active; retryQueue itself changes with pendingCount
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(null), 4500)
    return () => clearTimeout(timer)
  }, [notice])

  const cameraNames = useMemo(() => Object.fromEntries(cameras.map((camera) => [camera.id, camera.name])), [cameras])
  const online = cameras.filter((camera) => camera.status === 'online').length
  const attention = cameras.filter((camera) => camera.status === 'offline' || camera.status === 'degraded').length
  const canAcknowledge = user?.role === 'operator' || user?.role === 'admin'

  async function acknowledge(event: SentinelEvent) {
    setAckBusy(true)
    try {
      const updated = await eventApi.acknowledge(event.id)
      setEvents((current) => current.map((item) => (item.id === updated.id ? updated : item)))
      setSelected(updated)
      setNotice(`${event.id} acknowledged`)
    } catch (caught) {
      setNotice(errorMessage(caught))
    } finally {
      setAckBusy(false)
    }
  }

  async function refresh() {
    setRefreshing(true)
    await Promise.all([load(true), retryQueue()])
    setRefreshing(false)
  }

  return (
    <Screen refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={colors.accent} colors={[colors.accent]} />}>
      <View style={styles.header}>
        <View style={styles.headerLeft}>
          <View style={styles.liveDot}>
            <StatusDot color={error ? colors.danger : colors.success} size={8} />
          </View>
          <View>
            <Text style={styles.kicker}>SENTINEL · FIELD</Text>
            <Text style={styles.greeting}>{user?.name || 'Operator'}</Text>
            <Text style={styles.role}>
              {user ? `${user.role.toUpperCase()}${user.department_name ? ` · ${user.department_name}` : ''}` : 'SIGN-IN DISABLED'}
            </Text>
          </View>
        </View>
        <Pressable accessibilityRole="button" onPress={onSettings} style={styles.iconButton}>
          <Ionicons name="settings-outline" size={21} color={colors.textMuted} />
        </Pressable>
      </View>

      {error ? (
        <Banner tone="error" icon="cloud-offline-outline">
          {error}
        </Banner>
      ) : null}
      {notice ? (
        <Banner tone="success" icon="checkmark-circle-outline">
          {notice}
        </Banner>
      ) : null}
      {pendingCount > 0 ? (
        <Banner tone="warning" icon="cloud-upload-outline">
          {pendingCount} report{pendingCount === 1 ? '' : 's'} waiting to upload. {error ? 'They will retry when the server is reachable.' : ''}
        </Banner>
      ) : null}

      <View style={styles.metrics}>
        <Metric label="ONLINE" value={online} color={colors.success} icon="videocam-outline" />
        <Metric label="ATTENTION" value={attention} color={attention ? colors.warning : colors.textMuted} icon="warning-outline" />
        <Metric label="EVENTS 24H" value={stats?.total ?? 0} color={colors.accent} icon="pulse-outline" />
      </View>

      <Pressable
        accessibilityRole="button"
        onPress={onCapture}
        style={({ pressed }) => [styles.captureCta, { opacity: pressed ? 0.85 : 1 }]}
      >
        <View style={styles.captureIcon}>
          <Ionicons name="camera" size={24} color={colors.bg} />
        </View>
        <View style={styles.captureText}>
          <Text style={styles.captureTitle}>Report an incident</Text>
          <Text style={styles.captureBody}>Take a photo and send it with the camera status</Text>
        </View>
        <Ionicons name="chevron-forward" size={20} color={colors.textDim} />
      </Pressable>

      <View style={styles.section}>
        <SectionHeader
          title="Cameras"
          action={
            <Text style={styles.sectionMeta}>
              {cameras.length} total{updatedAt ? ` · ${relativeTime(new Date(updatedAt).toISOString())}` : ''}
            </Text>
          }
        />
        {loading && !cameras.length ? (
          <ActivityIndicator color={colors.accent} style={styles.loader} />
        ) : cameras.length === 0 ? (
          <Card>
            <EmptyState icon="videocam-off-outline" title="No cameras configured" body="Add cameras in the Sentinel desktop app." />
          </Card>
        ) : (
          <View style={styles.cameraList}>
            {cameras.map((camera) => (
              <View key={camera.id} style={styles.cameraRow}>
                <View style={[styles.cameraStatusBar, { backgroundColor: statusColor[camera.status] }]} />
                <View style={styles.cameraInfo}>
                  <View style={styles.cameraTitleRow}>
                    <Text style={styles.cameraName} numberOfLines={1}>{camera.name}</Text>
                    <Pill
                      label={STATUS_LABEL[camera.status]}
                      color={statusColor[camera.status]}
                      background={`${statusColor[camera.status]}22`}
                    />
                  </View>
                  <Text style={styles.cameraMeta} numberOfLines={1}>
                    {[camera.area, camera.id, camera.resolution ? `${camera.resolution.w}×${camera.resolution.h}` : null]
                      .filter(Boolean)
                      .join(' · ')}
                  </Text>
                  {camera.status !== 'online' && camera.status_reason ? (
                    <Text style={styles.cameraReason} numberOfLines={2}>{camera.status_reason}</Text>
                  ) : (
                    <Text style={styles.cameraSeen}>Last seen {relativeTime(camera.last_seen)}</Text>
                  )}
                </View>
              </View>
            ))}
          </View>
        )}
      </View>

      <View style={styles.section}>
        <SectionHeader title="Recent events" action={<Text style={styles.sectionMeta}>Newest first</Text>} />
        {events.length === 0 ? (
          <Card>
            <EmptyState icon="shield-checkmark-outline" title="No events yet" body="Analytics and field reports will appear here." />
          </Card>
        ) : (
          <View style={styles.eventList}>
            {events.map((event) => (
              <EventRow key={event.id} event={event} cameraName={cameraNames[event.camera_id]} onPress={() => setSelected(event)} />
            ))}
          </View>
        )}
      </View>

      <Modal visible={!!selected} transparent animationType="slide" onRequestClose={() => setSelected(null)}>
        <View style={styles.modalRoot}>
          <Pressable style={styles.backdrop} onPress={() => setSelected(null)} />
          {selected ? (
            <View style={styles.sheet}>
              <View style={styles.sheetHandle} />
              <ScrollView showsVerticalScrollIndicator={false} contentContainerStyle={styles.sheetContent}>
                {selected.snapshot_url ? (
                  <Image
                    source={{ uri: absoluteUrl(selected.snapshot_url)!, headers: authHeaders() }}
                    style={styles.sheetImage}
                    resizeMode="cover"
                  />
                ) : null}
                <View style={styles.sheetHeader}>
                  <View style={styles.sheetTitleWrap}>
                    <Text style={styles.sheetTitle}>{titleCase(selected.type)}</Text>
                    <Text style={styles.sheetSub}>
                      {selected.id} · {cameraNames[selected.camera_id] || selected.camera_id}
                    </Text>
                  </View>
                  <Pill
                    label={EVENT_STATUS_LABEL[selected.status]}
                    color={eventStatusColor[selected.status]}
                    background={`${eventStatusColor[selected.status]}22`}
                  />
                </View>
                <View style={styles.detailGrid}>
                  <Detail label="Time" value={eventTimestamp(selected)} />
                  <Detail label="Severity" value={SEVERITY_LABEL[selected.severity]} color={severityColor[selected.severity]} />
                  <Detail label="Camera" value={selected.camera_id} />
                  <Detail label="Source" value={selected.payload.source === 'mobile' ? 'Field report' : selected.payload.source === 'system' ? 'System' : 'Analytics'} />
                </View>
                {selected.note ? (
                  <View style={styles.noteBox}>
                    <Text style={styles.noteLabel}>NOTE</Text>
                    <Text style={styles.noteText}>{selected.note}</Text>
                  </View>
                ) : null}
                {selected.payload.camera_status?.length ? (
                  <View style={styles.statusSnapshot}>
                    <Text style={styles.noteLabel}>CAMERA STATUS AT CAPTURE</Text>
                    {selected.payload.camera_status.map((camera) => (
                      <View key={`${camera.camera_id}-${camera.ts}`} style={styles.snapshotRow}>
                        <StatusDot color={statusColor[camera.status] ?? colors.textDim} />
                        <Text style={styles.snapshotName} numberOfLines={1}>{camera.name || camera.camera_id}</Text>
                        <Text style={[styles.snapshotStatus, { color: statusColor[camera.status] ?? colors.textDim }]}>
                          {STATUS_LABEL[camera.status as keyof typeof STATUS_LABEL] ?? 'Unknown'}
                        </Text>
                      </View>
                    ))}
                  </View>
                ) : null}
                {selected.payload.device ? <Text style={styles.device}>Sent from {String(selected.payload.device)}</Text> : null}
                {canAcknowledge && selected.status === 'new' ? (
                  <PrimaryButton
                    label="Acknowledge event"
                    icon="checkmark-done-outline"
                    onPress={() => acknowledge(selected)}
                    loading={ackBusy}
                  />
                ) : null}
                <GhostButton label="Close" onPress={() => setSelected(null)} />
              </ScrollView>
            </View>
          ) : null}
        </View>
      </Modal>
    </Screen>
  )
}

function Metric({ label, value, color, icon }: { label: string; value: number; color: string; icon: keyof typeof Ionicons.glyphMap }) {
  return (
    <View style={styles.metric}>
      <Ionicons name={icon} size={16} color={color} />
      <Text style={[styles.metricValue, { color }]}>{value}</Text>
      <Text style={styles.metricLabel}>{label}</Text>
    </View>
  )
}

function EventRow({ event, cameraName, onPress }: { event: SentinelEvent; cameraName?: string; onPress: () => void }) {
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [styles.eventRow, { opacity: pressed ? 0.8 : 1 }]}>
      <View style={[styles.eventSeverity, { backgroundColor: severityColor[event.severity] }]} />
      {event.snapshot_url ? (
        <Image
          source={{ uri: absoluteUrl(event.snapshot_url)!, headers: authHeaders() }}
          style={styles.eventThumb}
          resizeMode="cover"
        />
      ) : (
        <View style={[styles.eventThumb, styles.eventThumbEmpty]}>
          <Ionicons name="image-outline" size={18} color={colors.textDim} />
        </View>
      )}
      <View style={styles.eventInfo}>
        <Text style={styles.eventTitle} numberOfLines={1}>{titleCase(event.type)}</Text>
        <Text style={styles.eventMeta} numberOfLines={1}>
          {cameraName || event.camera_id} · {eventTimestamp(event)}
        </Text>
        <View style={styles.eventPills}>
          <Pill
            label={EVENT_STATUS_LABEL[event.status]}
            color={eventStatusColor[event.status]}
            background={`${eventStatusColor[event.status]}1F`}
          />
          <Pill
            label={SEVERITY_LABEL[event.severity]}
            color={severityColor[event.severity]}
            background={`${severityColor[event.severity]}1F`}
          />
        </View>
      </View>
      <Ionicons name="chevron-forward" size={16} color={colors.textDim} />
    </Pressable>
  )
}

function Detail({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <View style={styles.detail}>
      <Text style={styles.detailLabel}>{label}</Text>
      <Text style={[styles.detailValue, color ? { color } : null]} numberOfLines={2}>{value}</Text>
    </View>
  )
}

const styles = StyleSheet.create({
  header: { flexDirection: 'row', alignItems: 'flex-start', justifyContent: 'space-between' },
  headerLeft: { flexDirection: 'row', gap: spacing.md, alignItems: 'flex-start' },
  liveDot: { marginTop: 5 },
  kicker: { color: colors.accent, fontSize: 10.5, fontWeight: '800', letterSpacing: 1.6 },
  greeting: { color: colors.text, fontSize: 26, fontWeight: '900', letterSpacing: -0.6, marginTop: 2 },
  role: { color: colors.textDim, fontSize: 10.5, fontWeight: '700', letterSpacing: 1, marginTop: 3 },
  iconButton: {
    width: 42,
    height: 42,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
    backgroundColor: colors.card,
    alignItems: 'center',
    justifyContent: 'center',
  },
  metrics: { flexDirection: 'row', gap: spacing.sm },
  metric: {
    flex: 1,
    backgroundColor: colors.card,
    borderRadius: radius.lg,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    padding: spacing.md,
    gap: 3,
  },
  metricValue: { fontSize: 25, fontWeight: '900', letterSpacing: -0.8, marginTop: 2 },
  metricLabel: { color: colors.textDim, fontSize: 9.5, fontWeight: '800', letterSpacing: 1 },
  captureCta: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    backgroundColor: colors.accentSoft,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: `${colors.accent}55`,
    borderRadius: radius.lg,
    padding: spacing.md,
  },
  captureIcon: {
    width: 46,
    height: 46,
    borderRadius: radius.md,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
  captureText: { flex: 1, gap: 2 },
  captureTitle: { color: colors.text, fontSize: 15, fontWeight: '800' },
  captureBody: { color: colors.textMuted, fontSize: 11.5, lineHeight: 16 },
  section: { gap: spacing.sm },
  sectionMeta: { color: colors.textDim, fontSize: 10.5, fontWeight: '600' },
  loader: { paddingVertical: spacing.xl },
  cameraList: { gap: spacing.sm },
  cameraRow: {
    flexDirection: 'row',
    backgroundColor: colors.card,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    overflow: 'hidden',
  },
  cameraStatusBar: { width: 4 },
  cameraInfo: { flex: 1, padding: spacing.md, gap: 4 },
  cameraTitleRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: spacing.sm },
  cameraName: { color: colors.text, fontSize: 14, fontWeight: '700', flex: 1 },
  cameraMeta: { color: colors.textDim, fontSize: 11 },
  cameraSeen: { color: colors.textMuted, fontSize: 10.5 },
  cameraReason: { color: colors.warning, fontSize: 10.5, lineHeight: 15 },
  eventList: { gap: spacing.sm },
  eventRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    backgroundColor: colors.card,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    padding: spacing.sm,
    paddingRight: spacing.md,
  },
  eventSeverity: { width: 3, alignSelf: 'stretch', borderRadius: 2 },
  eventThumb: { width: 58, height: 58, borderRadius: radius.sm, backgroundColor: colors.bgElevated },
  eventThumbEmpty: { alignItems: 'center', justifyContent: 'center' },
  eventInfo: { flex: 1, gap: 3 },
  eventTitle: { color: colors.text, fontSize: 13.5, fontWeight: '700' },
  eventMeta: { color: colors.textDim, fontSize: 10.5 },
  eventPills: { flexDirection: 'row', gap: 5, marginTop: 1 },
  modalRoot: { flex: 1, justifyContent: 'flex-end' },
  backdrop: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: colors.overlay },
  sheet: {
    maxHeight: '88%',
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
  },
  sheetHandle: {
    width: 42,
    height: 4,
    borderRadius: 2,
    backgroundColor: colors.borderStrong,
    alignSelf: 'center',
    marginTop: spacing.sm,
  },
  sheetContent: { padding: spacing.lg, gap: spacing.md },
  sheetImage: { width: '100%', aspectRatio: 4 / 3, borderRadius: radius.md, backgroundColor: colors.card },
  sheetHeader: { flexDirection: 'row', alignItems: 'flex-start', justifyContent: 'space-between', gap: spacing.md },
  sheetTitleWrap: { flex: 1, gap: 3 },
  sheetTitle: { color: colors.text, fontSize: 19, fontWeight: '800' },
  sheetSub: { color: colors.textDim, fontSize: 11.5 },
  detailGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm },
  detail: {
    width: '48%',
    backgroundColor: colors.card,
    borderRadius: radius.md,
    padding: spacing.md,
    gap: 4,
  },
  detailLabel: { color: colors.textDim, fontSize: 9.5, fontWeight: '800', letterSpacing: 0.8, textTransform: 'uppercase' },
  detailValue: { color: colors.text, fontSize: 12.5, fontWeight: '600', lineHeight: 17 },
  noteBox: { backgroundColor: colors.card, borderRadius: radius.md, padding: spacing.md, gap: 6 },
  noteLabel: { color: colors.textDim, fontSize: 9.5, fontWeight: '800', letterSpacing: 0.9 },
  noteText: { color: colors.text, fontSize: 13, lineHeight: 19 },
  statusSnapshot: { backgroundColor: colors.card, borderRadius: radius.md, padding: spacing.md, gap: 8 },
  snapshotRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  snapshotName: { flex: 1, color: colors.text, fontSize: 12.5 },
  snapshotStatus: { fontSize: 11, fontWeight: '700' },
  device: { color: colors.textDim, fontSize: 11, textAlign: 'center' },
})
