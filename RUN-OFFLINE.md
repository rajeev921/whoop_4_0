# Run Strap Lab on the Mac

## Open the dashboard

On a Mac with a running installation, open Terminal in the checkout and run `./start.sh`. Closing the browser tab leaves background recording and sync active. The script opens the existing private dashboard. It does not install software, restart jobs or change Bluetooth settings.

For a new Mac, follow [Recovery](RECOVERY.md). `./setup.sh` prepares software only and requires a **new destination**. It delegates to `python3 -B provision_mac.py prepare`, which uses uv and the pinned dependency files. Network access may be required to obtain Python and its dependencies. Restoration, offline checks and login registration are distinct steps. Never replace a live database with an inspection copy.

## What runs at login

| User LaunchAgent | Responsibility |
| --- | --- |
| `local.straplab.recorder` | Serves the local dashboard, runs analysis and takes over Bluetooth when the phone is unavailable. |
| `local.straplab.phone` | Connects out to the paired Pixel over trusted Wi-Fi for handoff, reconciliation and reports. |
| `local.straplab.vault` | Checks the private Drive archive on login and at 15-minute intervals. Verifies backup coverage and applies retention rules. |

The Mac can collect when signed in, awake and in Bluetooth range. Allow Bluetooth and background items for the expected local software when macOS prompts. The [Pixel recorder](ANDROID.md) can keep recording away from home. Start it with **Record** and restart recording after a phone reboot or force stop. When both devices return to the same trusted Wi-Fi, the Mac can contact the phone without changing the Mac firewall. A paired phone normally needs no new pairing code.

## Permission to control the strap

