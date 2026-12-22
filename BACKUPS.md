# Private Drive archive

The configured personal Drive holds **Strap Lab Encrypted Archive** with private **Mac** and **Pixel** subfolders. The independent Pixel client uses **My Drive / Strap Lab Pixel Backups** in the same account. Keep these folders private and in place. The Mac folder also contains a separate encrypted recovery package. Follow [Recovery](RECOVERY.md) to verify it and rebuild a replacement Mac.

## Phone history

A strap receipt allows the strap to release a verified local copy. Phone and Mac cleanup still require independent Drive verification. New Mac segments include the enrolled phone history source and proofs for the batches they cover. A replacement Mac keeps historical control state quarantined. If a new phone history source has never reached a verified Mac backup, its history tail cannot be automatically authenticated during recovery. Keep the original phone intact.

## Upload and verification

The signed-in Mac runs `local.straplab.vault` on login and at 15-minute intervals. It uses the existing local rclone authorization and a private folder binding. The worker snapshots bounded packet and auxiliary ranges together with metadata and small journal tables. Changes to journal entries are included with the next measurement increment. Snapshots are compressed and sealed with AES-256-GCM. Names include the generation number and SHA-256 of the encrypted file. The previous name inside each sealed snapshot links the generations.

A successful upload alone does not permit cleanup. A separate download must match the ciphertext hash, authenticate, decompress, open as SQLite and pass integrity, ownership, collection boundary, sequence and local row comparisons. Only then does a transaction advance both the Mac packet and applicable phone sequence markers. A missing file, changed key, duplicate name, failed comparison or stale worker status blocks affected cleanup. The Mac checks an eligible segment again before reclaiming storage. It uses the file ID from a complete, duplicate-checked folder listing and rechecks ownership, sharing, the file name and the checksum on readback. An interrupted read can restart from byte zero. A failed check holds cleanup for a future pass.

On a Drive quota rejection the scheduled Mac worker waits at least a minute, adds a random delay and observes longer server holds. The entire pass shares six minutes of quota waits. If the budget runs out, the worker defers further requests and preserves longer server waits across launches. The private worker status records the number of waits and total seconds waited. A rejected resumable upload gets a fresh session only after a new check for an existing file with the same name. An ambiguous connection failure leaves the next inventory to determine whether the upload completed. Repeated throttling can extend local retention.

## Independent Pixel backup

### Automate on Pixel 1.40

Follow the [Automate setup guide](AUTOMATE.md). A new installation needs one paired enrollment to obtain its per-source key. Generate a private flow with `python3 -B -m mobile.automate --out /path/to/private-directory` on the enrolled Mac. The generator verifies the existing Drive owner and the paired enrollment. Never publish the personalized file.

The existing 1.38 flow has 12 blocks including the failure path. For each job, Strap Lab grants Automate read access to exactly three URIs on a private provider and sends a package-targeted broadcast. The provider checks the calling app, enrolled fingerprint and single-use ticket. Strap Lab closes the job and revokes temporary access on success, failure and timeout. Only sealed bytes can be uploaded. The recheck branch can only request a download. A new job invalidates the previous return file with a one-byte marker. Both Google Drive blocks must use the enrolled account. The flow uses account names in its configuration. Strap Lab cannot independently inspect the helper's active Google account or the folder's sharing settings on Android.

The same scheduling, verification, retention and backoff rules below apply to Automate. This integration uses an unofficial binary flow writer. Before relying on it, confirm a successful import and a real independent restore on your device. Switching helpers resets the verification indicator. Older files may require their original helper for verification.

### Tasker for existing users

