# Private Drive archive

The configured personal Drive holds **Strap Lab Encrypted Archive** with private **Mac** and **Pixel** subfolders. Keep these folders private and in place. The Mac folder also contains a separate encrypted recovery package. Follow [Recovery](RECOVERY.md) to verify it and rebuild a replacement Mac.

## Phone history

A strap receipt allows the strap to release a verified local copy. Phone and Mac cleanup still require independent Drive verification. New Mac segments include the enrolled phone history source and proofs for the batches they cover. A replacement Mac keeps historical control state quarantined. If a new phone history source has never reached a verified Mac backup, its history tail cannot be automatically authenticated during recovery. Keep the original phone intact.

## Upload and verification

The signed-in Mac runs `local.straplab.vault` on login and at 15-minute intervals. It uses the existing local rclone authorization and a private folder binding. The worker snapshots bounded packet and auxiliary ranges together with metadata and small journal tables. Changes to journal entries are included with the next measurement increment. Snapshots are compressed and sealed with AES-256-GCM. Names include the generation number and SHA-256 of the encrypted file. The previous name inside each sealed snapshot links the generations.

A successful upload alone does not permit cleanup. A separate download must match the ciphertext hash, authenticate, decompress, open as SQLite and pass integrity, ownership, collection boundary, sequence and local row comparisons. Only then does a transaction advance both the Mac packet and applicable phone sequence markers. A missing file, changed key, duplicate name, failed comparison or stale worker status blocks affected cleanup. The Mac checks an eligible segment again before reclaiming storage. It uses the file ID from a complete, duplicate-checked folder listing and rechecks ownership, sharing, the file name and the checksum on readback. An interrupted read can restart from byte zero. A failed check holds cleanup for a future pass.

On a Drive quota rejection the scheduled Mac worker waits at least a minute, adds a random delay and observes longer server holds. The entire pass shares six minutes of quota waits. If the budget runs out, the worker defers further requests and preserves longer server waits across launches. The private worker status records the number of waits and total seconds waited. A rejected resumable upload gets a fresh session only after a new check for an existing file with the same name. An ambiguous connection failure leaves the next inventory to determine whether the upload completed. Repeated throttling can extend local retention.

## Independent Pixel backup

The phone uploads to Drive by itself. No helper app, Google Cloud project or Google sign-in on the phone is needed. During authenticated local sync the paired Mac hands over single-use upload links and a source-specific encryption key. Each link accepts one opaque file in the private Pixel folder. The phone validates the host, encrypts, uploads and compares Drive's checksum. The Mac later downloads, authenticates and reconciles the original frames.

Since 1.42 the phone skips frames the Mac has already verified in Drive. Away from the Mac it sends a file once 8,192 frames are waiting, or after about an hour, checking every 15 minutes. A backlog of full files goes out one a minute. While the Mac is syncing, direct upload stays on standby. If the Mac syncs but its own backup makes no progress, the phone starts uploading after about three hours. Those frames are already on the Mac.

Before each upload an empty status query checks the link. Drive can end an unused session early. An ended link is discarded without sending a recording, up to 24 in one attempt. At the volume measured in December 2026, about 270,000 frames a day, continuous recording uses roughly 33 links a day. Google documents a one-week lifetime, but older links have been seen to end sooner, so the time covered without the Mac is not guaranteed. If they run out, recording continues locally until the Mac is reachable. **Drive backup → Back up now** in the time menu sends what is waiting, one file a minute. It does not override a Drive rate limit, daily limit or outage.

An upload never permits deletion on the phone. Raw frames older than 24 hours are removed only after the Mac has downloaded and checked the Drive copy.

## Workouts

Since 1.43 the Mac keeps a second copy of the phone's workout list: type, times, pauses, sets and the saved figures. The phone numbers every change and sends only those the Mac does not hold. The Mac stores them beside the recordings, and the Drive segment with the next recordings carries each change once, sealed and verified like the rest. The Mac needs the matching software. An older Mac or phone keeps syncing without this copy.

A newly installed phone asks its paired Mac once for the finished workouts of earlier phones. A workout already saved on the new phone wins over a restored one at the same time. A workout still open when the old phone was lost does not return, but its pulse does, so it can be suggested again. Direct phone uploads contain recordings only. A workout done away from the Mac reaches the backup with the next Mac sync. Until then it exists only on the phone. Software before 1.43 restores the recordings from newer segments but ignores the workouts in them. Going back to an older Mac version leaves out changes copied shortly before, so keep the phone until the current version runs again.

## One-use upload links

The Mac issues up to 12 single-use links per pass and offers up to 104 ready links. Each link ages out of the Mac pool after six hours. A refill stops requesting more links after 12 seconds, allowing an in-flight request to finish. When fewer than three usable links remain, the worker normally tries to restore that small reserve early.

Following a quota delay or throttled refill, the Mac limits the next pass to one new archive segment. A depleted reserve alone limits it to two. The normal limit is eight. Repeated failures alternate which device's inventory goes first. Under quota pressure, a phone-first pass can request one emergency link if the pool is empty. The remaining links wait until after the restore checks. A Mac-first pass defers all new links under pressure. Every receipt still requires a verified restore.

Open **Sensor → Sync & storage**. **Drive via Mac** reports how many phone frames the Mac independently restored and checked. **Pixel to Google Drive** shows the direct transfer state and the last checksum receipt. An older frame number can remain visible during a failure. The app also shows the number of raw frames left, those past 24 hours waiting for verification, and the number removed since the update.

In paired link mode the phone schedules a single retry on a failed transfer. For rate limits the delay starts at 60–90 seconds. The base delay doubles up to 15 minutes. A longer server retry interval takes precedence, up to 24 hours. App restarts preserve the rate-limit deadline. Fresh links cannot shorten it. An explicit permission, daily quota or storage denial slows retries to once an hour. An unclassified HTTP 403 stays labeled as a rejected upload. The app shares only numeric error categories, HTTP status and timing with a compatible paired Mac. Server error messages and upload links stay out of diagnostics.

## Local space

| Device | Policy |
| --- | --- |
| Pixel | Keep raw frames for at least 24 hours and compact five-minute summaries long term. One-second summaries stay at least 30 days and need Mac verification before trimming. High-rate capture can pause around 500 MiB active database use or below 2 GiB free disk space. Below 512 MiB free, recording pauses. |
| Mac | Keep raw frames at least 48 hours and detailed readings for 30 days. Retain five-minute summaries, critical markers and protected history. The dashboard can show the latest seven archived dates once older summaries exist. Pending history is held. SQLite reuses freed pages internally. |

The Mac reopens each due segment and checks original rows and verified cursors. It processes up to eight segments per pass, fewer under quota pressure. A failed, deferred or unavailable phone inventory suspends Mac-authorized cleanup. A local sync or an upload receipt alone never authorizes removal.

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
