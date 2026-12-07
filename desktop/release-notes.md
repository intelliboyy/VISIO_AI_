**Pre-release: test on the site's PC and phone before relying on it.**

| File (under Assets) | For |
|---|---|
| `Visio-IT VMS_…_x64.msi` | Windows PC at the site. Everything is inside; nothing else to download or install |
| `Visio-IT-VMS-….apk` | Owner's Android phone |

1. **PC:** install the MSI and create the administrator. The installer is unsigned unless a trusted code-signing certificate is configured, so SmartScreen or endpoint protection may warn or block it.
   For WhatsApp, put the site's `visio-whatsapp.env` next to the setup file first, then add the owner's number under Settings → WhatsApp.
2. **Phone:** install the APK. If an older build refuses to update, uninstall it first.
3. **Connect:** PC → Settings → Remote access → **Connect a phone**; app → **Scan QR code** → sign in.

The PC must stay on, online, with the app window open. Cameras must be on the same network (or VPN) as the PC.
No push notifications or live video in the phone app yet.

**Remote access** uses a Cloudflare quick tunnel: no account needed, but its address changes at every start (paired phones
follow it automatically) and Cloudflare gives it no uptime guarantee. Some networks and firewalls block it; Settings →
Remote access now says so instead of staying on "connecting". For a fixed address, set up your own Cloudflare tunnel and
paste its token there.

### New in 1.2.3
- Fixed: on Windows, 1.2.2 showed "could not display this screen — Invalid time zone specified: UTC+05:30" on every
  screen. Use this version instead of 1.2.2.

### New in 1.2.2
- One layout on every screen: sidebar, top bar and status bar everywhere; every section has its own address, so Back,
  refresh and bookmarks work. On phones the sidebar becomes a menu.
- Fixed: editing a camera could clear its group; live wall tile names and footer were hidden; "Wall setup" did nothing;
  leaving a loading live wall could freeze the next screen for seconds.
- Light theme on every screen, preferences apply from the first screen, and disabled buttons look disabled (first-time
  setup lists what is still missing).
- Removed controls that did nothing (wall "Record", desktop notification toggles).
