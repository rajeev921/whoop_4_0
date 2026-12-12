# Sensor Lab and the offline simulator

Strap Lab is an independent project with experimental WHOOP 4.0 compatibility.

**What you can verify now.** The offline peripheral generates Bluetooth-style notifications, splits vendor packets into chunks, handles a small set of digital commands and drives the same collector, CRC checks, stream reassembly, decoder, SQLite and report logic used on the PC. You can compare the stored samples against the generated values, replay a session and check the response to missing or damaged messages.

**What needs the device.** Real pairing, signal quality, optical channel selection, precise sampling frequencies, flash retention, simultaneous streaming and firmware behavior require a physical test. This is a protocol simulator. It cannot grant firmware privileges or verify a circuit model, and it does not simulate tissue optics, the optical front end, sensor registers, clock drift or a radio link.

## 1. Which signals could be accessible?

WHOOP describes three green emitters, a red emitter, an infrared emitter and four photodiodes on the 4.0. That hardware inventory does not imply twenty separate optical streams. The processor can select, combine, filter and decimate optical readings before the Bluetooth interface sees them. Elevated permissions on a computer affect its own OS. They do not create access to internal strap registers. This program requires no root shell, cloud token, firmware update or WHOOP login. A paired device and firmware that permits the relevant outputs are still necessary.

| Path | What the decoder can extract | Boundary |
| --- | --- | --- |
| Standard Heart Rate 0x2A37 | HR, optional beat intervals in 1/1024 s ticks, optional contact and energy fields | Depends on broadcast support and mode. The energy field is optional. |
| Standard Battery 0x2A19 | Reported percentage | May be missing or constant. Keep separate from vendor estimates. |
| WHOOP response type 36, operation 26 | Candidate battery percentage from a little-endian word divided by ten | The standalone workbench excludes undated responses from real captures. Standard battery readings use their local receipt time. |
| Type 40 compact | HR, RR in ms, device seconds and subsecond word | Supports 20- and 24-byte inner packets. Sequence changes, including wrap, are allowed. Live trend time stays on PC receipt time. |
| Type 43, 1,917-byte payload | 100 signed samples on each accelerometer and gyroscope axis, plus pulse and RR if header is plausible | 1,928 bytes on the wire. Exact counts remain available. Scaling assumes 4,096 counts/g and 2,000/32,768 °/s per count. No fixed timing guarantee. |
| Type 43, 1,921-byte payload | The v0.9 decoder recognizes four 50-position arrays on the selected R11 layout. The legacy simulator uses 419 candidate values and their fourth bytes. | 1,932 bytes on the wire. One block can be inactive while the other carries valid samples. No wavelength assignment or independent photodiode mapping. |
| Type 47, v24 and provisional v12 | HR, intervals, two vector triples, raw optical fields, contact word, thermal counts, ambient, LED drive and two unresolved words | This build accepts the 104-byte frame for this map. Other sizes are excluded from real previews. Matching vector triples are counted, since these can be copies. |
| Type 47, v25 | Timestamp and three signed movement values | Accepts 84-byte frames. No invented pulse, optical or thermal data. The standalone preview excludes older provisional layouts. |
| Type 48 and 49 | Events and history boundaries | Real captures use markers only to end a transfer. They exclude event and marker payloads. |
| Other packet layouts | Explore unrecognized types with synthetic fixtures | Real sessions discard unknown layouts and fragments. |

Each count in the workbench represents a **field**, which can include a timestamp-related value, raw word, event, copied vector or multiple streams of the same pulse. The 31-item inventory is a selection of measured and auxiliary fields. It is not a sensor count. Temperature, oxygen and respiration are separate calibration or algorithm problems. In particular, previous names for bytes 80 and 82 have been retired because independent captures found constant words. Byte 55 is kept verbatim. The analysis conservatively excludes zero as possible loss of contact. That heuristic may exclude good data and does not establish a validated wear detector.

## 2. Run without hardware

Use Python 3.10 or later from the repository root. The simulator needs no Bluetooth package. Each output directory must be new.

```bash
python3 -B sensorlab.py simulate --profile full --seconds 24 --chunk 41 --out sim-01
python3 -B sensorlab.py replay --input sim-01/capture.ndjson --out repeat-01
python3 -B sensorlab.py waves --input sim-01/recording.sqlite --out samples-01
python3 -B lab.py serve --db sim-01/recording.sqlite
```

