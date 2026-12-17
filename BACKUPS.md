# Private Drive archive

The configured personal Google Drive holds **Strap Lab Encrypted Archive** with private **Mac** and **Pixel** subfolders. Keep the configured names, locations and permissions unchanged. The Mac checks ownership, sharing and folder IDs before work. The Mac folder also contains a separate encrypted recovery package. Follow [Recovery](RECOVERY.md) to verify it and rebuild a replacement Mac.

## Phone history

A strap receipt allows the strap to release a verified local copy. Phone and Mac cleanup still require independent Drive verification. New Mac segments include the enrolled phone history source and proofs for the batches they cover. A replacement Mac keeps historical control state quarantined. If a new phone history source has never reached a verified Mac backup, its history tail cannot be automatically authenticated during recovery. Keep the original phone intact.

## Upload and verification

The signed-in Mac runs `local.straplab.vault` on login and at 15-minute intervals. It uses the existing local rclone authorization and a private folder binding. The worker snapshots bounded packet and auxiliary ranges together with metadata and small journal tables. Changes to journal entries are included with the next measurement increment. Snapshots are compressed and sealed with AES-256-GCM. Names include the generation number and SHA-256 of the encrypted file. The previous name inside each sealed snapshot links the generations.

A successful upload alone does not permit cleanup. A separate download must match the ciphertext hash, authenticate, decompress, open as SQLite and pass integrity, ownership, collection boundary, sequence and local row comparisons. Only then does a transaction advance both the Mac packet and applicable phone sequence markers. A missing file, changed key, duplicate name, failed comparison or stale worker status blocks affected cleanup. The Mac checks an eligible segment again before reclaiming storage. It uses the file ID from a complete, duplicate-checked folder listing and rechecks ownership, sharing, the file name and the checksum on readback. An interrupted read can restart from byte zero. A failed check holds cleanup for a future pass.

The phone gets single-use upload URLs and a source-specific encryption key via authenticated local sync. Each URL can upload one opaque file in Pixel. The Pixel validates the host and receipt checksum. It cannot list Drive, read Mac objects or delete cloud data with a grant. The Mac downloads, authenticates and reconciles the original phone frames. It can ingest a contiguous new sequence from Drive even before the two devices meet again. The next Mac increment includes those imported frames. Raw records may be present in both encrypted archives, while sequence checking prevents duplicate local records.

While recording, the Pixel schedules direct uploads every 15 minutes. Mobile data may be used. The Mac issues up to 12 single-use links per pass and offers up to 104 ready links. It rotates its pool every six hours and stops requesting more links on a slow pass once the refill has taken 12 seconds. An in-flight request can finish after this budget. The Pixel tries the newest link first and can switch immediately to three other links when Drive reports an expired session. Links can expire early. Away from the Mac, the phone keeps collecting locally if its links run out. Rejoining the same private Wi-Fi lets the Pixel replenish its links and send queued frames to the Mac.

Open **Sensor → Sync & storage**. **Drive via Mac** reports how many phone frames the Mac independently restored and checked. **Pixel to Google Drive** shows the direct transfer state and the last checksum receipt. An older frame number can remain visible during a failure. The app also shows the number of raw frames left, those past 24 hours waiting for verification, and the number removed since the update.

The phone schedules a separate retry on a failed transfer. For rate limits the delay starts at about 30 seconds and doubles up to 15 minutes. A longer server retry interval takes precedence, up to 24 hours. An explicit permission, daily quota or storage denial slows retries to once an hour. An unclassified HTTP 403 stays labeled as a rejected upload. The app shares only numeric error categories, HTTP status and timing with a compatible paired Mac. Server error messages and upload links stay out of diagnostics.

## Local space

| Device | Policy |
| --- | --- |
| Pixel | Keep original frames for at least 24 hours, one-second summaries for 30 days and compact five-minute summaries long term. Require local acknowledgment and verified Drive coverage. The app pauses high-rate capture around 500 MiB active database use or below 2 GiB free disk space. Below 512 MiB free, recording pauses. |
| Mac | Keep raw frames at least 48 hours and detailed readings for 30 days. Retain five-minute summaries, critical markers and protected history. The dashboard can show the latest seven archived dates once older summaries exist. Pending history is held. SQLite reuses freed pages internally. |

The Mac reopens each due encrypted archive segment, compares the original rows and rechecks the verified cursors. It processes up to eight segments per pass, retries protected records later and retains compact hashes for delayed phone uploads. A failed, deferred or unavailable phone archive check suspends cleanup on both devices while recording continues. A phone upload receipt alone cannot erase frames. The Pixel needs an authenticated Mac sync with a fresh verification status. When the Mac is off, the 24-hour limit can therefore be exceeded.

These thresholds are minimum ages and soft limits. They never force deletion of unverified recordings. Upload and verification can happen well before a reading reaches its minimum age. The background jobs handle cleanup automatically.

## Inspect a backup on a working Mac

For disaster recovery, preserve `github.share` in the separate private recovery repository and keep the matching `.slk` object on the original Drive. The default local share is `~/Library/Application Support/Strap Lab Recovery/github.share`. The software repository contains neither share. The sealed package includes the archive key, strap identity, collection start and phone files. Its contents do not refresh with measurement uploads. See [Recovery](RECOVERY.md) before changing any of those files.

The installed helper supports two read-only recovery operations, shown here for reference. It takes the job lock to avoid overlap with unattended sync. The first authenticates each Mac segment in bounded memory. The second reconstructs an independent SQLite file and merges available authenticated Pixel uploads, checking overlapping bytes and sequence continuity. It refuses to overwrite an existing destination. An incomplete file retains a private partial name. Large archives require adequate space for a full restore.

```sh
base="$HOME/Library/Application Support/Strap Lab"
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" verify
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" restore "$base/Vault/recovered.sqlite"
```

A reconstructed database contains plaintext health data. Use it for inspection only. Never substitute it for the running recorder or resume strap receipts from it. A replacement installation uses the separate [recovery procedure](RECOVERY.md), which rebuilds backup markers and quarantines pending operations.
