# Strap Lab on Pixel 10

**Record** starts the phone recorder. **Stop recording** releases Bluetooth. The persistent Android notification has the same stop action. The service works independently of the visible dashboard, so the Pixel can record away from the Mac. Start recording again after a phone reboot or a force stop.

## Existing installation

Open the signed update from your Mac in Files, extract `Strap-Lab-Pixel-1.2.zip`, open `Strap-Lab.apk` and choose **Update**. Keep the existing app and its private database. The signer, certificate and enrollment carry over. New code entry is unnecessary on a paired phone.

On first use, tap **Record**. Allow Nearby devices and notifications. Confirm only your own strap when **Use this strap?** appears. The phone pins this selection for the next connection. The Mac keeps its original selection. Keep the Android security checks enabled.

## What runs where

- **Pixel** collects pulse and beat intervals, battery, and supported optical and motion frames. High-rate capture depends on a matching firmware response, signal, available storage and charge. The phone calculates a rolling pulse average, interval-based HRV, time at or above 100 bpm and an experimental daily cardio score locally. Lost or stale signals are marked. The last synced Mac report is available offline.
- **Mac** handles historical backfill and all strap receipts. It can take a short maintenance window, normally up to two minutes after 30 minutes when backfill is enabled and power allows it. Live high-rate data missed during a disconnect cannot be reconstructed from historical summaries. Only the Mac runs the full dashboard analyses. Vitals, Sleep, Training, Stress and Healthspan remain estimates subject to the limits in [Daily monitoring](COACH.md).
- **Both** save locally first. On the same private Wi-Fi the Mac connects out to port 28445 on the Pixel. The Pixel validates the Mac's private certificate and DNS name before sending its credential. Android sends original frames in sequence. The Mac checks identity, time, type and payload, commits with SQLite FULL durability and acknowledges the contiguous prefix. The return path contains Mac pulse, RR and battery observations plus a cursor. Origin tracking and retries prevent a loop. The Mac sends the detailed report separately on request. The Pixel does not keep a second copy of the Mac's raw waveforms.
- **Drive** receives encrypted uploads from each device. The Pixel can upload over mobile data. Google account credentials remain on the Mac. See [Backup and recovery](BACKUPS.md) for time limits, retention and restore checks.

## Handoff and troubleshooting

While the phone is recording, the normal sync interval is five seconds. The Mac finishes its Bluetooth cleanup before granting the phone control. If the Pixel stops or its heartbeat goes stale for 35 seconds, the Mac can resume scanning for the selected strap. Physical reconnection depends on range and the strap being available. After a two-minute unsuccessful phone acquisition, the Mac can retry. If the phone is away from Wi-Fi it can attempt its own connection after a 15-second wait. A phone already recording keeps its working link when it rejoins Wi-Fi.

**Mac offline** can mean the Mac is asleep or the devices cannot reach one another. Keep the Mac signed in and on the same trusted Wi-Fi for local reconciliation. If discovery is blocked, use [Pixel Address.command](Pixel%20Address.command) for the private address displayed by the app. Enter `auto` to restore discovery. Leave the firewall settings alone. The older browser installer and QR download route are retired.

**Drive unverified** means the Pixel is holding its originals. A Mac receipt is distinct from a verified Drive restore. The phone reports its unsent count, space used, direct upload status and verified frame count. Check the Mac dashboard's Device & streams section for archive progress. Upload may wait for internet access or for new upload sessions from the Mac. Do not clear the application storage to fix a sync problem.

## First pairing on a new installation only

Use a signed APK from the private Phone directory. Open [Pair Android.command](Pair%20Android.command) only for a new enrollment. Enter the ten digits on the Pixel via **Pair Mac**. A new enrollment replaces the existing paired app. Keep the page private. A ticket expires after two hours or eight failed attempts. Opening the command for a new ticket invalidates the previous one.

## Build and verification

The builder in `mobile/build.py` expects JDK, OpenSSL 3, Android platform and build tools 36, the existing collection boundary and the Mac's private Phone directory. Keep the signer and server keys there. The APK contains the public trust anchor, DNS identity and collection cutoff. It contains no health database, Google credentials, signing key or pairing credential. The WebView is offline. Only the native uploader uses system trust for the Google upload endpoint.

Radio-free tests cover packet fixtures, lease handoff, replay, SQL rollback, UI rendering, upload grants and encryption. The optional `python3 -B tests/pixel_interop.py --archive` compares four live reports locally through temporary TLS clients with an isolated synthetic sync database. Physical observations are recorded separately in the private project journal.