Open `sim-01/channels.html`. Select the optical trace, its fourth byte or any motion axis. Choose a frame, move across the plot and export a burst. The whole-session CSV files preserve exact signed counts. The separate raw dashboard served by lab.py has the most recent burst in a selected time range. Patterns normally needs several minutes to days. A 24-second simulation is intentionally too short for daily analytics.

The default fixture generates a synthetic pulse and motion in software. It assumes 419 positions per generated second for the test waveform and 100 per axis for motion. It combines separate simulated live and history sessions. It does not show that simultaneous modes are supported on the strap. The simulated sensor clock is fixed for reproducibility. Arrival times are generated, not measured latencies. The heart and optical waveforms are deliberately simple.

| Profile | What to check |
| --- | --- |
| full | Separate raw and v24 history sessions. At 24 seconds with chunk 41, expect 2,430 trace entries, 126 stored packets, 24 optical bursts and 24 motion bursts. |
| standard | Standard HR and battery only. No raw waveform fabricated. |
| motion | Live motion available without an optical burst. |
| v25 | Live bursts, followed by movement-only history. The history rows have no HR. |
| unknown | An unsupported type-43 length remains archived. |
| damaged | Last CRC is corrupted. The command exits with an error and saves partial observations. |
| truncated | A pending partial frame is flagged. Strict replay refuses the incomplete capture. |
| silent | Battery responses without sensor output. The report warns about missing measurements. |

Use `--chunk 2` to stress reassembly, or `--chunk 244` for larger synthetic chunks. This parameter is not a negotiated hardware MTU. To repeat the tests run `python3 -B -m unittest discover -s tests` and optionally `node tests/channels.js sim-01/channels.html`. The JavaScript checks use a simulated document.

## 3. Record only your own measurements

Use your own charged strap. Follow the normal OS pairing prompts and stop competing recorders first. Check the terms applicable to your device and use only controls you are authorized to request. For a second-hand strap, deal with any previous owner's data through the manufacturer's supported process before requesting history. A date filter cannot establish who wore the device.

