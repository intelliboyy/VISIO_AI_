import { Ionicons } from '@expo/vector-icons'
import * as Device from 'expo-device'
import { useState } from 'react'
import { Image, KeyboardAvoidingView, Platform, StyleSheet, Text, View } from 'react-native'
import { AuthError, configureApi, errorMessage, fetchAuthStatus, mobileLogin } from '../api'
import { Banner, Card, Field, PrimaryButton, Screen } from '../components'
import { normalizeBase, sessionStore } from '../storage'
import { colors, radius, spacing } from '../theme'
import type { Tokens, User } from '../types'

export default function LoginScreen({
  initialBase,
  notice,
  onReady,
}: {
  initialBase: string
  notice?: string | null
  onReady: (base: string, tokens: Tokens | null, user: User | null) => void
}) {
  const [base, setBase] = useState(initialBase)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(notice ?? null)

  async function submit() {
    setError(null)
    setBusy(true)
    try {
      const serverBase = normalizeBase(base)
      const status = await fetchAuthStatus(serverBase)
      if (status.setup_required) {
        throw new Error('No administrator exists yet. Open the Sentinel desktop app on the server computer and create one first.')
      }
      if (!status.auth_enabled) {
        configureApi(serverBase, null)
        await sessionStore.saveBase(serverBase)
        await sessionStore.clear()
        onReady(serverBase, null, null)
        return
      }
      if (!username.trim() || !password) throw new Error('Enter your username and password')
      configureApi(serverBase, null)
      const deviceName = Device.deviceName || Device.modelName || 'Android phone'
      const result = await mobileLogin(username.trim(), password, deviceName)
      await sessionStore.saveBase(serverBase)
      await sessionStore.saveTokens(result.tokens)
      await sessionStore.saveUser(result.user)
      onReady(serverBase, result.tokens, result.user)
    } catch (caught) {
      if (caught instanceof AuthError) setError(caught.message)
      else setError(errorMessage(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Screen>
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={styles.flex}>
        <View style={styles.hero}>
          <View style={styles.logoWrap}>
            <Image source={require('../../assets/icon.png')} style={styles.logo} resizeMode="contain" />
          </View>
          <Text style={styles.title}>Sentinel Field</Text>
          <Text style={styles.subtitle}>
            Capture evidence, report an incident, and keep an eye on every camera from your phone.
          </Text>
        </View>

        {error ? (
          <Banner tone="error" icon="alert-circle-outline">
            {error}
          </Banner>
        ) : null}

        <Card>
          <Field
            label="SENTINEL SERVER"
            value={base}
            onChangeText={setBase}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
            placeholder="http://192.168.1.20:8000"
            hint="On the same Wi-Fi: the computer's address. From anywhere: the https address from Settings → Remote access."
          />
          <Field
            label="USERNAME"
            value={username}
            onChangeText={setUsername}
            autoCapitalize="none"
            autoCorrect={false}
            placeholder="operator"
            textContentType="username"
          />
          <View>
            <Field
              label="PASSWORD"
              value={password}
              onChangeText={setPassword}
              secureTextEntry={!showPassword}
              autoCapitalize="none"
              placeholder="••••••••"
              textContentType="password"
              onSubmitEditing={submit}
            />
            <Text style={styles.eye} onPress={() => setShowPassword((value) => !value)}>
              {showPassword ? 'Hide' : 'Show'}
            </Text>
          </View>
          <PrimaryButton label="Sign in" onPress={submit} loading={busy} icon="log-in-outline" />
        </Card>

        <View style={styles.footnote}>
          <Ionicons name="shield-checkmark-outline" size={15} color={colors.textDim} />
          <Text style={styles.footnoteText}>
            Your sign-in stays on this device. Events and photos are sent only to the server you enter above.
          </Text>
        </View>
      </KeyboardAvoidingView>
    </Screen>
  )
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  hero: { alignItems: 'center', paddingTop: spacing.xl, paddingBottom: spacing.md, gap: spacing.md },
  logoWrap: {
    width: 92,
    height: 92,
    borderRadius: radius.xl,
    backgroundColor: colors.card,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.borderStrong,
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
  },
  logo: { width: 92, height: 92 },
  title: { color: colors.text, fontSize: 28, fontWeight: '900', letterSpacing: -0.6 },
  subtitle: {
    color: colors.textMuted,
    fontSize: 13.5,
    lineHeight: 20,
    textAlign: 'center',
    maxWidth: 310,
  },
  eye: {
    position: 'absolute',
    right: spacing.md,
    top: 0,
    color: colors.accent,
    fontSize: 12,
    fontWeight: '700',
    paddingVertical: 4,
  },
  footnote: { flexDirection: 'row', gap: 8, paddingHorizontal: spacing.sm, alignItems: 'flex-start' },
  footnoteText: { flex: 1, color: colors.textDim, fontSize: 11.5, lineHeight: 17 },
})
