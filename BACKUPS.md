# Private Drive archive

The configured personal Drive holds **Strap Lab Encrypted Archive** with private **Mac** and **Pixel** subfolders. Keep these folders private and in place. The Mac folder also contains a separate encrypted recovery package. Follow [Recovery](RECOVERY.md) to verify it and rebuild a replacement Mac.

## Phone history

A strap receipt allows the strap to release a verified local copy. Phone and Mac cleanup still require independent Drive verification. New Mac segments include the enrolled phone history source and proofs for the batches they cover. A replacement Mac keeps historical control state quarantined. If a new phone history source has never reached a verified Mac backup, its history tail cannot be automatically authenticated during recovery. Keep the original phone intact.

## Upload and verification

The signed-in Mac runs `local.straplab.vault` on login and at 15-minute intervals. It uses the existing local rclone authorization and a private folder binding. The worker snapshots bounded packet and auxiliary ranges together with metadata and small journal tables. Changes to journal entries are included with the next measurement increment. Snapshots are compressed and sealed with AES-256-GCM. Names include the generation number and SHA-256 of the encrypted file. The previous name inside each sealed snapshot links the generations.

A successful upload alone does not permit cleanup. A separate download must match the ciphertext hash, authenticate, decompress, open as SQLite and pass integrity, ownership, collection boundary, sequence and local row comparisons. Only then does a transaction advance both the Mac packet and applicable phone sequence markers. A missing file, changed key, duplicate name, failed comparison or stale worker status blocks affected cleanup. The Mac checks an eligible segment again before reclaiming storage. It uses the file ID from a complete, duplicate-checked folder listing and rechecks ownership, sharing, the file name and the checksum on readback. An interrupted read can restart from byte zero. A failed check holds cleanup for a future pass.

On a Drive quota rejection the scheduled Mac worker waits 5 seconds, then 10, then 20 at a time, adds a random delay and observes longer server holds. The entire pass shares six minutes of quota waits. If the budget runs out, the worker defers further requests and preserves longer server waits across launches. The private worker status records the number of waits and total seconds waited. A rejected resumable upload gets a fresh session only after a new check for an existing file with the same name. An ambiguous connection failure leaves the next inventory to determine whether the upload completed. Repeated throttling can extend local retention.

## Independent Pixel backup

The phone uploads to Drive by itself. No helper app or Google sign-in on the phone is needed. During authenticated local sync the paired Mac hands over a source-specific encryption key. Single-use upload links come from a script in your own Google account, described below, or from the Mac. Each link accepts one opaque file in a private folder. The phone validates the host, encrypts, uploads and compares Drive's checksum. The Mac later downloads, authenticates and reconciles the original frames.

Since 1.42 the phone skips frames the Mac has already verified in Drive. It sends a file once 8,192 frames are waiting, or after about an hour, checking every 15 minutes. A backlog of full files goes out one a minute. Since 1.47 this no longer depends on whether the Mac is syncing.

Before each upload an empty status query checks a link received from the Mac. Drive can end an unused session early. An ended link is discarded without sending a recording, up to 24 in one attempt. At the volume measured in December 2026, about 270,000 frames a day, continuous recording uses roughly 33 links a day. Google documents a one-week lifetime, but older links have been seen to end sooner, so the time covered without the Mac is not guaranteed. If they run out and no script is set up, recording continues locally until the Mac is reachable. **Drive backup → Back up now** in the time menu sends what is waiting, one file a minute. It does not override a Drive rate limit, daily limit or outage.

An upload alone never permits deletion on the phone. Raw frames go after six hours, and only once their Drive copy was read back and matches. The Mac does this when it is around. Since 1.48 the phone does not need it: shortly before the six hours end it asks the script to download the stored file and to answer with its signed SHA-256. The phone has already opened its own sealed file again before the upload, so a matching copy holds the same readings. If a copy is missing or differs, nothing is removed and everything from that file on is uploaded again. No step needs you.

This covers uploads through the script's links. A file sent through one of the Mac's links waits for the Mac, and so does everything after it. The phone therefore uses such a link only after three failed requests to the script in a row. If the Mac has not checked that file within six hours, the phone sends the readings again through the script. The Mac recognizes readings it already has.

## Workouts

Since 1.43 the Mac keeps a second copy of the phone's workout list: type, times, pauses, sets and the saved figures. The phone numbers every change and sends only those the Mac does not hold. The Mac stores them beside the recordings, and the Drive segment with the next recordings carries each change once, sealed and verified like the rest. The Mac needs the matching software. An older Mac or phone keeps syncing without this copy.

A newly installed phone asks its paired Mac once for the finished workouts of earlier phones. A workout already saved on the new phone wins over a restored one at the same time. A workout still open when the old phone was lost does not return, but its pulse does, so it can be suggested again. Direct phone uploads contain recordings only. A workout done away from the Mac reaches the backup with the next Mac sync. Until then it exists only on the phone. Software before 1.43 restores the recordings from newer segments but ignores the workouts in them. Going back to an older Mac version leaves out changes copied shortly before, so keep the phone until the current version runs again.

