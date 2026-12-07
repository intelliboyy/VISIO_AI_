# Security — Visio-IT VMS

## Accounts and access
* Everyone signs in. The first start creates the administrator account (only possible on the computer running the
  app); administrators add further users under **Users** with one of three roles: **Viewer** (watch cameras, events,
  analytics), **Operator** (also run analyses and acknowledge events), **Administrator** (everything).
* Passwords are stored as salted PBKDF2-SHA256 hashes. Repeated wrong passwords lock the account for 15 minutes.
  Sessions last 30 days on a device unless you sign out; "Sign out everywhere", a password change, a role change or
  disabling the account ends the user's other sessions.
* Camera passwords are encrypted at rest with a key stored in the data folder (`secret.key`); keep a backup of the
  whole data folder together.
* Every sign-in and every change (users, cameras, analysis sessions, settings, event acknowledgements) is recorded in
  the **Audit log**, without passwords or camera addresses.
* Live video for viewers on other computers requires a short-lived token of a signed-in user.

## What the app exposes
* All services (web interface/API, video server, WebRTC) listen on **127.0.0.1 only**. Nothing is reachable from the
  network, so no firewall rule is created or needed (Remote access, below, is the exception you switch on).
* Data (cameras, events, snapshots, settings, camera passwords) is stored locally in `%LOCALAPPDATA%\VisioIT Solutions\Visio-IT VMS`.
  Anyone with access to your Windows account can read it: protect the account, and use a separate camera account
  with view-only rights where your cameras support it.
* The app connects to the cameras you add (any network; an administrator may restrict them with
  `VMS_CAMERA_ALLOWED_NETS`). Plain `rtsp://` video is not encrypted: over the internet use `rtsps://` or a VPN.
* Alerts are the other outbound connections, made only once an administrator sets them up:
  * **E-mail**: your SMTP server receives the event details and, if the option is on, the snapshot.
  * **WhatsApp**: your Whatomate server receives the recipients' numbers, camera name, time, event type and snapshot,
    and delivers them through WhatsApp (Meta). The API key entered in Settings is encrypted at rest.
* **Remote access** (off until an administrator connects a phone; Settings → Remote access): `cloudflared` opens an
  outbound Cloudflare Tunnel (by default a quick tunnel with a temporary address) to a separate gateway on 127.0.0.1. The gateway serves only what the phone app needs (sign-in, camera status, events with
  their picture and clip, acknowledge, field reports, notification registration). It never treats a remote caller as
  this computer, accepts only Bearer tokens, refuses everything while sign-in is off, and limits request size and rate.
  Cloudflare terminates the encryption and can see this traffic. Use strong passwords: the sign-in page is reachable
  from the internet, and 5 wrong passwords lock that username for 15 minutes.
* The pairing QR code holds the address and a key, no password. With a temporary address the app posts it, encrypted
  with that key, to `ntfy.sh` so paired phones find the PC again.
* Cameras are not exposed by remote access, and camera addresses are left out of what a remote caller sees.
* STOP / START replies reach the app only if you publish its `/hooks/whatsapp` path through your own reverse proxy or
  tunnel. Forward that path only; each delivery is checked against your webhook secret.

## Supported versions
Only the latest release receives fixes. Update by installing the newest installer over the old one (your data is
kept).

## Reporting a vulnerability
Please report security problems privately through the **Security** tab of the project's GitHub repository
("Report a vulnerability"), or open an issue without exploit details and ask for a private contact. Include the
version (Help → About), what you did, and what happened. We aim to acknowledge reports within 7 days.
