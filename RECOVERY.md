# Recover Strap Lab after losing a Mac

This guide restores an archive you already have. For a first installation see [INSTALL.md](INSTALL.md).

**Retrieve `github.share` from the separate private recovery repository or a verified offline copy first.** You also need the original personal Google Drive account. The software repository contains neither share. Verify the separate recovery copy before relying on it. Protect access to both accounts and keep an existing Pixel installation and its queued recordings intact.

## What survives

| Location | Contents |
| --- | --- |
| Software repository | Source, pinned dependencies, build tools, tests and setup instructions. |
| Private recovery repository | Only `github.share`, a header plus 32 random bytes. |
| Private Drive → Strap Lab Installers | Separately signed, versioned APKs for updating the installer after recovery. |
| Drive → Strap Lab Encrypted Archive → Mac | Encrypted measurement segments and `recovery-<sha256 of github.share>.slk`. This object contains the second random share and the AES-GCM encrypted recovery package. |
| Drive → Strap Lab Encrypted Archive → Pixel | Encrypted phone uploads, including available readings that may still be missing from the Mac segments. |

Together the two shares unlock the archive key, original Drive folder IDs, selected strap hash, collection start, paired phone identity, server certificate and key, trust anchor, host list, Android signer and password, APK and installer ZIP. Keep the private file off the archive Drive and outside the source checkout. Anyone with both shares and access to the archive can recover the recordings and private keys.

The package excludes the live SQLite database, Google credentials and temporary upload grants. Only measurements that reached Drive can be rebuilt after total device loss. Recent journal edits travel with the next Mac measurement upload. A surviving Pixel may still sync queued readings. Historical summaries cannot replace missing live waveforms.

## Replacement Mac

Use a fresh Apple Silicon macOS user installation with enough space for the full uncompressed archive, indexes, temporary files and both Python environments. Keep any earlier Mac recorder offline to avoid concurrent writers. Do not run these steps over an existing installation.

### 1. Retrieve the private share and prepare the tools

Install Xcode Command Line Tools with `xcode-select --install` if needed. Authenticate Git for the private repository under the login that will run Strap Lab. Use a new private destination outside the software checkout and cloud-synced folders.

```sh
umask 077
printf '%s' 'Paste the private companion repository clone URL > '
read -r private_url
git clone -- "$private_url" "$HOME/Strap Lab Private"
share="$HOME/Strap Lab Private/github.share"
test -s "$share"
```

If using a trusted offline copy instead, set `share` to its absolute path. Give only your login access. Keep this terminal open for the following commands. Install Apple Silicon Homebrew, then run the following.

```sh
brew install python@3.14 uv openssl@3 rclone
export PATH="$(brew --prefix python@3.14)/libexec/bin:$(brew --prefix openssl@3)/bin:$PATH"
command -v git python3 uv swiftc openssl rclone
python3 --version
openssl version
```

Use Python 3.14 and OpenSSL 3 for these commands. The installer uses uv to prepare CPython 3.14 for the recorder and 3.12 for sleep analysis. Keep the underlying Python installations available. Internet access is needed for missing dependencies and Drive.

