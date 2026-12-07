import { Ionicons } from '@expo/vector-icons'
import type { ReactElement, ReactNode } from 'react'
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  type TextInputProps,
  View,
} from 'react-native'
import { SafeAreaView } from 'react-native-safe-area-context'
import { colors, radius, spacing } from './theme'

export function Screen({
  children,
  scroll = true,
  refreshControl,
}: {
  children: ReactNode
  scroll?: boolean
  refreshControl?: ReactElement
}) {
  const content = scroll ? (
    <ScrollView
      contentContainerStyle={styles.scrollContent}
      keyboardShouldPersistTaps="handled"
      showsVerticalScrollIndicator={false}
      refreshControl={refreshControl}
    >
      {children}
    </ScrollView>
  ) : (
    <View style={styles.flex}>{children}</View>
  )
  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      {content}
    </SafeAreaView>
  )
}

export function Card({ children, style }: { children: ReactNode; style?: object }) {
  return <View style={[styles.card, style]}>{children}</View>
}

export function SectionHeader({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <View style={styles.sectionHeader}>
      <Text style={styles.sectionTitle}>{title}</Text>
      {action}
    </View>
  )
}

export function Pill({
  label,
  color = colors.textMuted,
  background = 'rgba(148, 163, 184, 0.12)',
}: {
  label: string
  color?: string
  background?: string
}) {
  return (
    <View style={[styles.pill, { backgroundColor: background }]}>
      <Text style={[styles.pillText, { color }]}>{label}</Text>
    </View>
  )
}

export function StatusDot({ color, size = 9 }: { color: string; size?: number }) {
  return <View style={{ width: size, height: size, borderRadius: size / 2, backgroundColor: color }} />
}

export function PrimaryButton({
  label,
  onPress,
  loading = false,
  disabled = false,
  icon,
  tone = 'accent',
}: {
  label: string
  onPress: () => void
  loading?: boolean
  disabled?: boolean
  icon?: keyof typeof Ionicons.glyphMap
  tone?: 'accent' | 'danger'
}) {
  const bg = tone === 'danger' ? colors.danger : colors.accent
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled || loading}
      style={({ pressed }) => [
        styles.primaryButton,
        { backgroundColor: bg, opacity: disabled ? 0.45 : pressed ? 0.82 : 1 },
      ]}
    >
      {loading ? (
        <ActivityIndicator color={colors.bg} />
      ) : (
        <>
          {icon ? <Ionicons name={icon} size={18} color={colors.bg} /> : null}
          <Text style={styles.primaryButtonText}>{label}</Text>
        </>
      )}
    </Pressable>
  )
}

export function GhostButton({
  label,
  onPress,
  icon,
  disabled = false,
}: {
  label: string
  onPress: () => void
  icon?: keyof typeof Ionicons.glyphMap
  disabled?: boolean
}) {
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled}
      style={({ pressed }) => [styles.ghostButton, { opacity: disabled ? 0.4 : pressed ? 0.7 : 1 }]}
    >
      {icon ? <Ionicons name={icon} size={16} color={colors.textMuted} /> : null}
      <Text style={styles.ghostButtonText}>{label}</Text>
    </Pressable>
  )
}

export function Field({
  label,
  hint,
  ...props
}: TextInputProps & { label: string; hint?: string }) {
  return (
    <View style={styles.field}>
      <Text style={styles.fieldLabel}>{label}</Text>
      <TextInput
        placeholderTextColor={colors.textDim}
        selectionColor={colors.accent}
        {...props}
        style={[styles.input, props.multiline ? styles.inputMultiline : null, props.style]}
      />
      {hint ? <Text style={styles.fieldHint}>{hint}</Text> : null}
    </View>
  )
}

export function EmptyState({
  icon = 'file-tray-outline',
  title,
  body,
}: {
  icon?: keyof typeof Ionicons.glyphMap
  title: string
  body?: string
}) {
  return (
    <View style={styles.empty}>
      <Ionicons name={icon} size={28} color={colors.textDim} />
      <Text style={styles.emptyTitle}>{title}</Text>
      {body ? <Text style={styles.emptyBody}>{body}</Text> : null}
    </View>
  )
}

export function Banner({
  tone = 'info',
  icon = 'information-circle-outline',
  children,
}: {
  tone?: 'info' | 'error' | 'success' | 'warning'
  icon?: keyof typeof Ionicons.glyphMap
  children: ReactNode
}) {
  const palette = {
    info: { color: colors.accent, bg: colors.accentSoft },
    error: { color: colors.danger, bg: colors.dangerSoft },
    success: { color: colors.success, bg: colors.successSoft },
    warning: { color: colors.warning, bg: colors.warningSoft },
  }[tone]
  return (
    <View style={[styles.banner, { backgroundColor: palette.bg, borderColor: `${palette.color}44` }]}>
      <Ionicons name={icon} size={17} color={palette.color} />
      <Text style={[styles.bannerText, { color: palette.color }]}>{children}</Text>
    </View>
  )
}

export function Divider() {
  return <View style={styles.divider} />
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  flex: { flex: 1 },
  scrollContent: { padding: spacing.lg, paddingBottom: spacing.xxl * 2, gap: spacing.lg },
  card: {
    backgroundColor: colors.card,
    borderRadius: radius.lg,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    padding: spacing.lg,
    gap: spacing.md,
  },
  sectionHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  sectionTitle: {
    color: colors.textMuted,
    fontSize: 12,
    fontWeight: '700',
    letterSpacing: 1.4,
    textTransform: 'uppercase',
  },
  pill: { paddingHorizontal: 9, paddingVertical: 4, borderRadius: radius.pill, alignSelf: 'flex-start' },
  pillText: { fontSize: 11, fontWeight: '700', letterSpacing: 0.2 },
  primaryButton: {
    minHeight: 50,
    borderRadius: radius.md,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
    paddingHorizontal: spacing.lg,
  },
  primaryButtonText: { color: colors.bg, fontSize: 15, fontWeight: '800', letterSpacing: 0.2 },
  ghostButton: {
    minHeight: 42,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 7,
    paddingHorizontal: spacing.lg,
  },
  ghostButtonText: { color: colors.textMuted, fontSize: 13, fontWeight: '700' },
  field: { gap: 7 },
  fieldLabel: { color: colors.textMuted, fontSize: 12, fontWeight: '700', letterSpacing: 0.5 },
  input: {
    backgroundColor: colors.bgElevated,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
    borderRadius: radius.md,
    color: colors.text,
    fontSize: 15,
    paddingHorizontal: spacing.md,
    paddingVertical: 13,
  },
  inputMultiline: { minHeight: 84, textAlignVertical: 'top' },
  fieldHint: { color: colors.textDim, fontSize: 11, lineHeight: 16 },
  empty: { alignItems: 'center', gap: 7, paddingVertical: spacing.xl },
  emptyTitle: { color: colors.textMuted, fontSize: 14, fontWeight: '700' },
  emptyBody: { color: colors.textDim, fontSize: 12, textAlign: 'center', maxWidth: 260, lineHeight: 17 },
  banner: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 8,
    padding: spacing.md,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
  },
  bannerText: { flex: 1, fontSize: 12.5, lineHeight: 18, fontWeight: '600' },
  divider: { height: StyleSheet.hairlineWidth, backgroundColor: colors.border },
})
