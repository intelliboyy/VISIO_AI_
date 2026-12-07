import { Ionicons } from '@expo/vector-icons'
import { CameraView, useCameraPermissions, type CameraType } from 'expo-camera'
import * as Device from 'expo-device'
import * as Haptics from 'expo-haptics'
import { useEffect, useRef, useState } from 'react'
import {
  ActivityIndicator,
  Image,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native'
import { SafeAreaView } from 'react-native-safe-area-context'
import { ApiError, cameraApi, errorMessage, eventApi } from '../api'
import { Banner, Pill, PrimaryButton, StatusDot } from '../components'
import { pendingQueue } from '../queue'
import { colors, radius, severityColor, spacing, statusColor } from '../theme'
import type { Camera, Severity } from '../types'
import { SEVERITIES, SEVERITY_LABEL, STATUS_LABEL } from '../types'

type Shot = { uri: string; capturedAt: string }

export default function CaptureScreen({
  onQueueChanged,
  onSent,
}: {
  onQueueChanged: () => void
  onSent: (message: string) => void
}) {
  const cameraRef = useRef<CameraView>(null)
  const [permission, requestPermission] = useCameraPermissions()
  const [cameras, setCameras] = useState<Camera[]>([])
  const [cameraId, setCameraId] = useState('MOBILE')
  const [severity, setSeverity] = useState<Severity>('medium')
  const [note, setNote] = useState('')
  const [shot, setShot] = useState<Shot | null>(null)
  const [busy, setBusy] = useState(false)
  const [cameraReady, setCameraReady] = useState(false)
  const [facing, setFacing] = useState<CameraType>('back')
  const [flash, setFlash] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<{ tone: 'success' | 'warning'; message: string } | null>(null)

  useEffect(() => {
    cameraApi.list().then(setCameras).catch(() => undefined)
  }, [])

  async function capture() {
    if (!cameraRef.current || busy) return
    setBusy(true)
    setError(null)
    try {
      const picture = await cameraRef.current.takePictureAsync({ quality: 0.65, skipProcessing: false })
      if (!picture?.uri) throw new Error('The camera did not return a photo')
      setShot({ uri: picture.uri, capturedAt: new Date().toISOString() })
      void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium)
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setBusy(false)
    }
  }

  async function send() {
    if (!shot || busy) return
    setBusy(true)
    setError(null)
    const fresh = await cameraApi.list().catch(() => cameras)
    const cameraStatus = cameraApi.statusSnapshot(fresh)
    const device = Device.deviceName || Device.modelName || 'Android phone'
    const payload = {
      photoUri: shot.uri,
      cameraId,
      severity,
      note: note.trim(),
      capturedAt: shot.capturedAt,
      cameraStatus,
      device,
    }
    try {
      const event = await eventApi.upload(payload)
      setShot(null)
      setNote('')
      setResult({ tone: 'success', message: `Report ${event.id} sent to Sentinel` })
      onSent(event.id)
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success)
    } catch (caught) {
      const rejected = caught instanceof ApiError && caught.status >= 400 && caught.status < 500 &&
        ![401, 408, 429].includes(caught.status)
      if (rejected) {
        setError(errorMessage(caught))
      } else {
        try {
          await pendingQueue.add(payload)
          setShot(null)
          setNote('')
          setResult({ tone: 'warning', message: 'Saved on this phone. It will upload when Sentinel is reachable.' })
          onQueueChanged()
          void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning)
        } catch (queueError) {
          setError(errorMessage(queueError))
        }
      }
    } finally {
      setBusy(false)
    }
  }

  const selected = cameras.find((camera) => camera.id === cameraId)
  const device = Device.deviceName || Device.modelName || 'This phone'

  if (!permission) {
    return (
      <SafeAreaView style={styles.root} edges={['top']}>
        <View style={styles.center}>
          <ActivityIndicator color={colors.accent} />
        </View>
      </SafeAreaView>
    )
  }

  if (!permission.granted) {
    return (
      <SafeAreaView style={styles.root} edges={['top']}>
        <ScrollView contentContainerStyle={styles.permission}>
          <View style={styles.permissionIcon}>
            <Ionicons name="camera-outline" size={34} color={colors.accent} />
          </View>
          <Text style={styles.permissionTitle}>Camera access needed</Text>
          <Text style={styles.permissionBody}>
            Sentinel Field uses the camera only when you take a photo for an incident report. Photos are sent to your
            own Sentinel server.
          </Text>
          <PrimaryButton label="Allow camera" icon="camera-outline" onPress={requestPermission} />
        </ScrollView>
      </SafeAreaView>
    )
  }

  return (
    <SafeAreaView style={styles.root} edges={['top']}>
      <KeyboardAvoidingView style={styles.root} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <View style={styles.cameraArea}>
          {shot ? (
            <Image source={{ uri: shot.uri }} style={StyleSheet.absoluteFill} resizeMode="cover" />
          ) : (
            <CameraView
              ref={cameraRef}
              style={StyleSheet.absoluteFill}
              facing={facing}
              flash={flash ? 'on' : 'off'}
              onCameraReady={() => setCameraReady(true)}
            />
          )}
          <View style={styles.cameraTop}>
            <View style={styles.liveBadge}>
              <StatusDot color={shot ? colors.warning : colors.success} size={7} />
              <Text style={styles.liveText}>{shot ? 'REVIEW' : 'LIVE'}</Text>
            </View>
            <View style={styles.cameraTools}>
              {!shot ? (
                <>
                  <Pressable style={styles.tool} onPress={() => setFlash((value) => !value)}>
                    <Ionicons name={flash ? 'flash' : 'flash-off'} size={18} color={colors.text} />
                  </Pressable>
                  <Pressable style={styles.tool} onPress={() => setFacing((value) => (value === 'back' ? 'front' : 'back'))}>
                    <Ionicons name="camera-reverse-outline" size={19} color={colors.text} />
                  </Pressable>
                </>
              ) : null}
            </View>
          </View>

          {!shot ? (
            <View style={styles.pickerWrap}>
              <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.picker}>
                <CameraChip
                  active={cameraId === 'MOBILE'}
                  label="Field observation"
                  status="online"
                  onPress={() => setCameraId('MOBILE')}
                />
                {cameras.map((camera) => (
                  <CameraChip
                    key={camera.id}
                    active={cameraId === camera.id}
                    label={camera.name}
                    status={camera.status}
                    onPress={() => setCameraId(camera.id)}
                  />
                ))}
              </ScrollView>
            </View>
          ) : (
            <View style={styles.stamp}>
              <Ionicons name="time-outline" size={13} color={colors.white} />
              <Text style={styles.stampText}>{new Date(shot.capturedAt).toLocaleString()}</Text>
            </View>
          )}

          {!cameraReady && !shot ? (
            <View style={styles.cameraLoading}>
              <ActivityIndicator color={colors.white} />
              <Text style={styles.cameraLoadingText}>Starting camera…</Text>
            </View>
          ) : null}
        </View>

        <View style={styles.panel}>
          {result ? (
            <Banner tone={result.tone === 'success' ? 'success' : 'warning'} icon={result.tone === 'success' ? 'checkmark-circle-outline' : 'cloud-offline-outline'}>
              {result.message}
            </Banner>
          ) : null}
          {error ? (
            <Banner tone="error" icon="alert-circle-outline">
              {error}
            </Banner>
          ) : null}

          <View style={styles.panelHeader}>
            <View>
              <Text style={styles.panelKicker}>{shot ? 'REVIEW REPORT' : 'NEW FIELD REPORT'}</Text>
              <Text style={styles.panelTitle} numberOfLines={1}>
                {cameraId === 'MOBILE' ? 'Field observation' : selected?.name || cameraId}
              </Text>
            </View>
            <Pill label={`${device.slice(0, 22)}`} color={colors.textMuted} />
          </View>

          <View style={styles.severityRow}>
            {SEVERITIES.map((level) => (
              <Pressable
                key={level}
                onPress={() => setSeverity(level)}
                style={[
                  styles.severityChip,
                  {
                    borderColor: severity === level ? severityColor[level] : colors.border,
                    backgroundColor: severity === level ? `${severityColor[level]}22` : colors.card,
                  },
                ]}
              >
                <Text style={[styles.severityText, { color: severity === level ? severityColor[level] : colors.textMuted }]}>
                  {SEVERITY_LABEL[level]}
                </Text>
              </Pressable>
            ))}
          </View>

          <TextInput
            value={note}
            onChangeText={setNote}
            placeholder="What happened? (optional)"
            placeholderTextColor={colors.textDim}
            selectionColor={colors.accent}
            multiline
            maxLength={1000}
            style={styles.note}
          />

          {shot ? (
            <View style={styles.actions}>
              <Pressable style={styles.retake} onPress={() => setShot(null)} disabled={busy}>
                <Ionicons name="refresh-outline" size={17} color={colors.textMuted} />
                <Text style={styles.retakeText}>Retake</Text>
              </Pressable>
              <View style={styles.sendWrap}>
                <PrimaryButton label="Send report" icon="send-outline" onPress={send} loading={busy} />
              </View>
            </View>
          ) : (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Take photo"
              onPress={capture}
              disabled={busy || !cameraReady}
              style={({ pressed }) => [styles.shutterOuter, { opacity: busy || !cameraReady ? 0.5 : pressed ? 0.75 : 1 }]}
            >
              <View style={styles.shutterInner}>
                {busy ? <ActivityIndicator color={colors.bg} /> : <Ionicons name="camera" size={26} color={colors.bg} />}
              </View>
            </Pressable>
          )}
        </View>
      </KeyboardAvoidingView>
    </SafeAreaView>
  )
}