On the replacement Mac, use `/opt/homebrew/bin/rclone config` to configure the original owner's personal Google Drive. Follow [rclone's Google Drive setup](https://rclone.org/drive/) for browser authorization. Choose the `drive` scope for access to existing files and future uploads. It grants broad access to that account. Leave Shared Drive disabled. Keep the configuration private and accessible to this login without interactive prompts.

`/opt/homebrew/bin/rclone listremotes --type drive` must show exactly one Drive remote. The software checks the original private folders and IDs. Creating similarly named folders in another account cannot restore the archive.

### 2. Clone and restore

Use a new local directory outside cloud-synced folders. Copy the HTTPS or SSH clone URL from **Code** in the software repository. If already in a trusted source clone, skip the clone and directory change. Stop if the clone or directory change fails.

```sh
printf '%s' 'Paste the software repository clone URL > '
read -r software_url
git clone -- "$software_url" local-ble-recorder && cd local-ble-recorder
```

```sh
python3 -B provision_mac.py prepare
python3 -B recover.py verify --share "$share"
python3 -B recover.py restore --share "$share"
python3 -B provision_mac.py check
```

Stop on any error. `prepare` requires a new `~/Library/Application Support/Strap Lab/` directory and builds the software and encryption helper. `verify` checks the package, folder binding and minimum Mac archive generation recorded at enrollment. A successful package check alone cannot establish that every later upload is present.

`restore` needs a prepared, offline installation. It authenticates and replays the Mac segments and available contiguous Pixel uploads, checks identity and timestamps, rebuilds verification markers and quarantines the old history cursor and pending commands. It discards stale connection leases. `check` validates the offline files and rebuilt database. These steps start no services.

The original APK may be older than the phone. Follow [Android installer recovery](ANDROID-REBUILD.md#if-the-app-must-be-reinstalled-or-updated) to refresh the local distributor with `python3 -B recover.py installer` using the checkout for the desired release. Include the same `--base` on a rehearsal. Keep a working phone installation intact.

If the surviving Pixel saw Mac readings beyond the last recoverable segment, new Mac readings continue above the phone's previous sequence number. The phone keeps Mac detail beyond that gap because its cleanup permission covers only a continuous verified range. Verification of phone recordings proceeds independently.

An expired phone certificate allows offline restoration. Both `check` and `register` require a valid one. If it has expired, follow [Android certificate renewal](ANDROID-REBUILD.md#exceptional-identity-recovery) with the recovered signer before repeating `check`.

For a rehearsal, append `--base "$HOME/Strap Lab rehearsal"` to each of those four Python commands, using a fresh private destination. This creates a full plaintext local copy. Stop after `check`. The registration command is only for the default installation.

#### Restore from a local copy, without Google

A folder made by [`drive_copy.py`](BACKUPS.md#a-second-copy-on-this-mac) is enough together with the private share. Append `--copy "/path/to/Strap Lab Drive Copy"` to the `verify` and `restore` commands above. Without that tool, download the archive's `Mac` and `Pixel` folders and **Strap Lab Phone Uploads** in a browser and build the same layout: a private folder with one folder `Mac` for the first and one folder `Pixel` for the phone files of the other two. Nothing newer than the copy is restored.

#### If the archive folder is called Strap Lab Archive

That archive is reached through the [script in your Google account](BACKUPS.md#move-the-archive-to-the-scripts-access), so skip rclone. After `prepare`, run `drive_grant.py fingerprint` with the new Mac's runtime, put the result into the script's line `const MAC`, delete the script property `key`, publish a new version under **Manage deployments** and run `phone_drive.py connect ADDRESS`. Then continue with `verify`. A recovery refuses a Drive folder that the backup does not use, because newer readings are in the other one. For a rehearsal with a separate `--base`, add `--rehearsal` to accept it. The phone receives the new key at its next sync.

### 3. Confirm the same strap before first launch

CoreBluetooth may assign the same physical strap a new identifier on a replacement Mac. If needed, allow Bluetooth for the local runtime and inspect nearby compatible advertisements without connecting.

```sh
base="$HOME/Library/Application Support/Strap Lab"
"$base/runtime/bin/python" -I -B "$base/app-0.7/ble_recorder.py" scan
```

Confirm the strap independently using its known device identity. A name or strongest signal alone is insufficient. If uncertain, stop here. If the identifier changed, run the following before registration and enter the confirmed Mac UUID at the hidden prompt.

```sh
python3 -B provision_mac.py bind --same-physical-strap
python3 -B provision_mac.py check
```

The one-time binding saves a local radio hash and preserves the archive identity. It neither connects nor pairs. Never change the collection start or manually reactivate a quarantined history receipt.

### 4. Start and verify

Only continue if you authorize background control of this specific strap, automatic paired-device sync and encrypted Drive backups. The recorder can query the strap and start or stop streams. Alarms require separate confirmation. Restored history receipts remain quarantined. For standard-only standalone recording, use the [Mac instructions](README.md#record-on-a-mac) in a separate archive instead.

```sh
python3 -B provision_mac.py register --allow-vendor-controls
./start.sh
```

Registration checks the Drive inventory again and creates the recorder, phone bridge and backup login jobs. It refuses to overwrite existing registrations. If startup is slow, wait and reopen the dashboard. See [Mac operation](RUN-OFFLINE.md) for startup checks.

If registration stops partway through, check the interrupted installation from the same macOS login.

```sh
base="$HOME/Library/Application Support/Strap Lab"
test -f "$base/registration.pending" && echo "Registration pending"
for job in vault phone recorder
do
  launchctl print "gui/$(id -u)/local.straplab.$job" >/dev/null && echo "$job loaded"
done
```

When **Registration pending** appears, resolve the reported error, then run `python3 -B provision_mac.py register --resume --allow-vendor-controls` from the same checkout. The command matches the pending installation, compares existing login files byte for byte and checks loaded paths and arguments. Before starting any missing job, it rechecks the software, certificates, database and Drive. It leaves loaded jobs running. If all three are already loaded, it only finishes the pending registration.

If registration failed before creating the marker and no login files or jobs exist, correct the original problem and retry `register --allow-vendor-controls`. If files or jobs conflict, preserve them for review. Do not remove login files, manufacture a marker or repeat the restore on top of the installation.

Bring the original Pixel onto the same trusted Wi-Fi. Open Strap Lab and tap **Record** if needed. Check recent timestamps, phone handoff, the last synced report and the next verified Drive upload. Keep the existing pairing when it works. See [Pixel operation](ANDROID.md) or [Android rebuild](ANDROID-REBUILD.md) for a replacement phone, a signing issue or an expired certificate. Strap history acknowledgments remain disabled pending separate reconciliation.

## Maintain recovery on the original Mac

Only for initial enrollment on a working Mac, `python3 -B recover.py create` creates the matching recovery material. The default private file is `~/Library/Application Support/Strap Lab Recovery/github.share`, outside the installation. The create, verify and restore commands accept `--share PATH` to select a private file elsewhere.

Preserve the exact binary file in the separate private recovery repository. Verify it from a fresh private clone with `python3 -B recover.py verify --share "$share"`, setting `share` to the retrieved copy. An independent offline copy also protects against loss of GitHub access. Never rerun enrollment to replace a missing share on a replacement Mac.

The recovery package is a fixed snapshot. Running `create` again verifies the original identity. Updating only the installer leaves both shares intact. Changing the signing identity, phone enrollment, certificates, archive key or folder binding requires coordinated renewal of the two shares. Preserve the previous working pair until a replacement has passed a full rehearsal. Continuous [measurement backups](BACKUPS.md) do not rotate these files.
