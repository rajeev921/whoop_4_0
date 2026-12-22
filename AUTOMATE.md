# Strap Lab 1.40 on Pixel · Automate setup

Use the same personal Google Drive that holds your Strap Lab backups. Your existing paired Pixel already has its archive key. A new phone needs one paired enrollment before independent use.

## Set up once

1. Download Strap-Lab-Pixel-1.40.apk and choose Update. Keep the existing private Strap-Lab-Backup-1.38.flo if already imported. Otherwise download it to the Pixel.
2. Install Automate by LlamaLab in the same Android profile as Strap Lab.
   https://play.google.com/store/apps/details?id=com.llamalab.automate
3. In Automate open Flows → menu → Import, then choose the .flo from Downloads. Open Strap Lab Backup. Check the two Google Drive blocks use the intended Google account and the same folder, My Drive / Strap Lab Pixel Backups. Keep that folder private. Avoid duplicate folders or renaming files.
4. Tap Start in Automate. Approve access to the selected Google Drive in Android when prompted. Keep the flow running. It waits for a Strap Lab broadcast. For persistence after restarting the phone, enable Automate's run-on-startup option. Keep recording enabled in Strap Lab. No Tasker profile or purchase is required.
5. In Strap Lab open the time menu (for example 24h) → Drive backup → Automate · free flow → Enable. Accept any pending account prompt in Automate. The app preserves your previous choice until you select Automate.
6. Open Sensor → Sync & storage → Pixel to Google Drive. Look for “download verified” with a fresh time and growing frame number. This is separate from “Drive via Mac”. A first catch-up can take several passes. Older upload receipts, an enabled flow, and a visible Drive file alone do not prove a successful restore.

Keep the .flo private. It contains the selected email address and account fingerprint. The encryption key, Google token and sensor readings are excluded. This flow uses 12 of the 30 blocks available across running flows in the free edition. Other flows may use up to 18 while this one runs. Keep only one copy running.

## How to verify with the Mac off

The phone needs internet and can use mobile data. Check for a new independent restore after an hour away from the Mac. Android may defer background work. The Pixel schedules each pass and wakes Automate only for an actual upload or recheck. Each pass handles up to eight new encrypted files and eight rechecks. A backlog can continue after two minutes.

Strap Lab compares a full download with the encrypted upload, authenticates it and checks the original readings. Once the newest frame in a file is strictly older than 24 hours it must pass another fresh download, hash, authentication and row comparison before those raw frames can be removed. Compact history stays. During the next successful eligible pass check “Raw frames removed” and “Over 24h awaiting Drive recheck”. A missing file, network loss or failed verification extends retention. The time limit is a minimum age.

For a battery comparison use Sensor's completed locked intervals with Bluetooth on and the phone unplugged. Compare similar durations with similar signal coverage, mobile or Wi-Fi use and Mac availability. The rate measures the whole phone. A first backlog transfer is a different workload from a steady hourly backup.

## If it waits

From the time menu choose Drive backup → Open Automate in this profile. A successful launch confirms the helper is reachable in that Android profile. In Automate open the actual Strap Lab Backup flow. A running flow normally waits at Broadcast receive. If stopped, start it. Use a single running copy. Return to Strap Lab and choose Drive backup → Automate → Enable.

Sensor shows whether the flow contacted the provider, read its operation or requested the file. “No flow response” means Strap Lab saw no matching provider request during the transfer window. Check the flow log for Broadcast receive followed by Content read. A failure at Content read is a local handoff issue. An upload or download error later in the log requires checking the Drive account and permissions. Hide account information, long IDs and content URIs when sharing a log.

Check the flow log in Automate, the selected account in both Drive blocks and that the flow is waiting at Broadcast receive. If a Google prompt is pending, open Automate. After correcting a local problem, choosing Automate → Enable again requests a check. For a quota warning, leave the schedule alone. Recognized rate limits back off from five minutes to an hour and honor longer numeric retry hints up to one day. A failed transfer keeps its originals.

If import fails, keep recording and keep the original file. Note the Automate version and exact error with account details hidden. The flow is generated in Automate's binary format and requires a real import check. There is no need to uninstall Strap Lab, erase storage, create a developer project or provide passwords. Drive backup → Use Mac links restores the paired option. Earlier verified files can require their original helper for a fresh download.

Official help

https://llamalab.com/automate/doc/premium.html
https://llamalab.com/automate/doc/block/gdrive_upload.html
https://llamalab.com/automate/doc/block/gdrive_download.html
