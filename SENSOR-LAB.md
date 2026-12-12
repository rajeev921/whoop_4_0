# WHOOP 4.0 • Direct access and the simulator

Strap Lab 0.5 · Personal offline project · 12 December 2026

**What you can verify now.** The offline peripheral generates Bluetooth-style notifications, splits vendor packets into chunks, handles a small set of digital commands and drives the same collector, CRC checks, stream reassembly, decoder, SQLite and report logic used on the PC. You can compare the stored samples against the generated values, replay a session and check the response to missing or damaged messages.

**What needs the device.** Real pairing, signal quality, optical channel selection, precise sampling frequencies, flash retention, simultaneous streaming and firmware behavior require a physical test. The hosted development environment has no strap or Bluetooth controller. This is a protocol simulator. It cannot grant firmware privileges or verify a circuit model, and it does not simulate tissue optics, the optical front end, sensor registers, clock drift or a radio link.

## 1. Which signals could be accessible?

WHOOP describes three green emitters, a red emitter, an infrared emitter and four photodiodes on the 4.0. That hardware inventory does not imply twenty separate optical streams. The processor can select, combine, filter and decimate optical readings before the Bluetooth interface sees them. Elevated permissions on a computer affect its own OS. They do not create access to internal strap registers. This program requires no root shell, cloud token, firmware update or WHOOP login. A paired device and firmware that permits the relevant outputs are still necessary.

| Path | What 0.5 can extract | Boundary |
| --- | --- | --- |
| Standard Heart Rate 0x2A37 | HR, optional beat intervals in 1/1024 s ticks, optional contact and energy fields | Depends on broadcast support and mode. The energy field is optional. |
| Standard Battery 0x2A19 | Reported percentage | May be missing or constant. Keep separate from vendor estimates. |
| WHOOP response type 36, operation 26 | Candidate battery percentage from a little-endian word divided by ten | Tentative reading only. Battery replies can be absent or inconsistent. |
| Type 40 compact | HR, RR in ms, device seconds and subsecond word | Supports 20- and 24-byte inner packets. Sequence changes, including wrap, are allowed. Live trend time stays on PC receipt time. |
| Type 43, 1,917-byte payload | 100 signed samples on each accelerometer and gyroscope axis, plus pulse and RR if header is plausible | 1,928 bytes on the wire. Exact counts remain available. Scaling assumes 4,096 counts/g and 2,000/32,768 °/s per count. No fixed timing guarantee. |
| Type 43, 1,921-byte payload | The v0.9 decoder recognizes four 50-position arrays on the selected R11 layout. The legacy simulator uses 419 candidate values and their fourth bytes. | 1,932 bytes on the wire. One block can be inactive while the other carries valid samples. No wavelength assignment or independent photodiode mapping. |
| Type 47, v24 and provisional v12 | HR, intervals, two vector triples, raw optical fields, contact word, thermal counts, ambient, LED drive and two unresolved words | This build accepts the 104-byte frame for this map. Other sizes remain raw. Matching vector triples are counted, since these can be copies. |
| Type 47, v25 | Timestamp and three signed movement values | Accepts 84-byte frames. No invented pulse, optical or thermal data. Older v5, v7 and v9 maps retain provisional HR/RR only. |
| Type 48 and 49 | Events and history boundaries | Event labels are tentative. Unknown numbers remain numeric. |
| Other packet layouts | Preserve supported-channel payloads and list unrecognized types | No guessing new measurements from unknown tail bytes. Unrelated debugging services are not subscribed. |

Each count in the workbench represents a **field**, which can include a timestamp-related value, raw word, event, copied vector or multiple streams of the same pulse. The 31-item inventory is a selection of measured and auxiliary fields. It is not a sensor count. Temperature, oxygen and respiration are separate calibration or algorithm problems. In particular, previous names for bytes 80 and 82 have been retired because independent captures found constant words. Byte 55 is kept verbatim. The analysis conservatively excludes zero as possible loss of contact. That heuristic may exclude good data and does not establish a validated wear detector.

## 2. Run without hardware

Use Python 3.10+ from the Current directory, following Setup-Guide.html. The simulator needs no Bluetooth package. The commands below use the activated Python environment. Each output directory must be new.

```bash
python sensorlab.py simulate --profile full --seconds 24 --chunk 41 --out sim-01
python sensorlab.py replay --input sim-01/capture.ndjson --out repeat-01
python sensorlab.py waves --input sim-01/recording.sqlite --out samples-01
python lab.py serve --db sim-01/recording.sqlite
```

Open sim-01/channels.html, or the pre-generated example at the top level. Select the optical trace, its fourth byte or any motion axis. Choose a frame, move across the plot and export a burst. The whole-session CSV files preserve exact signed counts. The separate raw dashboard served by lab.py has the most recent burst in a selected time range. Patterns normally needs several minutes to days. A 24-second simulation is intentionally too short for daily analytics.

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

Use `--chunk 2` to stress reassembly, or `--chunk 244` for larger synthetic chunks. This parameter is not a negotiated hardware MTU. To repeat the tests run `python -m unittest discover -s tests` and optionally `node tests/channels.js sim-01/channels.html`. The JavaScript checks use a simulated document.

## 3. When your own strap arrives

