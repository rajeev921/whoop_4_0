# Strap Lab on Pixel 10

Strap Lab is independent and unaffiliated with WHOOP. Use only a strap you own or are authorized to use. Treat these experimental wellness estimates as personal trends. They cannot diagnose illness or guide medical treatment.

## Choose a recording mode

Tap **Record** and choose how the phone may use Bluetooth for this session. **Cancel** leaves recording off.

| Choice | What the phone can do |
| --- | --- |
| **Standard** | Subscribe to standard heart rate and available beat intervals, and read battery level. The strap must offer standard heart rate. The phone sends no proprietary queries or stream commands, even when reconnecting. |
| **Allow controls** | Query firmware and charge, start and stop compact pulse and high-rate motion and optical streams, and retry unfinished stops on the selected strap. High-rate capture can increase battery use and affect other Bluetooth clients. An unavailable vendor stream can fall back to standard pulse. A separately enrolled phone can also retrieve stored history and acknowledge verified copies, allowing the strap to release them. |

Allow Nearby devices and notifications when prompted. On first use, confirm the physical device when **Use this strap?** appears. The phone saves the selection for later connections. Pairing and a saved selection never grant permission to send proprietary controls. Choose **Allow controls** to keep using the full sensor features of an existing installation.

The service can record away from the Mac with the screen locked. Your choice covers automatic reconnects and handoffs for this recording. Use **Stop recording** in the app or notification to release Bluetooth. Tap **Record** again to change modes or restart after reboot or force stop. A dropped connection can prevent a stream stop from reaching the strap. The phone retries that cleanup only during an authorized **Allow controls** session. The Mac has separate recording settings.

## Existing installation

Follow [Android rebuild](ANDROID-REBUILD.md) from the source checkout to build this version with the existing signing identity. An archived installer can contain an older version without the mode selector. Open the signed APK directly on your Pixel, or extract `Strap-Lab.apk` from `Strap-Lab-Pixel-1.16.zip` in Files. Choose **Update**. Keep the existing app and its private database. With the original certificate and enrollment, a paired phone does not need another code.

Keep Android security checks enabled. Updating the app preserves the saved phone strap selection. The Mac keeps its own selection.

## Reading the phone dashboard

**Health** opens first. It shows live pulse and beat intervals, vitals, quiet rest, recovery, activity and daily trends. A synced Mac report adds coaching and sleep estimates. The local view runs without a Mac.

**Sensor** shows strap status, charge, waveform previews, coverage, packet inventory and device charts. Open this tab for recorder messages, sync, local storage and Drive verification. Rates and archived coverage are timestamped Mac observations. Missing readings appear as a dash.

Both tabs stay under the controls as you scroll. Switching tabs keeps the time window, recorder and sync session intact. The direct pulse trace shows the latest readings. Local and Mac history charts label their actual time windows.

During recording, the pulse indicator requires a reading within six seconds. Motion and optical each require a preview within ten seconds. These indicators describe recent signals. **Raw pairs** counts seconds with matching complete motion and optical frames collected on this phone since version 1.5, grouped by receipt time. The rolling motion cache stores at most 4,320 five-minute summaries. A sudden app exit can lose the latest minute of cache updates. This cache is separate from original recordings.

While visible, Health requests a local summary every three seconds and Sensor every five seconds. The phone skips hidden waveform rendering and retains the original timestamps on cached charts. Battery freshness uses the time of the charge reading independently of pulse. The seven visible days can draw on up to seven earlier dates for trend comparisons. The Mac archive refreshes separately every 15 seconds. “Recent pulse” requires a Mac report younger than 75 seconds with a pulse less than 30 seconds old. A fresh battery packet or a direct Pixel reading cannot satisfy that check. The local chart stays available even when the Mac has a recent report. If the live reading expires, Health uses the newest valid saved pulse, with its source and age. Motion alone cannot show a live pulse. Dots mark isolated samples across gaps.

**Last RR** shows the last accepted beat interval with its age. Five-minute HRV requires 60 valid successive pairs from one source. A valid pulse can arrive with no beat intervals. A saved HRV or quiet stress estimate shows its original window, and the current eligibility message stays visible. Recovery uses earlier nights for comparison, so the first opportunity for a score is the fourth qualifying night. The phone and Mac each require sufficient local coverage.

On update the Pixel can repair derived interval and movement history from up to 65,536 recent frame positions. Historical batches must still be intact, independently verified and acknowledged by the Mac to participate in this repair. New locally verified batches contribute even offline. Repair preserves original timestamps and sync cursors.