The [standalone Mac recorder](README.md#record-on-a-mac) defaults to standard Bluetooth heart rate and battery readings. On the Pixel, **Standard** makes the same choice for that recording session. **Allow controls** permits vendor queries and high-rate stream controls for the session, including reconnects. A request to stop a stream can affect another recorder.

On an enrolled Mac running this version, background controls require approval for the selected strap and collection start. [Replacement Mac registration](RECOVERY.md) requires `--allow-vendor-controls`. Missing or mismatched approval leaves the Mac in standard mode. In that mode the Mac can take over if the Pixel loses its connection, and it won't interrupt the Pixel for a history preview. Backup and phone sync have their own settings.

On an existing compatible installation, the station manager's `--standard` option revokes permission and `--full` grants it again. Both restart the recorder and can install software from the current checkout. Use them only during a planned update with a verified backup. Full mode allows stream controls and queries. Setting a vibration alarm requires a separate request. A previously authorized history plan can let the strap discard acknowledged readings. Restoring a Mac archive does not reactivate that plan.

## Startup and sync checks

- **Dashboard unavailable.** Wait for login startup to finish. Check that the recorder is loaded with `launchctl print "gui/$(id -u)/local.straplab.recorder"`. If it fails, inspect the local `errors.log` in the application support directory. Keep diagnostic output private.
- **No new pulse.** Check the most recent timestamp and which device owns the Bluetooth connection. Check range, charge, permissions, free storage and competing Bluetooth clients. A battery reading alone does not establish pulse coverage.
- **Phone offline.** Check that the Pixel recorder is running and both devices can communicate on the same private Wi-Fi. See [handoff and discovery](ANDROID.md) before considering a new enrollment.
- **Drive unverified.** Check archive status in **Device & streams**. Uploads can wait for network access, authorization or new phone upload grants. Keep the originals while verification is pending. Local cleanup is automatic after the age and verification checks in [Drive archive](BACKUPS.md) pass.

## Reading the monitor

The top strip follows incoming measurements. The pulse preview expires after six seconds. Last RR and burst timestamps identify older data. The preview has a 128-packet buffer and can appear before SQLite commits. The lower plots use committed data. Multiple packets can contain the same pulse. The main HR plot selects one nonzero value per second. Counts of HR seconds and packet counts can differ.

Select AX through WZ for the six motion axes. On the R11 layout, A through D cycle four candidate optical arrays. **Waveforms CSV** exports up to the final hour of recognized packets in the selected window, one row per channel and packet with samples in acquisition order. The overlap chart counts observations in two-minute windows by Mac arrival time. Select a column to compare channels.

The [daily dashboard](COACH.md) covers Vitals, Sleep, Training, Stress and Weekly trends. Missing inputs or poor coverage can leave results blank. The overnight SleepECG view separately estimates wake, REM and non-REM from a continuous sequence of beat intervals lasting at least 30 minutes between 20:00 and noon in Berlin. Its ECG-trained model has unverified accuracy on wrist intervals. The four-stage pulse model and SleepECG can disagree.

**Phone snapshot** saves a standalone, unencrypted HTML report for the selected window. It contains sensitive readings and shows the export time. Open the file in a JavaScript-capable browser. The installed Pixel app can also record live while displaying a previously synced report. The Mac handles manual entries and explicit strap alarm requests. Saving a sleep plan leaves the alarm unchanged.

## Stream and storage limits

- **Free storage** in the Mac monitor is space on the Mac volume containing the database. It gives no measurement of the strap's flash capacity. The Mac requires 2 GiB free and a recent charge level above 25% to request high-rate data. Active streams pause at 20% or less, on stale battery data or low disk space. Basic recording suspends below 512 MiB free.
- The recorder can request pulse and intervals with command 3 and high-rate records with command 63. Firmware, available channels and the active profile determine what arrives. A lost high-rate link can defer retries by 15, 30 or 60 minutes to protect pulse acquisition. Missing live bursts cannot be reconstructed from history.
- The monitor prefers WHOOP event 3 or a matching command 26 charge reply when available. Rate estimates use one source and require at least an hour of data, six readings and two percentage points of change. Drain depends on workload. Cell capacity, cycle count and state of health remain unknown.
- The enrolled Mac or a [separately authorized Pixel](ANDROID.md#recover-a-bluetooth-gap) can acknowledge strap history. The recorder checks the clock, firmware and cursor, excludes earlier samples and verifies committed packets through a separate SQLite connection before sending a receipt. A receipt can let the strap reclaim its copy. A replacement installation holds previous history state for separate review.
- Both devices retain local data when uploads fail. The Pixel keeps original frames at least six hours. The Mac keeps raw frames at least 48 hours and detailed readings for 30 days. Both retain compact longer-term summaries. SQLite can reuse freed pages internally, so file size may stay constant after cleanup.

## Private files and local API

The installed directory is `~/Library/Application Support/Strap Lab/`. The `app-0.7` directory name is retained for compatibility. `runtime` and `sleep-runtime` hold separate Python environments. Keep their underlying interpreters available. The local `strap.sqlite` file contains health data in plaintext. Keep the entire private directory, including `Phone` and `Vault`, outside source control.

The server listens on loopback only. The private `running.json` contains its current port and session token. Each API request requires an `Authorization: Bearer <token>` header. Keep the token and dashboard URL private. Do not bind the server to the LAN.

| GET path | Result |
| --- | --- |
| `/api/coach` | Current rolling vitals, recovery, sleep, training, stress and weekly comparisons. |
| `/api/alarm` | State of the local alarm request. Reading this path cannot schedule an alarm. |
| `/api/waves?start=…&end=…` | CSV of recognized R10 and R11 raw samples over at most 3600 seconds. Each row retains the device clock, record index and position count. |
| `/api/live?after=-1` | Read the preview backlog, then use the returned seq as after. The next authenticated request waits up to eight seconds for a change. Missed counts refer to preview buffer expiry. |
| `/api/portable?span=3600` | Standalone offline monitor HTML with the selected window and current power summary. |
| `/api/monitor?span=3600` | Readings, gaps, battery trend and connection status. Supported spans in seconds are 300, 3600, 21600, 86400 and 604800. |
| `/api/status` | Latest state, counters, time range |
| `/api/packets?after=0&limit=100&raw=1` | Raw packets and decoded waveforms, maximum 500 per call |
| `/api/series?start=…&end=…` | Time-bucketed metrics from Unix seconds |
| `/api/motion` and `/api/optical` | Latest bursts in the selected window |
| `/api/export?start=…&end=…` | Scalar CSV for up to seven days |

## Verification without the strap

Run the regression tests from the checkout. The optional JavaScript checks require Node.js. The browser checks use installed Chrome and may download Playwright through uv on first use.

```sh
python3 -B -m unittest discover -s tests
node tests/monitor.js
uv run --no-project --with playwright python3 -B tests/browser_live.py
uv run --no-project --with playwright python3 -B tests/browser_coach.py
uv run --no-project --with playwright python3 -B tests/bench_live.py
```

These checks use synthetic data. They cannot establish radio reliability, pairing or current Drive coverage.
