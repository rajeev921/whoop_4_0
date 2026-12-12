# Strap Lab 1.0

Strap Lab records one selected WHOOP 4.0 locally. The **Pixel 10** is the primary Bluetooth recorder. The **Mac** can take over in range, calculate the full daily report and reconcile readings with the phone. Either device can upload encrypted measurements to the same private Google Drive archive. Live capture can continue offline while storage and battery permit.

## Restore after losing a Mac

**The public repository contains the software, dependency lists, tests and setup instructions.** For Mac recovery, first retrieve `github.share` from the separate private recovery repository and regain access to the original Google Drive account. Drive holds the matching share, encrypted recovery package and encrypted measurements. A public clone contains neither recovery share. It can run the demo without personal data.

On an Apple Silicon replacement Mac, clone into a new directory.

```sh
umask 077
git clone https://github.com/rajeev921/whoop_4_0.git
cd whoop_4_0
```

Follow [Recovery](RECOVERY.md) to check the recovery package, authorize the original Drive and restore the installation. `./setup.sh` runs only `python3 -B provision_mac.py prepare`. It builds two isolated Python environments, the recorder, the phone bridge and the Swift encryption helper in a new installation directory. It refuses to overwrite an existing destination and starts no services.

After software preparation, `recover.py restore --share PATH` reconstructs the private state. `provision_mac.py check` validates the offline installation. Use `bind` only if a replacement Mac assigns a different Bluetooth identifier to the same confirmed strap. The final `register` step checks the Drive archive and starts the three login jobs. Old strap receipts require separate reconciliation.

For a replacement Pixel or an APK update, see [Rebuild the Android app](ANDROID-REBUILD.md). Keep a working phone installation intact during Mac recovery.

## Daily use

| Task | Guide |
| --- | --- |
| Record away from the Mac, sync and view reports | [Pixel 10 recorder](ANDROID.md) |
| Open an existing Mac dashboard with `./start.sh`, check streams or export a snapshot | [Mac operation](RUN-OFFLINE.md) |
| Understand sleep, strain, stress, recovery and health trends | [Daily monitoring](COACH.md) |
| Check uploads, verification and local cleanup | [Drive archive](BACKUPS.md) |
| Review the operating constraints | [Project goal](PROJECT-GOAL.md) |

Keep both recovery shares, databases, reports, Android installers, signing material, login credentials and the archive key outside this public checkout. A dashboard URL contains a session credential. Keep it private.

The experimental sleep classifier in `stages.json` uses Olivia Walch’s [PhysioNet sleep-accel v1.0.0](https://physionet.org/content/sleep-accel/1.0.0/) under the [ODC Attribution License](https://opendatacommons.org/licenses/by/1-0/). See [model limitations](COACH.md).

## Try it without hardware

Run these commands from the checkout with Python 3.10 or later. Each example uses synthetic data. Pick a fresh output path for each run.

```sh
python3 -B lab.py atlas --example --output example-patterns.html
python3 -B sensorlab.py simulate --out example-sensors
python3 -B lab.py demo
```

Open `example-patterns.html` for five-minute trends or `example-sensors/channels.html` for the packet simulator. The demo prints private local links for the dashboard and Patterns. It uses a temporary database. Press Ctrl+C to stop it. See [Sensor Lab](SENSOR-LAB.md) for replay and decoder tests and [Feature comparison](FEATURES.md) for the earlier prototype.

## Standalone CLI for older archives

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