**Today** uses a Pixel recovery score when available. If the phone is missing earlier motion or interval evidence, the saved Mac report can supply a completed night and its score for the same local wake date. The time beside **Mac report** is when the report was generated. The source also appears above the overnight vitals. A Mac score never becomes a Pixel baseline night. Live pulse and quiet stress keep their own freshness checks. After midnight a saved score moves into history.

**Daily trends** combines the last seven calendar dates by wake date. Select a measure and tap a bar to check its source. **Quiet rest** is measured on the phone and **Mac sleep** is a separate estimate. Brief measured wrist turns and partially received blocks can connect quiet stretches on the phone. They contribute no rest minutes, HRV or breathing observations.

Tap a measure and then a day to inspect the trend. Stripes indicate missing values. The **Sleep** tab shows up to seven days of quiet rest, possible naps and separate rests, grouped by the local day each period ended. The phone looks for sustained low pulse and stillness at any hour. Brief interruptions can stay inside the same rest, with excluded blocks shown separately. A gap alone cannot confirm waking. After losing motion, the phone limits pulse-only extensions of a supported interval to four hours on each side.

These are estimates. Sitting still can look like rest. The phone evaluates quiet rest independently, while four-stage estimates appear in a synced Mac report. New high-rate motion readings include wrist rotation. Older movement summaries keep their original evidence.

Recovery needs three observed hours of rest, resting pulse, HRV and breathing, a confirmed end, and three earlier qualifying nights in the previous seven. The phone compares rest duration with your own history. The Mac uses estimated sleep against your goal. The two scores can differ. The quiet stress estimate requires current and earlier quiet motion and beat data. The optional saved Mac report below the phone panel has its own timestamp.

The phone now checks every five-minute window with usable HRV during the detected rest period for a stable breathing estimate. At least three windows must pass the breathing checks. **Ready · 3 of 3 nights** means three qualifying nights will be available for the next comparison. Today’s score uses only earlier nights. An older reference can expire as the seven-day window advances. Updating in place reuses the saved interval history.

## Privacy

Open **Sensor → Recording, privacy and wellness** on the phone to review how data moves. Standalone recording saves sensitive readings in private app storage. Pairing with your Mac enables automatic two-way sync. Optional encrypted Google Drive backups require a configured Mac. Mac HTML reports and CSV exports are unencrypted. Keep those files private. Without verified backups, originals can fill local storage and recording can pause.

## Recover a Bluetooth gap

After an in-place update, open Strap Lab on the same trusted Wi-Fi as the enrolled Mac. Start **Record → Allow controls** if recording is off. Leave the existing app and its storage intact. Check **Sensor** for history status, then choose **Health → 24h** for the overnight pulse chart. **Sync Mac** requests a dashboard report. Measurement exchange and history retrieval run automatically.

Offline retrieval requires the original confirmed strap, the original start time, and one authenticated exchange with a Mac that has separately authorized this phone for the existing post-start archive. The private enrollment file `pixel-history.json` in the Mac application support directory binds the archive selection, start time and Pixel source. It must remain private to this Mac. A new clone or a restored installation has no such grant by default. An offline phone retains its last grant until the next successful exchange. Stop recording on that phone to stop its use immediately.

In **Allow controls** the recorder checks firmware 41.17.4.0, clock agreement within five seconds, battery above 25%, free space and the strap’s storage range. The original frames and sensor timestamps are saved locally. After committing, an independent database connection reads the exact bytes back before a receipt can release that batch on the strap. Interrupted operations start with a fresh range check. Unknown ranges, missing frames and unverified writes pause recovery. The phone transfers the results to the Mac when they reconnect. The Mac requires matching archived batches and an actual strap range check to reconcile receipt progress.

Historical summaries can supply pulse and beat intervals. They cannot recreate missed full-rate motion and optical streams. Overnight trends and sleep estimates still require usable coverage. A Bluetooth connection by itself does not establish that the strap is measuring pulse.

## What runs where

- **Pixel** collects pulse and beat intervals, battery, and supported optical and motion frames. High-rate capture depends on a matching firmware response, signal, available storage and charge. The phone calculates a rolling pulse average, interval-based HRV, time at or above 100 bpm and an experimental daily cardio score locally. Lost or stale signals are marked. The last synced Mac report is available offline.
- **Mac** provides fallback recording and history retrieval. A phone performing its own recovery keeps priority. With older phones, the Mac can request a two-minute window on return after an outage, then allow at least three minutes of phone recording between catch-up windows. Once caught up, the normal check interval is 30 minutes. Live high-rate data missed during a disconnect cannot be reconstructed from historical summaries. Only the Mac runs the full dashboard analyses. Vitals, Sleep, Training, Stress and Weekly trends remain estimates subject to the limits in [Daily monitoring](COACH.md).
- **Both** save locally first. On the same private Wi-Fi the Mac connects out to port 28445 on the Pixel. The Pixel validates the Mac's private certificate and DNS name before sending its credential. Android sends original frames in sequence. The Mac checks identity, time, type and payload, commits with SQLite FULL durability and acknowledges the contiguous prefix. The return path contains Mac pulse, RR and battery observations plus a cursor. Origin tracking and retries prevent a loop. The Mac sends the detailed report separately on request. The Pixel does not keep a second copy of the Mac's raw waveforms.
- **Drive** receives encrypted uploads from each device. The Pixel can upload over mobile data. Google account credentials remain on the Mac. See [Backup and recovery](BACKUPS.md) for time limits, retention and restore checks.

