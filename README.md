# Strap Lab 1.0

Strap Lab is an independent Bluetooth recorder for personal fitness data on macOS and Android. The tested device is a WHOOP 4.0. This repository includes the Mac recorder and dashboards, Android app source, a strap simulator, tests, and tools for encrypted Google Drive backups and recovery.

> **Independent project.** WHOOP is a trademark of WHOOP, Inc. This project has no affiliation with WHOOP, Inc. and receives no sponsorship or endorsement from it. The name identifies compatible hardware.
>
> Use only devices and data you are authorized to access. The software calculates its own experimental fitness and wellness estimates. Do not rely on them for diagnosis, treatment, clinical monitoring or emergencies.
>
> Optional controls can change stream settings, replace an alarm or permit the strap to release stored records. Review the [operating limits](RUN-OFFLINE.md) and [sources and licensing](NOTICE.md) before use.

**New here?** Try the [demo](#run-the-demo) without any hardware, or follow the [installation guide](INSTALL.md) to set up your own strap, phone, Mac and backups from the beginning.

## What works from a fresh clone?

| Goal | What you need | Start here |
| --- | --- | --- |
| Explore the charts and sensor data | A Mac with uv. No strap, phone or account | [Run the demo](#run-the-demo) |
| Everything: phone records, Mac helps, both back up to your Drive | Apple Silicon Mac, WHOOP 4.0, Android phone, Google account | [Installation guide](INSTALL.md) |
| Only a quick live session on a Mac | Mac and strap | [Record on a Mac](#record-on-a-mac) |
| Only the phone app, without a Mac recorder | A Mac once, to build the app | [Build the Pixel app](#build-the-pixel-app) |
| Replace a Mac and recover an existing archive | Your own recovery file and Drive account | [Recovery](RECOVERY.md) |

The full setup was tested with one strap (firmware 41.17.4.0), one Pixel 10 and Apple Silicon Macs. Other hardware may need changes. [What was tested](INSTALL.md#what-was-tested-and-what-was-not) says exactly what.

## Get the source

Use a folder that is not synced to a cloud service, and keep personal data and recovery files outside it. Install [uv](https://docs.astral.sh/uv/) first, for example with `brew install uv`. It provides the right Python. Apple's own `python3` is too old.

```sh
git clone https://github.com/rajeev921/whoop_4_0.git strap-lab
cd strap-lab
```

## Run the demo

Try the dashboard without a strap, phone or Google account. Use fresh output paths for each run.

```sh
uv run --no-project --python 3.12 python -B lab.py atlas --example --output example-patterns.html
uv run --no-project --python 3.12 python -B sensorlab.py simulate --out example-sensors
uv run --no-project --python 3.12 python -B lab.py demo
```

Open `example-patterns.html` for five-minute trends or `example-sensors/channels.html` for simulated packets. The last command prints local dashboard links and uses a temporary database. Press Ctrl+C to stop it. See [Sensor Lab](SENSOR-LAB.md) for replay and decoder tests.

## Record on a Mac

This is a separate, simple session. For permanent recording use the [installation guide](INSTALL.md). You need your own charged WHOOP 4.0, a Mac with Bluetooth Low Energy and [uv](https://docs.astral.sh/uv/). Allow Bluetooth access when macOS prompts. Use one recorder at a time. Starting a second Bluetooth session can interrupt an existing one.

Scan for nearby straps. The command uses `requirements.txt` to load Bleak.

```sh
uv run --no-project --python 3.12 --with-requirements requirements.txt python -B lab.py scan
```

Confirm which device is yours. Replace `YOUR_STRAP_ID` with the exact first column of its scan result. A strong signal alone cannot identify your strap.

```sh
uv run --no-project --python 3.12 --with-requirements requirements.txt python -B lab.py live --device "YOUR_STRAP_ID" --standard
```

Open the full dashboard URL printed in Terminal. Wait for a current heart rate reading to confirm that data is arriving. The link can appear before Bluetooth connects. Keep it private because it contains a session credential.

- `--standard` is the default. It requires standard heart rate notifications and includes beat intervals and battery data when available. It sends no vendor commands or history receipts. `--vendor` explicitly allows proprietary live controls. `--raw` opts into high-rate capture and requires a duration of at most 300 seconds. These controls can increase battery use or interrupt other clients.
- A new standalone database fixes the collection start at first use unless you supply an authorized `--owned-since` timestamp in Unix seconds. Never use a time before you were entitled to the readings. Existing collection boundaries cannot be moved back. Use a fresh database for a new owner or if your old database lacks a boundary.
- Press Ctrl+C to stop recording and close the dashboard. Use `uv run --no-project --python 3.12 python -B lab.py serve` to view saved readings later without connecting to Bluetooth.
- This session stores plaintext data in `~/.local/share/strap-lab/strap.sqlite`. It runs while the command is open. It has no automatic Drive backup, storage cleanup or Pixel handoff.

## Build the Pixel app

The Android source is under [mobile/android](mobile/android). The tested model is a Pixel 10. This section builds the app alone. The [installation guide](INSTALL.md) builds it together with the Mac. You need the [tools from step 1](INSTALL.md#1-tools) and private Wi-Fi on `en0`.

**For a new, independent phone installation only**, the example below sets the earliest accepted reading to the current time and creates a new signing identity and TLS certificates. Use new directories outside the checkout. If you already have a working app or recordings, follow the [update and recovery guide](ANDROID-REBUILD.md) instead.

```sh
umask 077
base="$HOME/Strap Lab Pixel Setup"
output="$HOME/Strap Lab Pixel Build"
mkdir -m 700 "$base" &&
  date +%s > "$base/collection-start" &&
  uv run --no-project --python 3.14 python -B mobile/rebuild.py --fresh --base "$base" --output "$output"
```

Transfer the signed `Strap-Lab.apk` to the phone, or extract it from `Strap-Lab-Pixel-<version>.zip`. Open the APK and choose **Update** if already installed. Tap **Record** and choose **Standard** for Bluetooth heart rate or **Allow controls** for firmware and charge queries and high-rate stream controls. This choice covers the current session and its reconnects. Allow Nearby devices and notifications, then confirm your strap. Recording continues after a phone restart. Tap **Record** again after a force stop.

**Save both directories privately.** Future updates need the original signer, certificates, collection start and APK or ZIP. The [update builder](ANDROID-REBUILD.md#if-the-app-must-be-reinstalled-or-updated) expects `collection-start` under `--base` and the contents of `Private/` plus the original APK or ZIP together in a `Phone/` subdirectory of that base. Never send `Private/` to the phone or commit it to Git.

The [Pixel dashboard](ANDROID.md) works offline. It shows live signal status, seven days of trends, sleep with naps, resting pulse, HRV, breathing, cardio and estimates of recovery and stress when enough data is available. The [Mac dashboard](COACH.md) adds a 14-day explorer, experimental sleep stages and a timeline of paired motion and optical coverage. Both devices find sleep with the same rules, and you can correct the times on the phone. Building the APK does not pair the Mac or activate uploads. Without verified backups, the phone retains original readings and can pause capture as storage runs low.

The Pixel dashboard opens on **Health**. Select **Sensor** for battery, coverage, waveforms, packet counts, sync and storage. Switching tabs preserves the reporting window and recording session. See [Reading the phone dashboard](ANDROID.md#reading-the-phone-dashboard).

## How the full system works

The [installation guide](INSTALL.md) sets this up step by step with `./setup.sh`.

The Pixel records first. The Mac can take over when awake and in range, but leaves the strap to a phone that is only out of Wi-Fi reach. It also calculates detailed reports and exchanges readings over trusted Wi-Fi. Both devices upload to the same personal Drive, [the Pixel by itself](BACKUPS.md#independent-pixel-backup). No helper app is needed.

**Before pairing**, review what leaves each device. Paired devices exchange readings automatically. Mac backups can include journal entries. Pixel uploads may use mobile data. Downloaded HTML and CSV files are unencrypted. Anyone who obtains an export can read it. Never post recordings, diagnostic captures, credentials or dashboard links in an issue. Use the synthetic demo for bug reports.

Once configured, the Mac backs up about every 15 minutes. The Pixel uploads by itself about once an hour, or sooner when a full file is waiting, and needs no Mac for it once [its own upload links](BACKUPS.md#upload-links-without-the-mac) are set up. The Pixel keeps original frames for at least six hours and the Mac keeps raw frames for at least 48 hours. Cleanup is automatic only after the [backup and verification checks](BACKUPS.md) pass.

### Measurements and limits

The Pixel shows recent pulse, interval-based HRV and activity summaries. The Mac adds waveform views, resting heart rate, breathing and recovery estimates, experimental sleep stages, training and stress trends, and a journal. Some views need several nights of data. The Mac report uses the time zone of the Mac, Pixel daily summaries that of the phone.

High-rate motion and optical streams depend on firmware, battery and available storage. History cannot reconstruct every missed live waveform. The software does not provide calibrated SpO₂, skin temperature, battery capacity or biological age. See [Daily monitoring](COACH.md) for how the estimates are calculated.

## Recover an existing installation

Follow [Recovery](RECOVERY.md) on a replacement Mac. You need your own private `github.share` and the original Google Drive account. The source clone excludes both recovery shares, personal measurements and signing keys. Keep an existing Pixel installation intact during recovery.

## Daily use

| Task | Guide |
| --- | --- |
| Install everything, update or remove it | [Installation](INSTALL.md) |
| Record away from the Mac, sync and view reports | [Pixel 10 recorder](ANDROID.md) |
| Open an existing Mac dashboard with `./start.sh`, check streams or export a snapshot | [Mac operation](RUN-OFFLINE.md) |
| Understand sleep, strain, stress, recovery and health trends | [Daily monitoring](COACH.md) |
| Check uploads, verification and local cleanup | [Drive archive](BACKUPS.md) |
| Review the operating constraints | [Project goal](PROJECT-GOAL.md) |
| Compare the original prototype with commercial features | [Historical feature comparison](FEATURES.md) |

Keep both recovery shares, databases, reports, Android installers, signing material, login credentials and the archive key outside this source checkout. A dashboard URL contains a session credential. Keep it private.

The experimental sleep classifier in `stages.json` uses Olivia Walch’s [PhysioNet sleep-accel v1.0.0](https://physionet.org/content/sleep-accel/1.0.0/) under the [ODC Attribution License](https://opendatacommons.org/licenses/by/1-0/). See [model limitations](COACH.md).

## Work with a standalone Mac archive

The examples below need Python 3.10 or later. Without it, write `uv run --no-project --python 3.12 python` in place of `python3`. The original `lab.py` tools default to `~/.local/share/strap-lab/strap.sqlite` and operate separately from the continuous recorder. Use an existing personal CLI archive for these examples. Choose unused output names and keep the exported HTML and CSV files private. No Bluetooth connection is needed.

Standalone reports, exports and dashboard views require a saved collection start or a verified simulator database. If you have an older database without a start, preserve it separately. Use [Sensor Lab](SENSOR-LAB.md) with an explicit authorized start for inspection. Use a fresh path for new recordings.

```sh
python3 -B lab.py check
python3 -B lab.py atlas --days 28 --output ~/my-patterns.html
python3 -B lab.py report --hours 24 --output ~/strap-day.html
python3 -B lab.py export --output ~/strap-records.csv
```

`python3 -B lab.py serve` prints local browser links for the CLI archive. Patterns displays pulse, movement, rest, training, journal comparisons and coverage. CSV includes individual packet rows and beat intervals. The standalone `atlas` command accepts 1–90 days, `--until YYYY-MM-DD` and `--source history`. Use `python3 -B lab.py --help` for the full command list.

Keep standalone Bluetooth sessions and imports away from the continuous recorder's database. A competing client can interrupt live capture. Standalone `sync` and `watch` require both `--vendor` and `--owned-since` and can only preview history. A preview can save authorized readings in SQLite. `--advance` is disabled. The enrolled Mac and a separately authorized Pixel running **Allow controls** can send receipts for the selected archive. See [Bluetooth gap recovery](ANDROID.md#recover-a-bluetooth-gap). A receipt can let the strap discard records. Each recorder independently verifies its durable local copy before acknowledging a batch. Drive verification separately controls local cleanup.

## Optional imports for a standalone archive

Preview selected Apple Health XML measurements or TCX workouts using trusted personal files. The following commands only preview. Adding `--apply` writes to a CLI archive with a saved collection boundary. Only use files from your authorized period.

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
- History type 47 uses a version byte. Standalone previews accept the 104-byte versions 12 and 24 for candidate pulse, intervals, contact, gravity vectors, optical channels and temperature counts. Version 25 maps time and gravity on the documented 84-byte layout. The decoder has tentative support for versions 5, 7 and 9, which are excluded from standalone previews.
- Type 43 includes motion and optical bursts. The R11 layout exposes four candidate optical arrays. The implementation has no validated conversion from these counts to SpO₂ or degrees. Unrecognized payloads and recording gaps must remain distinguishable from measured values.

## Protocol references

Independent implementation informed by [NOOP protocol notes](https://github.com/wwsqhf/Whoop/blob/main/docs/PROTOCOL.md), [WHOOP 4.0 field maps](https://github.com/ryanbr/noop/blob/main/docs/BLE_REVERSE_ENGINEERING.md), [community history notes](https://github.com/andyguzmaneth/whoop4-ble/blob/main/docs/PROTOCOL.md), [compact HR layout](https://github.com/Asherlc/dofek/blob/main/docs/whoop-ble-protocol.md), and [Bleak](https://bleak.readthedocs.io/). These community descriptions differ by firmware. This implementation checks the standard zlib CRC32 format and stops on a mismatch.