## Upload links without the Mac

Since 1.47 the phone can ask a small script in your own Google account for each link, so uploads continue with the Mac off. It needs no Google Cloud console. On a new installation use `./setup.sh drive`, which prints these steps and also gives the Mac [its own access](INSTALL.md#7-backups-to-your-google-drive). The steps below add a script to an installation that already has backups.

1. Sign in at script.google.com with the same Google account as the Mac's Drive. Create a project, show the manifest under **Project Settings**, and paste `Code.gs` and `appsscript.json` from `mobile/drive`. They hold no secret.
2. Choose **Deploy → New deployment → Web app**, run as yourself, access **Anyone**, and allow it.
3. Right away, run `"$HOME/Library/Application Support/Strap Lab/runtime/bin/python" -B phone_drive.py connect ADDRESS` in this source folder on the Mac, with the web app address. The script makes a signing key and hands it to its first caller only. The Mac then sends one signed test request, uploads nothing, and checks that the script works in the same Google account. The phone receives the address and key at its next sync and uploads everything waiting, one file a minute.

A new address of the same script keeps its key, and a failed change leaves the working access alone. If `connect` reports `claimed`, someone else called first or an answer got lost. Delete the property `key` under **Project Settings → Script properties** and connect again.

The script accepts only signed requests, at most ten minutes old and each one once, and opens at most 400 links a day. Its Drive permission covers only files it created. Since 1.48 it also reads an uploaded file back when the phone asks and answers with its checksum, at most four files a request. It cannot open the encrypted files and offers no way to download, list or delete them. A script from before 1.48 keeps giving links, but the phone then frees space only when the Mac is around. To update it, paste the new `Code.gs`, keep your own `const MAC` line, and publish a new version of the same deployment under **Manage deployments**. Someone with both the address and the key could add junk files. They could not reach your recordings, but the Mac pauses cleanup on both devices until such files are removed. To revoke access, archive the deployment in Google and run the same command with `disconnect`. If the key may have leaked, also delete the property `key`. Another deployment of the project would still accept it.

The script can also lend this Mac a short-lived pass to the files it made. `drive_grant.py fingerprint` makes a key that stays on the Mac and prints its fingerprint, which goes into the line `const MAC` before you publish a new version under **Manage deployments**. With the line empty, nothing is lent. The phone's key cannot get a pass. The regular Mac backup uses it only after the [move](#move-the-archive-to-the-scripts-access).

Files arrive in **Strap Lab Phone Uploads** in My Drive. The Mac finds the folder by that name, then downloads and checks each file as before. Do not rename or share it, or move it into a shared folder. The Mac would stop checking phone files. A script set up again starts a second folder of that name, and the Mac reads both. If the script fails, the phone uses links it still holds from the Mac. The Mac stocks them up again after three failures in a row or a day without a successful request.

## One-use upload links

The Mac issues up to 12 single-use links per pass and offers up to 104 ready links. Each link ages out of the Mac pool after six hours. A refill stops requesting more links after 12 seconds, not counting up to a minute of quota waits. When fewer than three usable links remain, the worker normally tries to restore that small reserve early.

After more than three minutes of quota waits, an exhausted budget or a throttled refill, the Mac limits the next pass to one new archive segment. A depleted reserve alone limits it to two. The normal limit is eight. Repeated failures alternate which device's inventory goes first. Under quota pressure, a phone-first pass can request one emergency link if the pool is empty. The remaining links wait until after the restore checks. A Mac-first pass defers all new links under pressure. Every receipt still requires a verified restore.

Open **Sensor → Sync & storage**. **Drive via Mac** reports how many phone frames the Mac independently restored and checked. **Pixel to Google Drive** shows the direct transfer state and the last checksum receipt. An older frame number can remain visible during a failure. The app also shows the number of raw frames left, those past six hours that are not yet checked in Drive, and the number removed since the update.

In paired link mode the phone schedules a single retry on a failed transfer. For rate limits the delay starts at 60–90 seconds. The base delay doubles up to 15 minutes. A longer server retry interval takes precedence, up to 24 hours. App restarts preserve the rate-limit deadline. Fresh links cannot shorten it. An explicit permission, daily quota or storage denial slows retries to once an hour. An unclassified HTTP 403 stays labeled as a rejected upload. The app shares only numeric error categories, HTTP status and timing with a compatible paired Mac. Server error messages and upload links stay out of diagnostics.

## Local space

| Device | Policy |
| --- | --- |
| Pixel | Keep raw frames for six hours and compact five-minute summaries long term. One-second summaries stay at least 30 days. Both need a Drive copy that was read back before trimming, and one-second readings received from the Mac also need its next sync. High-rate capture can pause around 500 MiB active database use or below 2 GiB free disk space. Below 512 MiB free, recording pauses. |
| Mac | Keep raw frames at least 48 hours and detailed readings for 30 days. Retain five-minute summaries, critical markers and protected history. The dashboard can show the latest seven archived dates once older summaries exist. Pending history is held. SQLite reuses freed pages internally. |

The Mac reopens each due segment and checks original rows and verified cursors. It processes up to eight segments per pass, fewer under quota pressure. A failed, deferred or unavailable phone inventory suspends Mac-authorized cleanup. A local sync or an upload receipt alone never authorizes removal.

The phone checks every 15 minutes and removes at most 32,768 frames each time, in small steps, so recording goes on meanwhile.

These thresholds are minimum ages and soft limits. They never force deletion of unverified recordings. Upload and verification can happen well before a reading reaches its minimum age. The background jobs handle cleanup automatically.

The enrolled Mac keeps a private, disposable `chart-cache.sqlite` beside its archive. It stores compressed chart readings and counts for completed five-minute intervals. Each write trims the cache to the latest seven days. The report checks for corrections and late arrivals before reuse and reads partial intervals directly from the archive. Rebuilding an empty cache requires a full read of the requested range. This file contains personal measurements. Keep it private. It has no role in Drive receipts, cleanup decisions or disaster recovery.

## A second copy on this Mac

`drive_copy.py` keeps a private copy of the encrypted Drive archive in `~/Library/Application Support/Strap Lab Drive Copy`, outside the installation and its restore points. It does not run by itself.

```bash
python drive_copy.py sync
```

This reads Drive only. It downloads files the copy lacks and compares every other file with Drive's checksum. It never replaces or removes a file in the copy, and stops if one differs. An interrupted run continues with the missing files.

```bash
python drive_copy.py check
```

This needs no Google sign-in. It rebuilds the whole archive from the copy into a temporary private database, compares it with the readings the Mac still holds in full, and deletes the rebuild. It stops if a file is missing, and says so if newer backups are not in the copy yet. While it runs, a readable database of several gigabytes exists in the copy folder. If the check is killed, the next `sync` or `check` removes it.

The copy is encrypted with the same recovery key as Drive. It protects against losing access to Drive, not against losing this Mac.

## Move the archive to the script's access

The original archive, **Strap Lab Encrypted Archive**, needs rclone. rclone's shared Google client is announced to stop working during 2026. `drive_move.py` moves the backup to a second folder, **Strap Lab Archive**, that is reached with passes from your script. Those passes see only files made with them. Google Drive must have room for a second copy. Nothing is deleted, replaced or renamed in Drive.

1. `drive_copy.py sync` brings the local copy up to date.
2. `drive_move.py copy` uploads it to the new folder and reads every upload back. Repeat it after an interruption. The backup continues in the old folder.
3. `drive_move.py package` adds a recovery package for the new folder. It uses the share you already have.
4. Rehearse a [recovery](RECOVERY.md) into a separate folder, with `--rehearsal`.
5. `drive_move.py switch` pauses the backup job, copies what arrived since, compares the new folder with every receipt and only then lets the backup use it. If the old access has already ended, a current local copy is enough with `switch --old-access-ended`.
6. The backup job collects phone files that still reached the old folder through older links, every six hours until about six days after the switch. `drive_move.py late` does the same at once. Until then such a file can hold up the import of later phone recordings, but nothing is lost.

`drive_move.py back` returns to the old folder with the same checks, as long as rclone still works. Both directions add a small mark (`.slm`) to the folders, so that a recovery never takes the one that was left. If a switch stops halfway, run the same command again. The saved folders in `Vault/drive-folders.json` alone decide which archive the backup uses.

## Inspect a backup on a working Mac

For disaster recovery, preserve `github.share` in the separate private recovery repository and keep the matching `.slk` object on the original Drive. The default local share is `~/Library/Application Support/Strap Lab Recovery/github.share`. The software repository contains neither share. The sealed package includes the archive key, strap identity, collection start and phone files. Its contents do not refresh with measurement uploads. See [Recovery](RECOVERY.md) before changing any of those files.

The installed helper supports two read-only recovery operations, shown here for reference. It takes the job lock to avoid overlap with unattended sync. The first authenticates each Mac segment in bounded memory. The second reconstructs an independent SQLite file and merges available authenticated Pixel uploads, checking overlapping bytes and sequence continuity. It refuses to overwrite an existing destination. An incomplete file retains a private partial name. Large archives require adequate space for a full restore.

```sh
base="$HOME/Library/Application Support/Strap Lab"
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" verify
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" restore "$base/Vault/recovered.sqlite"
```

A reconstructed database contains plaintext health data. Use it for inspection only. Never substitute it for the running recorder or resume strap receipts from it. A replacement installation uses the separate [recovery procedure](RECOVERY.md), which rebuilds backup markers and quarantines pending operations.