function CameraChip({
  active,
  label,
  status,
  onPress,
}: {
  active: boolean
  label: string
  status: Camera['status']
  onPress: () => void
}) {
  return (
    <Pressable
      onPress={onPress}
      style={[
        styles.chip,
        { borderColor: active ? colors.accent : 'rgba(255,255,255,0.16)', backgroundColor: active ? colors.accentSoft : 'rgba(7,11,20,0.62)' },
      ]}
    >
      <StatusDot color={statusColor[status]} size={7} />
      <Text style={[styles.chipText, { color: active ? colors.accent : colors.text }]} numberOfLines={1}>
        {label}
      </Text>
    </Pressable>
  )
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.bg },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  permission: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: spacing.lg, padding: spacing.xl },
  permissionIcon: {
    width: 78,
    height: 78,
    borderRadius: radius.xl,
    backgroundColor: colors.accentSoft,
    alignItems: 'center',
    justifyContent: 'center',
  },
  permissionTitle: { color: colors.text, fontSize: 22, fontWeight: '800' },
  permissionBody: { color: colors.textMuted, fontSize: 13.5, lineHeight: 20, textAlign: 'center', maxWidth: 320 },
  cameraArea: { flex: 1, backgroundColor: '#000', overflow: 'hidden' },
  cameraTop: {
    position: 'absolute',
    top: spacing.md,
    left: spacing.md,
    right: spacing.md,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  liveBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: radius.pill,
    backgroundColor: 'rgba(7,11,20,0.72)',
  },
  liveText: { color: colors.text, fontSize: 9.5, fontWeight: '800', letterSpacing: 1.2 },
  cameraTools: { flexDirection: 'row', gap: spacing.sm },
  tool: {
    width: 38,
    height: 38,
    borderRadius: radius.pill,
    backgroundColor: 'rgba(7,11,20,0.72)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  pickerWrap: { position: 'absolute', top: 62, left: 0, right: 0 },
  picker: { paddingHorizontal: spacing.md, gap: spacing.sm },
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: radius.pill,
    borderWidth: StyleSheet.hairlineWidth,
    maxWidth: 190,
  },
  chipText: { fontSize: 11.5, fontWeight: '700' },
  stamp: {
    position: 'absolute',
    left: spacing.md,
    bottom: spacing.md,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: radius.pill,
    backgroundColor: 'rgba(7,11,20,0.72)',
  },
  stampText: { color: colors.white, fontSize: 11, fontWeight: '700' },
  cameraLoading: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.sm,
    backgroundColor: 'rgba(7,11,20,0.35)',
  },
  cameraLoadingText: { color: colors.white, fontSize: 12, fontWeight: '600' },
  panel: {
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
    padding: spacing.lg,
    gap: spacing.md,
  },
  panelHeader: { flexDirection: 'row', alignItems: 'flex-start', justifyContent: 'space-between', gap: spacing.sm },
  panelKicker: { color: colors.accent, fontSize: 9.5, fontWeight: '800', letterSpacing: 1.4 },
  panelTitle: { color: colors.text, fontSize: 17, fontWeight: '800', marginTop: 2, maxWidth: 220 },
  severityRow: { flexDirection: 'row', gap: spacing.sm },
  severityChip: {
    flex: 1,
    alignItems: 'center',
    paddingVertical: 8,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
  },
  severityText: { fontSize: 11.5, fontWeight: '700' },
  note: {
    backgroundColor: colors.card,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    color: colors.text,
    fontSize: 13.5,
    lineHeight: 19,
    paddingHorizontal: spacing.md,
    paddingVertical: 11,
    minHeight: 62,
    maxHeight: 92,
    textAlignVertical: 'top',
  },
  actions: { flexDirection: 'row', gap: spacing.sm, alignItems: 'center' },
  retake: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: spacing.lg,
    height: 50,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
  },
  retakeText: { color: colors.textMuted, fontSize: 13, fontWeight: '700' },
  sendWrap: { flex: 1 },
  shutterOuter: {
    alignSelf: 'center',
    width: 74,
    height: 74,
    borderRadius: 37,
    borderWidth: 3,
    borderColor: `${colors.accent}66`,
    alignItems: 'center',
    justifyContent: 'center',
  },
  shutterInner: {
    width: 60,
    height: 60,
    borderRadius: 30,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
})
