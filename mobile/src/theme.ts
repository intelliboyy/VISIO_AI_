import type { CameraStatus, EventStatus, Severity } from './types'

export const colors = {
  bg: '#070B14',
  bgElevated: '#0B1220',
  card: '#101827',
  cardAlt: '#141E30',
  border: '#1E2A3D',
  borderStrong: '#2B3B55',
  text: '#E8EFFA',
  textMuted: '#8FA2BC',
  textDim: '#64748B',
  accent: '#38BDF8',
  accentDeep: '#0284C7',
  accentSoft: 'rgba(56, 189, 248, 0.14)',
  success: '#22C55E',
  successSoft: 'rgba(34, 197, 94, 0.14)',
  warning: '#F59E0B',
  warningSoft: 'rgba(245, 158, 11, 0.14)',
  danger: '#EF4444',
  dangerSoft: 'rgba(239, 68, 68, 0.14)',
  critical: '#FB7185',
  white: '#FFFFFF',
  black: '#000000',
  overlay: 'rgba(3, 7, 18, 0.82)',
}

export const statusColor: Record<CameraStatus | 'unknown', string> = {
  online: colors.success,
  connecting: colors.accent,
  degraded: colors.warning,
  offline: colors.danger,
  unknown: colors.textDim,
}

export const severityColor: Record<Severity, string> = {
  info: colors.textMuted,
  low: '#60A5FA',
  medium: colors.warning,
  high: '#FB923C',
  critical: colors.critical,
}

export const eventStatusColor: Record<EventStatus, string> = {
  new: colors.accent,
  acknowledged: colors.warning,
  resolved: colors.success,
  false_positive: colors.textDim,
}

export const radius = { sm: 8, md: 12, lg: 18, xl: 26, pill: 999 }
export const spacing = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32 }