Charge the device, wear it, enable Bluetooth on the PC and stop competing app connections. Use only your own strap. Use your normal operating system pairing dialog if requested. Run the following in the installed environment on Ubuntu. On Windows replace the shell variable with the quoted device identifier and use the Python executable from Setup-Guide.html.

```bash
python lab.py scan --all
read -r -p "Identifier of your strap: " BAND
python lab.py inspect --device "$BAND"
python sensorlab.py probe --device "$BAND" --mode listen --seconds 30 --out first-listen
```

**Listen** lists characteristics and subscribes to the supported notifications. It can read the standard battery characteristic. It sends no vendor commands. Open first-listen/channels.html. Check for actual pulse values and whether they vary. A successful connection or a battery reading alone is insufficient.

```bash
python sensorlab.py probe --device "$BAND" --mode stream --seconds 30 --out first-live
python sensorlab.py probe --device "$BAND" --mode raw --seconds 30 --out first-bursts
```

**Stream** requests vendor battery and compact pulse. **Raw** additionally requests the R10/R11 output switch. The tool attempts to turn off requested streams on exit. This can change a previously enabled stream. Firmware may ignore a request, or a disconnect may leave a mode active. Use short sessions. Raw output may increase battery use and compete with on-device retention. Check the report for stop warnings, watch the hardware after disconnect and stop testing if its behavior is abnormal. The limit is 300 seconds per probe. It does not issue undocumented configuration, persistent optical, reset or firmware commands.

Try a still period followed by ordinary wrist rotation. Look for corresponding changes in motion counts, plausible gravity magnitude while still and reproducible optical traces. Repeat a session with the strap off your wrist if desired. Contact state, flat output and missing data can differ. The report checks whether pulse broadly agrees with 60,000 divided by mean interval in milliseconds, whether gravity magnitude is plausible and whether both vectors are duplicates. These checks are internal consistency tests, not medical validation.

After you have worn the strap and dealt with any previous owner's data using the manufacturer's supported process, optionally preview the first stored batch.

```bash
python sensorlab.py probe --device "$BAND" --mode history --seconds 90 --out first-history
```

**History** requests a preview and never acknowledges a stored batch. A timeout is possible if no records arrive. The separate lab.py sync command has an optional advancing mode. Leave that off during validation because a receipt can release data on the strap. Sensor Lab never sends a history receipt. Each probe is isolated from your daily archive. For ongoing collection use the commands in README. Existing records can be re-examined without changing the original database.

```bash
python sensorlab.py examine --input first-bursts/recording.sqlite --out review-01
python sensorlab.py waves --input first-bursts/recording.sqlite --out waves-01
python sensorlab.py replay --input first-bursts/capture.ndjson --out replay-01
```

## 4. Keep the evidence

* **capture.ndjson** contains the selected inbound chunks that reached the collector, receive times, an order index and a checksum for accidental changes. Vendor responses are filtered to short battery replies and reassembled before tracing. Device identity responses are omitted. The checksum is not a signature. This is an application trace, not an over-the-air capture. Lost Bluetooth radio traffic is unrecoverable here.
* **recording.sqlite** contains accepted measurements and original validated frames. New captures omit vendor identity responses. Older databases may still contain identifiers or sensitive device material. Keep archives and traces private. A replay writes its own replay.sqlite. A failed transfer can leave partial results in a probe folder.
* **channels.json and channels.html** summarize the most recent 12,000 stored packets. Only the last 12 bursts per waveform are embedded in these reports. Full-session samples are available via waves. Examine can decode previously stored optical frames from v0.4 without overwriting them.
* **optical.csv and motion.csv** contain per-position counts and packet IDs. Columns A–D hold the four optical lanes on the observed R11 layout. Unavailable lanes stay blank. The ppg_signed and stride_byte fields describe legacy frames. Use measured timestamps before assuming a sample rate. The output files can be large.
* **Local API** adds authenticated GET /api/optical with optional start and end Unix timestamps. It returns the latest decoded burst or null. GET /api/motion also returns raw integer axes for new recordings. GET /api/packets with raw=1 provides retained sensor payloads and arrays. See README for the local bearer key.
* If only the standard service is usable, retain that channel and report the gap. If raw mode shows no optical burst, keep the service list, firmware label, frame lengths and counts. Do not equate a successful command write with access. If the device or OS denies access, normal pairing and supported firmware paths are the next checks.

## 5. Evidence and limits

* [WHOOP on the 4.0 optical system](https://www.whoop.com/us/en/thelocker/podcast-139-introducing-the-whoop-4-0/) describes the hardware and outputs.
* [NOOP sensor layouts](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_SENSORS.md) and [4.0 transport notes](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_WHOOP4.md) describe offsets, packet shapes and unresolved fields.
* [OpenStrap protocol notes](https://github.com/OpenStrap/research/blob/main/PROTOCOL.md) document alternative interpretations for the contact byte, trailing words and live streams. The 1,244-byte shape is not assigned a wavelength or a sensor here.
* [Independent collector notes](https://github.com/dbuffel/Whoop-Mac/blob/main/docs/BLE_REVERSE_ENGINEERING.md) discuss raw output, motion scaling, storage and battery costs.

These are community observations from particular devices and firmware versions. The program does not contain WHOOP firmware or a complete chip-level specification. No root access, protected-interface bypass, internal register control, universal channel access or medical accuracy is claimed.
