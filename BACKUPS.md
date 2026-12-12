# Private Drive archive

The configured personal Google Drive holds **Strap Lab Encrypted Archive** with private **Mac** and **Pixel** subfolders. Keep the configured names, locations and permissions unchanged. The Mac checks ownership, sharing and folder IDs before work. The Mac folder also contains a separate encrypted recovery package. Follow [Recovery](RECOVERY.md) to verify it and rebuild a replacement Mac.

## Upload and verification

The signed-in Mac runs `local.straplab.vault` on login and at 15-minute intervals. It uses the existing local rclone authorization and a private folder binding. The worker snapshots bounded packet and auxiliary ranges together with metadata and small journal tables. Changes to journal entries are included with the next measurement increment. Snapshots are compressed and sealed with AES-256-GCM. Names include the generation number and SHA-256 of the encrypted file. The previous name inside each sealed snapshot links the generations.

A successful upload alone does not permit cleanup. A separate download must match the ciphertext hash, authenticate, decompress, open as SQLite and pass integrity, ownership, collection boundary, sequence and local row comparisons. Only then does a transaction advance both the Mac packet and applicable phone sequence markers. A missing file, changed key, duplicate name, failed comparison or stale worker status blocks affected cleanup. The Mac checks an eligible segment again before reclaiming storage.

The phone gets single-use upload URLs and a source-specific encryption key via authenticated local sync. Each URL can upload one opaque file in Pixel. The Pixel validates the host and receipt checksum. It cannot list Drive, read Mac objects or delete cloud data with a grant. The Mac downloads, authenticates and reconciles the original phone frames. It can ingest a contiguous new sequence from Drive even before the two devices meet again. The next Mac increment includes those imported frames. Raw records may be present in both encrypted archives, while sequence checking prevents duplicate local records.

The phone tries direct upload every 15 minutes while running. Mobile data may be used. The Mac refills up to 12 single-use grants per pass, up to 104 ready grants. At one grant per 15 minutes a full pool covers about 26 hours. Failures and catch-up can use them faster. An individual grant is locally retired after six days. Rejoin home Wi-Fi to refill. Offline frames queue locally until a path works. Live capture and local calculations continue independently while storage allows.

## Local space

| Device | Policy |
| --- | --- |
| Pixel | Keep original frames for at least 24 hours, one-second summaries for 30 days and compact five-minute summaries long term. Require local acknowledgment and verified Drive coverage. The app pauses high-rate capture around 500 MiB active database use or below 2 GiB free disk space. Below 512 MiB free, recording pauses. |
| Mac | Keep full waveforms at least 72 hours and detailed readings for 30 days. Retain five-minute summaries, critical markers and protected history. The dashboard can show the latest seven archived dates once older summaries exist. Pending history is held. SQLite reuses freed pages internally. |

These thresholds are minimum ages and soft limits. They never force deletion of unverified recordings. Upload and verification can happen well before a reading reaches its minimum age. The background jobs handle cleanup automatically.

## Inspect a backup on a working Mac

For disaster recovery, preserve `github.share` in the separate private recovery repository and keep the matching `.slk` object on the original Drive. The default local share is `~/Library/Application Support/Strap Lab Recovery/github.share`. The public source repository contains neither share. The sealed package includes the archive key, strap identity, collection start and phone files. Its contents do not refresh with measurement uploads. See [Recovery](RECOVERY.md) before changing any of those files.

The installed helper supports two read-only recovery operations, shown here for reference. It takes the job lock to avoid overlap with unattended sync. The first authenticates each Mac segment in bounded memory. The second reconstructs an independent SQLite file and merges available authenticated Pixel uploads, checking overlapping bytes and sequence continuity. It refuses to overwrite an existing destination. An incomplete file retains a private partial name. Large archives require adequate space for a full restore.

```sh
base="$HOME/Library/Application Support/Strap Lab"
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" verify
"$base/runtime/bin/python" -I -B "$base/app-0.7/vault_service.py" restore "$base/Vault/recovered.sqlite"
```

A reconstructed database contains plaintext health data. Use it for inspection only. Never substitute it for the running recorder or resume strap receipts from it. A replacement installation uses the separate [recovery procedure](RECOVERY.md), which rebuilds backup markers and quarantines pending operations.
