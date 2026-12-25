# Pixel 10 recovery on a replacement Mac

For your very first app, use step 4 of the [installation guide](INSTALL.md#4-your-phone-app). To update an app you built, use its [update section](INSTALL.md#update), which also updates the Mac first.

## If the original phone still works

Keep the app, its data and the original signing identity. Follow [Mac recovery](RECOVERY.md) to retrieve the private share and restore `Phone/` and `collection-start` from the original Drive. The software repository contains no private keys or recovery shares. With the restored certificate, key, public CA, `hosts.txt`, enrollment hash and outbound phone service, the original app can reconnect without a rebuild while its certificate remains valid.

On the same private Wi-Fi, open Strap Lab. The Mac discovers the phone by a name derived from the CA and initiates the connection. The app checks the original certified name on that socket. DHCP changes or a different Mac computer name do not require a new certificate. Leave the recovered `hosts.txt` unchanged. The Mac helper currently checks `en0` for the local subnet. If discovery fails, verify that interface and see [Pixel troubleshooting](ANDROID.md).

Use **Pair Mac** for a missing enrollment. If the Mac lost its credentials, open the time menu, then **Mac connection → Troubleshoot → Replace pairing**. With the Mac helper installed, open `Pair Android.command` on the Mac and enter the temporary code on the phone. Keep the screen private. This replaces the previous enrollment. Tap **Record** if recording is off, confirm your own strap when prompted and check that the Mac reports Pixel primary.

## If the app must be reinstalled or updated

The original recovery package may predate the installed app. Keep the existing app and its recordings. With the original identity restored and a valid certificate, use the matching source release to retrieve its signed APK from the original account's private **Strap Lab Installers** folder.

```sh
python3 -B recover.py installer
```

The command verifies the Drive folder, file digest, APK signature, package, release, trust anchor, host and collection boundary before backing up and replacing the Mac installer, pairing page helper and ZIP. It rejects a downgrade or different bytes at the same build number. If the private release is unavailable, rebuild locally. Both commands accept `--base PATH` for a separate offline restore and `--archives PATH` for the pinned SDK ZIPs described below.

For a rebuild, use a Mac with Python 3.11 or newer, JDK 21, Gradle 8.14 and OpenSSL 3 on PATH. The isolated unsigned build uses Android Gradle Plugin 8.11.1 from Google Maven and Maven Central. For a fully offline build, first cache these dependencies and set `STRAP_GRADLE_OFFLINE=1` in addition to supplying both SDK archives. Signing still happens separately. Phone backups need no other app. They use [one-use links](BACKUPS.md#independent-pixel-backup) from the paired Mac. Run the following in the repository root with the original private files restored under `~/Library/Application Support/Strap Lab`.

```sh
python3 -B mobile/rebuild.py --output "$HOME/Strap-Lab-rebuild"
```

The output directory must be new and outside the installation and source checkout. Use `--base PATH` for a separate offline restore directory containing `collection-start` and `Phone/`. The builder verifies the original APK, the signing certificate, package name, version floor, TLS key and certificate, trust anchor and collection cutoff. It does not update the Mac services or overwrite the old installer. Preserve `signing.p12` and `signing.pass` privately.

Transfer only the signed `Strap-Lab.apk` or its matching versioned ZIP to the Pixel. If using the ZIP, extract it in Files. Open the APK and choose **Update** for the existing app. Keep Android security checks enabled. If Android refuses an update, keep the installed app intact and check the package signer and version. A different signing key cannot update the existing installation. See [Android app signing](https://developer.android.com/studio/publish/app-signing) and [apksigner verification](https://developer.android.com/tools/apksigner).

## Trusted Android tooling

Review the [Android SDK terms](https://developer.android.com/studio/terms) before using the SDK. The script downloads the following official SDK archives into temporary storage and verifies their SHA-256 digests before extraction. It runs no license acceptance command. For an offline build, put these exact ZIPs in a directory and pass `--archives PATH`.

| Archive | SHA-256 |
| --- | --- |
| [platform-36_r02.zip](https://dl.google.com/android/repository/platform-36_r02.zip) | `37607369a28c5b640b3a7998868d45898ebcb777565a0e85f9acf36f29631d2e` |
| [build-tools_r36_macosx.zip](https://dl.google.com/android/repository/build-tools_r36_macosx.zip) | `04e7f3a72044de4926fa038fa0e251a37bba1e1c3fb8beab6f8401bfd9eb4bf3` |

The ZIPs were checked against [Google's SDK repository metadata](https://dl.google.com/android/repository/repository2-3.xml) before pinning. Never disable digest verification to resolve a download failure.

## Exceptional identity recovery

The following options stage material only. Use them on a separate replacement installation before starting the Mac services. An expired certificate permits offline restoration, but validation and registration require a valid replacement. Preserve earlier private files for rollback. Changes to the signer, certificate, phone enrollment or installer require [coordinated recovery renewal](RECOVERY.md#maintain-recovery-on-the-original-mac). **Never send the Private directory to the phone, Drive or GitHub.**

- **Expired or missing TLS certificate, original signer intact.** Add `--renew-tls` on the replacement Mac while connected to private Wi-Fi. The new APK keeps the original signing key and uses a fresh CA and server identity. In the offline replacement installation, preserve the original files separately, then place the four new TLS files from `Private/` into `Phone/` with owner-only permissions, alongside the restored signer, enrollment hash, newly built APK and matching ZIP. Repeat `python3 -B provision_mac.py check`. Install the matching update on the phone. The original app trusts only its original CA, so both sides must switch together.
- **New identity for a separate installation.** Add `--fresh` only if no identity survives and no installed app must be updated. This stages new signing and TLS files in `Private/`. Preserve them privately. This build mode cannot restore the original signer, prior pairing, private phone data or encrypted Drive backup. The Mac disaster recovery procedure requires an existing enrollment. Never clear a working Pixel to use this option.

Both exceptional modes require a valid original collection boundary. Neither starts a new recording era or moves the strap history cursor. The offline checks in `tests/test_mobile_rebuild.py` exercise package and key safeguards using synthetic inputs.
