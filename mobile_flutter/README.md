# Visio-IT VMS phone app (Flutter, Android)

Camera status, a small dashboard, events with their pictures, and acknowledge. Works from any network.

1. On the PC: Settings → Remote access → **Connect a phone**.
2. In the app: **Scan QR code**, then sign in with the same username and password as on the PC.

The PC must be on and online. Without your own Cloudflare address the PC gets a new temporary one at every start; the
app finds it by itself (`lib/rendezvous.dart` ↔ `backend/app/remote/rendezvous.py`).

```bash
flutter pub get
flutter test
flutter build apk --release        # build/app/outputs/flutter-apk/app-release.apk
```

GitHub Actions builds the APK on every pull request (to check it) and attaches it to the release of a `v*` tag.

### Signing key (do this once, before giving the app to owners)
Without your own key every build is signed with a throwaway debug key, and a new version cannot be installed over the
old one. Create a key, keep the file and passwords somewhere safe (losing them means users must reinstall), and add them
as repository secrets (GitHub → Settings → Secrets and variables → Actions):

```bash
keytool -genkeypair -v -keystore visio-release.jks -alias visio -keyalg RSA -keysize 2048 -validity 10000
base64 -i visio-release.jks | pbcopy      # Linux: base64 -w0 visio-release.jks
```
Secrets: `ANDROID_KEYSTORE_BASE64` (the copied text), `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` (`visio`),
`ANDROID_KEY_PASSWORD`. For local builds put the same values in `android/key.properties` (`storeFile=`,
`storePassword=`, `keyAlias=`, `keyPassword=`); it is git-ignored.

Not included: push notifications, field photo reports, live video.
