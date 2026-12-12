# Strap Lab 1.0

Strap Lab records a WHOOP 4.0 over Bluetooth and displays readings locally. This repository includes the Mac recorder and dashboards, Android app source, a strap simulator, tests, and tools for encrypted Google Drive backups and recovery.

**New here?** Try the demo, record on a Mac with your own strap, or build a standalone Pixel app. The full Pixel 10 and Mac system works on an enrolled installation. This release has no first-time installer for the complete system.

## What works from a fresh clone?

| Goal | Support in this release | Start here |
| --- | --- | --- |
| Explore the charts and sensor data | Ready with Python and synthetic data | [Run the demo](#run-the-demo) |
| Record your own strap on a Mac | Standalone live session with a local database | [Record on a Mac](#record-on-a-mac) |
| Record on a Pixel 10 | Requires building and signing your own Android app. No APK is included. | [Build the Pixel app](#build-the-pixel-app) |
| Switch automatically between Pixel and Mac, sync reports and back up to Drive | Implemented for enrolled devices. Initial setup still requires manual integration. | [Full system requirements](#full-system-requirements) |
| Replace a Mac and recover an existing archive | Requires your original private recovery share and Drive account | [Recover an existing installation](#recover-an-existing-installation) |

## Get the source

Use a private working directory outside cloud-synced folders. Run the examples below from the repository root.

```sh
umask 077
git clone https://github.com/rajeev921/whoop_4_0.git
cd whoop_4_0
```

## Run the demo

With Python 3.10 or later, try the dashboard without a strap, phone or Google account. Use fresh output paths for each run.

```sh
python3 -B lab.py atlas --example --output example-patterns.html
python3 -B sensorlab.py simulate --out example-sensors
python3 -B lab.py demo
```

Open `example-patterns.html` for five-minute trends or `example-sensors/channels.html` for simulated packets. The last command prints local dashboard links and uses a temporary database. Press Ctrl+C to stop it. See [Sensor Lab](SENSOR-LAB.md) for replay and decoder tests.

## Record on a Mac

You need your own charged WHOOP 4.0, a Mac with Bluetooth Low Energy, Python 3.10 or later and [uv](https://docs.astral.sh/uv/). Allow Bluetooth access when macOS prompts. Use one recorder at a time. Starting a second Bluetooth session can interrupt an existing one.

Scan for nearby straps. The command uses `requirements.txt` to load Bleak.

```sh
uv run --no-project --with-requirements requirements.txt python3 -B lab.py scan
```

Confirm which device is yours. Replace `YOUR_STRAP_ID` with the exact first column of its scan result. A strong signal alone cannot identify your strap.

```sh
uv run --no-project --with-requirements requirements.txt python3 -B lab.py live --device "YOUR_STRAP_ID" --standard
```

Open the full dashboard URL printed in Terminal. Wait for a current heart rate reading to confirm that data is arriving. The link can appear before Bluetooth connects. Keep it private because it contains a session credential.

- `--standard` requires standard heart rate notifications and includes beat intervals and battery data when available. It sends no vendor commands or history receipts.
- Press Ctrl+C to stop recording and close the dashboard. Use `python3 -B lab.py serve` to view saved readings later without connecting to Bluetooth.
- This session stores plaintext data in `~/.local/share/strap-lab/strap.sqlite`. It runs while the command is open. It has no automatic Drive backup, storage cleanup or Pixel handoff.

## Build the Pixel app

The Android source is under [mobile/android](mobile/android). The tested phone is a Pixel 10. Building on a Mac requires Python 3.11 or later, a JDK with `java`, `javac` and `keytool`, OpenSSL 3, and private Wi-Fi on `en0`. Review the [Android SDK requirements](ANDROID-REBUILD.md#trusted-android-tooling). The builder downloads and checks the pinned Android 36 tools unless you supply the SDK archives.

**For a new, independent phone installation only**, the example below sets the earliest accepted reading to the current time and creates a new signing identity and TLS certificates. Use new directories outside the checkout. If you already have a working app or recordings, follow the [update and recovery guide](ANDROID-REBUILD.md) instead.

```sh
umask 077
base="$HOME/Strap Lab Pixel Setup"
output="$HOME/Strap Lab Pixel Build"
mkdir -m 700 "$base" &&
  date +%s > "$base/collection-start" &&
  python3 -B mobile/rebuild.py --fresh --base "$base" --output "$output"
```

Transfer only `Strap-Lab-Pixel-1.2.zip` to the phone, extract it and open `Strap-Lab.apk`. Tap **Record**, allow Nearby devices and notifications, and confirm your strap. Restart recording after a phone reboot or force stop.

**Save both directories privately.** Future updates need the original signer, certificates, collection start and APK or ZIP. The [update builder](ANDROID-REBUILD.md#if-the-app-must-be-reinstalled-or-updated) expects `collection-start` under `--base` and the contents of `Private/` plus the original APK or ZIP together in a `Phone/` subdirectory of that base. Never send `Private/` to the phone or commit it to Git.

The phone can record and calculate local summaries independently. Building the APK does not pair the Mac or activate uploads. Without verified backups, the phone retains original readings and can pause capture as storage runs low.

## Full system requirements

On an enrolled system, the Pixel records first. The Mac can take over when awake and in range, calculate the detailed daily report and exchange readings with the phone over trusted Wi-Fi. Both devices can upload encrypted readings to the same private Drive archive. The phone needs periodic contact with the Mac to replenish its limited upload permissions.

| Component | What a new owner needs |
| --- | --- |
| Mac services | Apple Silicon Mac, Xcode Command Line Tools with Swift, Python 3.14, uv and OpenSSL 3. Allow Bluetooth and login jobs. |
| Strap and archive | Select your own strap, establish a collection start shared by both devices and initialize a private Mac database for that identity. |
| Pixel sync | Build with your own signing and TLS keys, install the matching Mac bridge, then enroll the phone on the same trusted Wi-Fi. Ordinary Mac–phone Bluetooth pairing is insufficient. |
| Drive and cleanup | Configure one personal Google Drive remote with `/opt/homebrew/bin/rclone` on the Mac. Create the private folder binding and encryption key, then verify the first upload by downloading and restoring it. |

**Where setup stops today.** `./setup.sh` prepares two Python environments, the recorder, the phone bridge and the encryption helper. It starts no services. There is no guided command to create the first strap selection, database, Drive binding and archive key together. `provision_mac.py register` expects an already paired phone and verified archive. `./start.sh` only opens a running dashboard. Never use another person's recovery files, credentials or installer to fill these gaps.

Once configured, background jobs attempt uploads about every 15 minutes. The Pixel keeps original frames for at least 24 hours and the Mac keeps full waveforms for at least 72 hours. Cleanup is automatic only after the [backup and verification checks](BACKUPS.md) pass.

### Measurements and limits

The Pixel shows recent pulse, interval-based HRV and activity summaries. The Mac adds waveform views, resting heart rate, breathing and recovery estimates, experimental sleep stages, training and stress trends, and a journal. Some views need several nights of data. Daily calculations currently use Berlin time.

High-rate motion and optical streams depend on firmware, battery and available storage. History cannot reconstruct every missed live waveform. The software does not provide calibrated SpO₂, skin temperature, battery capacity or biological age. See [Daily monitoring](COACH.md) for how the estimates are calculated.

## Recover an existing installation

Follow [Recovery](RECOVERY.md) on a replacement Mac. You need your own private `github.share` and the original Google Drive account. The public clone excludes both recovery shares, personal measurements and signing keys. Keep an existing Pixel installation intact during recovery.

## Daily use

| Task | Guide |
| --- | --- |
| Record away from the Mac, sync and view reports | [Pixel 10 recorder](ANDROID.md) |
| Open an existing Mac dashboard with `./start.sh`, check streams or export a snapshot | [Mac operation](RUN-OFFLINE.md) |
| Understand sleep, strain, stress, recovery and health trends | [Daily monitoring](COACH.md) |
| Check uploads, verification and local cleanup | [Drive archive](BACKUPS.md) |
| Review the operating constraints | [Project goal](PROJECT-GOAL.md) |
| Compare the original prototype with commercial features | [Historical feature comparison](FEATURES.md) |

Keep both recovery shares, databases, reports, Android installers, signing material, login credentials and the archive key outside this public checkout. A dashboard URL contains a session credential. Keep it private.

The experimental sleep classifier in `stages.json` uses Olivia Walch’s [PhysioNet sleep-accel v1.0.0](https://physionet.org/content/sleep-accel/1.0.0/) under the [ODC Attribution License](https://opendatacommons.org/licenses/by/1-0/). See [model limitations](COACH.md).

## Work with a standalone Mac archive

The original `lab.py` tools default to `~/.local/share/strap-lab/strap.sqlite` and operate separately from the continuous recorder. Use an existing personal CLI archive for these examples. Choose unused output names and keep the exported HTML and CSV files private. No Bluetooth connection is needed.

```sh
python3 -B lab.py check
python3 -B lab.py atlas --days 28 --tz Europe/Berlin --output ~/my-patterns.html
python3 -B lab.py report --hours 24 --output ~/strap-day.html
python3 -B lab.py export --output ~/strap-records.csv
```

`python3 -B lab.py serve` prints local browser links for the CLI archive. Patterns displays pulse, movement, rest, training, journal comparisons and coverage. CSV includes individual packet rows and beat intervals. The standalone `atlas` command accepts 1–90 days, `--until YYYY-MM-DD` and `--source history`. Use `python3 -B lab.py --help` for the full command list.

Keep legacy Bluetooth sessions and imports away from the continuous recorder's database. A competing client can interrupt live capture. The older `--advance` option can free history on the strap. Only the enrolled Mac recorder should send receipts for an active installation.

## Optional imports for a standalone archive

Preview selected Apple Health XML measurements or TCX workouts using trusted personal files. The following commands only preview. Adding `--apply` writes to the CLI archive.

```sh
python3 -B lab.py import-health --input ~/export.xml --fields weight,breaths,vo2
python3 -B lab.py import-health --input ~/activity.tcx --fields workout
```

Supported fields also include systolic and diastolic blood pressure. Imported readings retain timestamps and appear in Logbook under Other devices. Device identifiers and location coordinates are excluded. Unknown units in a selected field stop the batch.

## Local API and packet formats

The CLI and Mac dashboards use a loopback-only HTTP server. The URL fragment after `#` is a temporary bearer key. Supply it in the Authorization header for API calls, keep it out of shell history and discard it after use. See [Mac operation](RUN-OFFLINE.md) for additional endpoints and limits.

| Endpoint | Data |
| --- | --- |
| GET /api/patterns?days=28&source=auto | Five-minute summaries, notes, logbook and separate external readings. Optional until=YYYY-MM-DD. Source can be auto, history, standard, realtime or phone. The simulated server always serves its example. |
| POST /api/journal | JSON array such as `[{"date":"2026-12-01","tag":"Late dinner","value":1}]`. Use 1 for yes, 0 for no or -1 to clear. |
| GET /api/logbook | All personal entries and settings, each with a revision number |
| POST /api/logbook | JSON object such as `{"key":"2026-12-01","rev":0,"value":{"energy":4}}`. Use 0 for a new key and the current revision thereafter. The full value is replaced. A conflict returns 409. See logbook.py for allowed fields. |
| GET /api/check | Latest 120 seconds of recognized channels, contact and pulse summary. Optional end in Unix seconds. A median needs at least 96 usable seconds. |
| GET /api/status | Connection state, packet counts, first and last measured Unix timestamps and demo flag |
| GET /api/series?start=…&end=…&source=history | Up to 7 days, epoch seconds. Default last hour. Source is all, history or live. Rows contain last timestamp in bin, mean, min, max and count. |
| GET /api/packets?after=0&limit=100&raw=1 | Up to 500 packets in arrival order. Pass the last ID as after. Omit raw to skip original frame hex and waveforms. Identity responses are withheld. |
| GET /api/optical?start=…&end=… | Latest optical burst or null. The observed R11 profile has four arrays A–D and empty arrays for unavailable lanes. The legacy layout returns 419 candidates and fourth bytes. |
| GET /api/motion?start=…&end=… | Last 100-sample motion burst in window, or null |

## Interpreting raw data

- Standard heart rate and optional beat intervals use Bluetooth characteristic 0x2A37. Proprietary type 40 is experimental. Two streams can report the same heartbeat. Live time and historical device time can differ.
- History type 47 uses a version byte. Versions 12/24 provide candidate pulse, intervals, contact, gravity vectors, optical channels and temperature counts. Versions 5/7/9 have tentative pulse and interval support. Version 25 maps time and gravity on the documented 84-byte layout.
- Type 43 includes motion and optical bursts. The R11 layout exposes four candidate optical arrays. The implementation has no validated conversion from these counts to SpO₂ or degrees. Unrecognized payloads and recording gaps must remain distinguishable from measured values.

## Protocol references

Independent implementation informed by [NOOP protocol notes](https://github.com/wwsqhf/Whoop/blob/main/docs/PROTOCOL.md), [WHOOP 4.0 field maps](https://github.com/ryanbr/noop/blob/main/docs/BLE_REVERSE_ENGINEERING.md), [community history notes](https://github.com/andyguzmaneth/whoop4-ble/blob/main/docs/PROTOCOL.md), [compact HR layout](https://github.com/Asherlc/dofek/blob/main/docs/whoop-ble-protocol.md), and [Bleak](https://bleak.readthedocs.io/). These community descriptions differ by firmware. This implementation checks the standard zlib CRC32 format and stops on a mismatch.