1. Let the Mac vault verify the selected personal Drive. Sync once with the paired Pixel to enroll its private archive key and Drive account fingerprint. The Mac can then stay offline. Keep the recovery shares safe.
2. Use the private `StrapLab136.prf.xml` that accompanies the signed update. To generate your own copy for a different installation, use `python3 -B -m mobile.tasker --out /path/to/private-directory` on your paired Mac. The profile includes the selected email address and account fingerprint. Keep it private. There are no passwords, archive keys or health records in it.
3. Install Strap Lab 1.38 over the current app. If you already set up the private profile in 1.36, keep it and its existing consent. For a first installation, in Tasker with [Java Code](https://tasker.joaoapps.com/userguide/en/help/ah_java_code.html) available, long press **Profiles → Import Profile** and select that file. Enable **Strap Lab Backup**, apply the changes and run **Tasks → Strap Lab Transfer** once using Play. Authorize the selected Drive with [GD Sign In](https://tasker.joaoapps.com/userguide/en/help/ah_google_drive_sign_in.html). Full Access, public links and overwriting files are disabled. Let Tasker create **My Drive / Strap Lab Pixel Backups**. Keep the folder private. Avoid duplicate folders.
4. Open Strap Lab’s time menu, choose **Drive backup → Tasker → Enable** and check **Sensor → Sync & storage → Pixel to Google Drive** for **download verified**. The first run can take several minutes while it catches up. Keep recording active and both apps available in the background. The transfer uses the phone's internet connection, including mobile data. Android can delay background work. There is no separate timed Tasker profile.
5. The phone schedules checks hourly. Each pass takes a snapshot of the last recorded sequence, sends up to eight files and rechecks up to eight older files. Large backlogs continue after two minutes. Each file holds at most 8,192 frames. Tasker handles encrypted bytes in its private cache and uses [GD Upload](https://tasker.joaoapps.com/userguide/en/help/ah_google_drive_upload_file.html) and [GD Download by file ID](https://tasker.joaoapps.com/userguide/en/help/ah_google_drive_download.html). Only the installed Tasker package can claim an active transfer. Strap Lab checks the file hash, authenticated decryption, sequence, channel, time and original bytes. A lost upload callback may leave an extra encrypted file. The Mac reconciles overlapping sequence ranges.
6. Once the newest frame in a file is **older than 24 hours**, the phone downloads the file again before removing matching raw rows. Offline time, throttling or a failed comparison extends local retention. Compact history stays. A first successful upload alone never triggers deletion. The paired Mac can still independently verify and clear eligible data. When it returns it imports both folders. A phone receipt never advances the Mac cursor by itself.

**Awaiting first restore** means the Pixel still needs to download and verify its first independent file. Mac sync and earlier upload receipts are separate. The Sensor card identifies the failed step and shows the next retry or scheduled check. If Tasker did not start, check the enabled profile. If Tasker reported an upload or download failure, inspect the Tasker run log. After correcting a local or Tasker error, choosing **Drive backup → Tasker → Enable** again requests an immediate check. The app preserves any Drive rate limit.

Tasker can report a limited error description. Recognized rate limits back off from five minutes to an hour, with jitter on short waits. Numeric Retry-After hints take precedence up to a day. Rate deadlines survive app restarts. An absent profile, incomplete response or failed comparison retains unverified originals. To revert to paired uploads, select **Drive backup → Use Mac links**. The Mac must be available to replenish those links.

## Compatibility with one-use upload links

Before independent enrollment, the phone gets single-use upload URLs and a source-specific encryption key via authenticated local sync. Each URL can upload one opaque file in Pixel. The Pixel validates the host and receipt checksum. The Mac downloads, authenticates and reconciles the original phone frames. The next Mac increment includes those imported frames. Raw records may be present in both encrypted archives, while sequence checking prevents duplicate local records.

While recording, the Pixel schedules direct uploads every 15 minutes. When a successful upload leaves a backlog, it waits a minute before sending the next part. Mobile data may be used. The Pixel tries the newest link first and can switch immediately to three other links when Drive reports an expired session. Away from the Mac, the phone keeps collecting locally if its links run out. Rejoining the same private Wi-Fi lets the Pixel replenish its links and send queued frames to the Mac.

The Mac issues up to 12 single-use links per pass and offers up to 104 ready links. Each link ages out of the Mac pool after six hours. A refill stops requesting more links after 12 seconds, allowing an in-flight request to finish. When fewer than three usable links remain, the worker normally tries to restore that small reserve early.

Following a quota delay or throttled refill, the Mac limits the next pass to one new archive segment. A depleted reserve alone limits it to two. The normal limit is eight. Repeated failures alternate which device's inventory goes first. Under quota pressure, a phone-first pass can request one emergency link if the pool is empty. The remaining links wait until after the restore checks. A Mac-first pass defers all new links under pressure. Every receipt still requires a verified restore.

Open **Sensor → Sync & storage**. **Drive via Mac** reports how many phone frames the Mac independently restored and checked. **Pixel to Google Drive** shows the direct transfer state and the last checksum receipt. An older frame number can remain visible during a failure. The app also shows the number of raw frames left, those past 24 hours waiting for verification, and the number removed since the update.

In paired link mode the phone schedules a single retry on a failed transfer. For rate limits the delay starts at 60–90 seconds. The base delay doubles up to 15 minutes. A longer server retry interval takes precedence, up to 24 hours. App restarts preserve the rate-limit deadline. Fresh links cannot shorten it. An explicit permission, daily quota or storage denial slows retries to once an hour. An unclassified HTTP 403 stays labeled as a rejected upload. The app shares only numeric error categories, HTTP status and timing with a compatible paired Mac. Server error messages and upload links stay out of diagnostics.

## Local space

| Device | Policy |
| --- | --- |
| Pixel | Keep raw frames for at least 24 hours and compact five-minute summaries long term. One-second summaries stay at least 30 days and need Mac verification before trimming. High-rate capture can pause around 500 MiB active database use or below 2 GiB free disk space. Below 512 MiB free, recording pauses. |
| Mac | Keep raw frames at least 48 hours and detailed readings for 30 days. Retain five-minute summaries, critical markers and protected history. The dashboard can show the latest seven archived dates once older summaries exist. Pending history is held. SQLite reuses freed pages internally. |

The Mac reopens each due segment and checks original rows and verified cursors. It processes up to eight segments per pass, fewer under quota pressure. A failed, deferred or unavailable phone inventory suspends Mac-authorized cleanup. The independent phone path requires its own second restore before cleanup. A local sync or an upload receipt alone never authorizes removal.

These thresholds are minimum ages and soft limits. They never force deletion of unverified recordings. Upload and verification can happen well before a reading reaches its minimum age. The background jobs handle cleanup automatically.

The enrolled Mac keeps a private, disposable `chart-cache.sqlite` beside its archive. It stores compressed chart readings and counts for completed five-minute intervals. Each write trims the cache to the latest seven days. The report checks for corrections and late arrivals before reuse and reads partial intervals directly from the archive. Rebuilding an empty cache requires a full read of the requested range. This file contains personal measurements. Keep it private. It has no role in Drive receipts, cleanup decisions or disaster recovery.

## Inspect a backup on a working Mac

For disaster recovery, preserve `github.share` in the separate private recovery repository and keep the matching `.slk` object on the original Drive. The default local share is `~/Library/Application Support/Strap Lab Recovery/github.share`. The software repository contains neither share. The sealed package includes the archive key, strap identity, collection start and phone files. Its contents do not refresh with measurement uploads. See [Recovery](RECOVERY.md) before changing any of those files.

The installed helper supports two read-only recovery operations, shown here for reference. It takes the job lock to avoid overlap with unattended sync. The first authenticates each Mac segment in bounded memory. The second reconstructs an independent SQLite file and merges available authenticated Pixel uploads, checking overlapping bytes and sequence continuity. It refuses to overwrite an existing destination. An incomplete file retains a private partial name. Large archives require adequate space for a full restore.

```sh
base="$HOME/Library/Application Support/Strap Lab"
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" verify
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" restore "$base/Vault/recovered.sqlite"
```

A reconstructed database contains plaintext health data. Use it for inspection only. Never substitute it for the running recorder or resume strap receipts from it. A replacement installation uses the separate [recovery procedure](RECOVERY.md), which rebuilds backup markers and quarantines pending operations.