## Handoff and troubleshooting

In **Allow controls**, a compact pulse stream that goes silent for 15 seconds can fall back to standard pulse. A zero reading alone cannot supply a pulse or establish why it is missing. The phone preserves working waveforms and advancing history while compact packets report zeros. A minute without usable measurements or evidence of valid pulse in recent verified history can trigger a fallback. A history session requires enough time left on the charge reading. The phone checks the transfer and local verification deadlines separately and keeps the overall 90-second limit. After a previously sustained compact stream, the phone can attempt one reconnect after 15 minutes. A history-enrolled phone with verified firmware also gets one retry after an early failure. This can briefly interrupt pulse. It requires fresh charge above 25%, space, ownership and no pending stream stops. Starting high-rate capture again requires fresh firmware and safety checks. Explicit **Standard** sessions never attempt this upgrade.

While the phone is recording, the normal sync interval is five seconds. The Mac finishes its Bluetooth cleanup before granting the phone control. If the Pixel stops or its heartbeat goes stale for 35 seconds, the Mac can resume scanning for the selected strap. Physical reconnection depends on range and the strap being available. After two minutes without usable phone measurements, the Mac can retry even if the app still reports a live link. A full, advancing sensor upload from an offline phone gets time to catch up. The Mac waits for Bluetooth shutdown before taking control. An active recording session watches Bluetooth state and retries when the radio returns. The Pixel can fall back to standard pulse after a minute without a usable compact pulse even when other sensors are active. If the phone is away from Wi-Fi it can attempt its own connection after a 15-second wait. A phone already recording keeps its working link when it rejoins Wi-Fi.

**Mac offline** can mean the Mac is asleep or the devices cannot reach one another. Keep the Mac signed in and on the same trusted Wi-Fi for local reconciliation. If discovery is blocked, use [Pixel Address.command](Pixel%20Address.command) for the private address displayed by the app. Enter `auto` to restore discovery. Leave the firewall settings alone. The older browser installer and QR download route are retired.

**Drive unverified** means the Pixel is holding its originals. A Mac receipt is distinct from a verified Drive restore. The phone reports its unsent count, space used, direct upload status and verified frame count. Check the Mac dashboard's Device & streams section for archive progress. Upload may wait for internet access or for new upload sessions from the Mac. Do not clear the application storage to fix a sync problem.

## First pairing on a new installation only

Use a signed APK from the private Phone directory. Open [Pair Android.command](Pair%20Android.command) only for a new enrollment. Enter the ten digits on the Pixel via **Pair Mac**. A new enrollment replaces the existing paired app. Keep the page private. A ticket expires after two hours or eight failed attempts. Opening the command for a new ticket invalidates the previous one.

## Build and verification

The builder in `mobile/build.py` expects JDK, OpenSSL 3, Android platform and build tools 36, the existing collection boundary and the Mac's private Phone directory. Keep the signer and server keys there. The APK contains the public trust anchor, DNS identity and collection cutoff. It contains no health database, Google credentials, signing key or pairing credential. The WebView is offline. Only the native uploader uses system trust for the Google upload endpoint.

Radio-free tests cover consent, packet fixtures, lease handoff, replay, SQL rollback, UI rendering, upload grants and encryption. The optional `python3 -B tests/pixel_interop.py --archive` compares four live reports locally through temporary TLS clients with an isolated synthetic sync database. Run these synthetic recorder checks from the source checkout with a local JDK.

```sh
classes="$(mktemp -d)"
src=mobile/android/src/local/straplab/phone
javac --release 11 -d "$classes" "$src"/RecordingMode.java "$src"/RecorderRole.java \
  "$src"/LiveGuard.java "$src"/PulseDecoder.java "$src"/HistoryReader.java mobile/android/tests/{Recorder,RecorderRecovery,HistoryReader}Test.java
java -cp "$classes" local.straplab.phone.RecorderTest
java -cp "$classes" local.straplab.phone.RecorderRecoveryTest
java -cp "$classes" local.straplab.phone.HistoryReaderTest
```