Start in a private directory outside the checkout and cloud-synced folders. The following commands run from the checkout with [uv](https://docs.astral.sh/uv/) and write to that private directory. Replace the sample identifier with the confirmed first field from the scan. Use a new directory name for each session.

```sh
umask 077
work="$HOME/Private Sensor Lab"
mkdir -m 700 "$work"
uv run --no-project --with-requirements requirements.txt python3 -B lab.py scan
BAND="YOUR_STRAP_ID"
uv run --no-project --with-requirements requirements.txt python3 -B sensorlab.py probe --device "$BAND" --seconds 30 --out "$work/listen"
```

**Listen** is the default. It records standard heart rate and available battery notifications and can read the standard battery characteristic. It sends no vendor commands. Open `listen/channels.html` and check for recent pulse values. A successful connection or a battery reading alone cannot confirm pulse coverage. A new live session uses its local start time as the earliest accepted reading unless you provide an authorized start during your ownership with `--owned-since`.

### Optional vendor controls

**Stream** requests compact pulse. **Raw** also requests high-rate motion and optical output. Both modes send vendor commands, including a battery query. Raw capture can increase battery use and compete with on-device retention. A stop request can switch off an existing stream, and an interrupted connection may leave a mode active. Use short sessions, review stop warnings and stop testing if behavior changes unexpectedly. Each probe lasts up to 300 seconds.

```sh
uv run --no-project --with-requirements requirements.txt python3 -B sensorlab.py probe --device "$BAND" --mode stream --seconds 30 --out "$work/live"
uv run --no-project --with-requirements requirements.txt python3 -B sensorlab.py probe --device "$BAND" --mode raw --seconds 30 --out "$work/bursts"
```

The standalone Mac CLI also defaults to standard mode. Its `live --vendor` and bounded `live --raw --seconds N` modes opt into vendor controls. The latter requires a duration of at most 300 seconds. A new CLI archive fixes its start on first use. Choose a new `--db` path to start independently of an older archive. Existing readings are preserved.

### Optional history preview

Use `--owned-since` with the earliest **Unix timestamp in seconds** from which you know that the recordings are yours. Use a date during your own uninterrupted use. When uncertain, skip history. The start must be in 2020 or later and cannot be in the future. Enter it in the prompt below. Store it privately to reuse with the same archive.

```sh
printf '%s' 'Authorized start in Unix seconds > '
read -r START
uv run --no-project --with-requirements requirements.txt python3 -B sensorlab.py probe --device "$BAND" --mode history --owned-since "$START" --seconds 90 --out "$work/history"
```

**History** requests a stored batch for preview. Only known, checksum-valid, dated records within the ownership window are eligible for the local database. No stored history payload goes into a real diagnostic trace. The first batch may contain no eligible records. Standalone `lab.py sync` and `watch` also require both `--vendor` and `--owned-since`. These tools never send a history receipt. Repeating a preview may return the same batch. Only a separately enrolled continuous Mac recorder can send receipts that may release the strap's copy.

## 4. Replay and export privately

```sh
python3 -B sensorlab.py examine --input "$work/bursts/recording.sqlite" --out "$work/review"
python3 -B sensorlab.py waves --input "$work/bursts/recording.sqlite" --out "$work/waves"
```

Real replays always require `--owned-since`. Use the session start from the trace header (`owned_since`) or a later authorized start. An earlier date is rejected. For older files without a recorded start, supply a verified date yourself. Only use trusted personal files. To replay, enter the appropriate start when prompted.

```sh
printf '%s' 'Authorized replay start in Unix seconds > '
read -r REPLAY_START
python3 -B sensorlab.py replay --input "$work/bursts/capture.ndjson" --owned-since "$REPLAY_START" --out "$work/replay"
```

All these outputs may contain readable health information. Keep them private. Share only synthetic examples in public reports.

* **capture.ndjson** contains complete eligible live measurements, receipt times, service metadata and a checksum for accidental changes. Real traces exclude history payloads, logs, identity replies, unidentified frames and incomplete fragments. A checksum cannot prove origin. Synthetic traces preserve original simulated fragments. Replay checks these against the matching deterministic fixture. Regenerate legacy synthetic examples with the current simulator. Replay accepts inputs up to 64 MiB.
* **recording.sqlite** holds accepted measurements. Standard heart rate and battery use local receipt time. Vendor pulse, motion, optical and history also require an eligible device time. A replay writes its own `replay.sqlite`. A failed capture can leave partial results in a private probe folder.
* **channels.json and channels.html** summarize eligible measurements among the latest 12,000 stored packets. Only the last 12 bursts per waveform are embedded. `examine` and `waves` use the saved collection start. A supplied `--owned-since` can narrow the window. Without a saved start, the tools require an authorized date unless they can reproduce the entire simulator database offline. A demo label alone is insufficient. Regenerate older simulations with the current tools.
* **optical.csv and motion.csv** contain per-position counts and packet IDs. Columns A–D hold the four optical lanes on the observed R11 layout. Unavailable lanes stay blank. The ppg_signed and stride_byte fields describe legacy frames. Use measured timestamps before assuming a sample rate. The output files can be large.
* **Local API** adds authenticated GET /api/optical with optional start and end Unix timestamps. It returns the latest decoded burst or null. GET /api/motion also returns raw integer axes for new recordings. GET /api/packets with raw=1 provides retained sensor payloads and arrays. See README for the local bearer key.
* If only the standard service is usable, retain that channel and report the gap. If raw mode shows no optical burst, keep the service list, firmware label, frame lengths and counts. Do not equate a successful command write with access. If the device or OS denies access, normal pairing and supported firmware paths are the next checks.

## 5. Evidence and limits

* [WHOOP on the 4.0 optical system](https://www.whoop.com/us/en/thelocker/podcast-139-introducing-the-whoop-4-0/) describes the hardware and outputs.
* [NOOP sensor layouts](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_SENSORS.md) and [4.0 transport notes](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_WHOOP4.md) describe offsets, packet shapes and unresolved fields.
* [OpenStrap protocol notes](https://github.com/OpenStrap/research/blob/main/PROTOCOL.md) document alternative interpretations for the contact byte, trailing words and live streams. The 1,244-byte shape is not assigned a wavelength or a sensor here.
* [Independent collector notes](https://github.com/dbuffel/Whoop-Mac/blob/main/docs/BLE_REVERSE_ENGINEERING.md) discuss raw output, motion scaling, storage and battery costs.

These are community observations from particular devices and firmware versions. The program does not contain WHOOP firmware or a complete chip-level specification. No root access, protected-interface bypass, internal register control, universal channel access or medical accuracy is claimed.
