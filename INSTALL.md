# Install Strap Lab from the beginning

This guide takes you from an empty Mac to your own strap recording on your own phone, with encrypted backups in your own Google Drive. You make your own app, keys and archive. Nothing in this repository contains someone else's.

Allow about an hour. Every step can be repeated, and none replaces something that already exists. `./setup.sh status` always shows what is done and what comes next.

**Only want to look?** The [demo](README.md#run-the-demo) needs no strap, phone or account.

## What was tested, and what was not

| Part | Tested with | Expect |
| --- | --- | --- |
| Strap | One WHOOP 4.0, firmware 41.17.4.0 | Pulse works on any strap that offers standard Bluetooth heart rate. Saved strap history is read only with this exact firmware. |
| Phone | Pixel 10 with Android 16 | The app can be installed from Android 10 on. Background recording and Bluetooth behave differently between makers. |
| Mac | Apple Silicon | Intel Macs are not supported. |
| These steps | The software and app steps on an empty user folder. Strap, phone and Drive with simulations. | No second person's strap, phone and account have gone through the whole guide yet. |

If a step stops with a message, nothing was half replaced. Correct what it names and repeat the same command.

## 1. Tools

You need about 5 GB of free space, more for recordings. Install Apple's tools and [Homebrew](https://brew.sh), then:

```sh
xcode-select --install
brew install uv openjdk@21 gradle@8 openssl@3
```

Homebrew keeps three of them off the normal path. Run this line in every new Terminal window before step 4:

```sh
export PATH="$(brew --prefix openjdk@21)/bin:$(brew --prefix gradle@8)/bin:$(brew --prefix openssl@3)/bin:$PATH"
```

`uv` brings the right Python versions. Apple's own `python3` is too old.

## 2. Software

Use a folder that is not synced to a cloud service.

```sh
git clone https://github.com/rajeev921/whoop_4_0.git strap-lab
cd strap-lab
./setup.sh
```

This checks and installs the recorder, the phone link and the encryption helper in `~/Library/Application Support/Strap Lab`. Nothing starts yet. Keep the `strap-lab` folder, you need it for the next steps and for updates.

## 3. Your strap

Wear the charged strap, switch Bluetooth off on phones that use it, and keep other straps away.

```sh
./setup.sh strap
```

macOS asks once whether Terminal may use Bluetooth. Choose your strap from the list and confirm that it is yours.

Then enter the day since when **only you** have worn this strap. Earlier readings are never stored, and the date cannot be changed later. Press Enter to begin now. For a strap that has always been yours, use the day you got it, so that readings already saved on the strap can be used in step 8.

## 4. Your phone app

The Mac must be on your home Wi-Fi.

```sh
./setup.sh phone
```

This downloads two Android packages from Google, checks them, and builds an app that only fits your Mac. Read the [Android SDK terms](https://developer.android.com/studio/terms) first. Your signing key and certificates are now in `~/Library/Application Support/Strap Lab/Phone`. **Keep a private copy of that folder.** Without the key you can never update the app, only delete and reinstall it.

## 5. Start the Mac

```sh
./setup.sh start
```

You choose once between two modes. **Standard** only listens to Bluetooth heart rate and battery. **Full** also lets the Mac switch the strap's motion and optical streams and read saved history. See [what full mode does](RUN-OFFLINE.md#permission-to-control-the-strap). The recorder and the phone link then start by themselves at every login. Allow Bluetooth and the background items when macOS asks.

`./start.sh` opens the dashboard. Wait until a current pulse appears.

## 6. Connect the phone

Phone and Mac must be on the same Wi-Fi.

```sh
./setup.sh pair
```

1. The Mac opens a private page with a ten-digit code. It is valid for two hours.
2. Copy `Strap-Lab-Pixel-<version>.zip` from `~/Library/Application Support/Strap Lab/Phone` to the phone, by USB cable or through your own Google Drive. Copy only this ZIP, never the other files in that folder.
3. On the phone open the **Files** app, extract the ZIP, open `Strap-Lab.apk` and confirm the installation. Android asks whether Files may install apps. You can withdraw that afterwards.
4. In the app tap **Pair Mac** and enter the ten digits.
5. Tap **Record**, choose **Standard** or **Allow controls**, allow **Nearby devices** and **Notifications**, and confirm your strap.

From now on the phone records, also away from home and with the screen locked. The Mac takes over only when the phone is unavailable. When both are on the same Wi-Fi, they exchange readings without any action.

**The phone keeps showing Waiting?** Open `Pixel Address.command` in the source folder and enter the Wi-Fi address that **Pair Mac** shows. More help is in [Handoff and troubleshooting](ANDROID.md#handoff-and-troubleshooting). The Mac uses the network interface `en0`, normally its built-in Wi-Fi.

## 7. Backups to your Google Drive

Backups are encrypted on the phone and on the Mac before they leave. A small script in your own Google account hands out one-use upload links, so the phone can back up without the Mac. No Google Cloud project, extra app or password is needed.

```sh
./setup.sh drive
```

This prints the steps for the script with the one line you have to change in it. Google warns that the app is not verified, because it is your own. Publish it, copy the web app address and run right away:

```sh
./setup.sh drive ADDRESS
```

The first caller receives the script's signing key, so do not wait or share the address before this. The command uploads a first backup, downloads it again and compares it. If it says that there are no readings yet, repeat it after recording for a few minutes.

**Your recovery file.** After the phone is paired, this command also writes `~/Library/Application Support/Strap Lab Recovery/github.share`. Copy it to a place outside this Mac **and** outside Google Drive, such as a password manager or a USB stick. If the Mac is lost, this file and your Google account together bring everything back, as described in [Recovery](RECOVERY.md). Without it nobody can open the backups.

Afterwards everything is automatic. The phone uploads about once an hour, the Mac checks every 15 minutes, and both remove old original data only after a copy was downloaded from Drive and compared. See [Drive archive](BACKUPS.md).

## 8. Readings saved on the strap (optional)

The strap stores readings while nothing is connected. Strap Lab can fetch them, which fills gaps. It must confirm each batch, and **the strap may then discard its own copy**, so another app will not get those readings. Each batch is saved and read back before that. This needs full mode and firmware 41.17.4.0.

```sh
./setup.sh history
```

1. Agree to the question.
2. Tap **Stop recording** on the phone and leave the strap near the Mac for a few minutes. The Mac makes the first read.
3. Run the same command again. It then allows the phone to do the same.
4. Tap **Record** on the phone again with **Allow controls**.

If the strap still holds readings from before your start date, Strap Lab turns history off for good and says so. Nothing is confirmed or lost, and live recording is not affected.

## Daily use

There is none. Wear the strap, keep it charged and keep recording on in the app. After a phone restart recording continues by itself. After a force stop, tap **Record** again.

| I want to | See |
| --- | --- |
| Understand the phone's pages | [Pixel recorder](ANDROID.md) |
| Open the Mac dashboard | `./start.sh` and [Mac operation](RUN-OFFLINE.md) |
| Know how sleep, recovery and strain are calculated | [Daily monitoring](COACH.md) |
| Check the backups | [Drive archive](BACKUPS.md) |
| Move to a new Mac | [Recovery](RECOVERY.md) |

## Update

```sh
git pull
./setup.sh update
```

This builds the new app with your existing key, then updates the programs on the Mac and restarts them, which takes about half a minute. If anything fails, the previous files stay or come back. A new app needs the tools from [step 1](#1-tools) on the path.

**Always update the Mac first and the phone second.** An older Mac can reject what a newer phone sends. The command prints which ZIP to copy to the phone. Extract it there, open `Strap-Lab.apk` and choose **Update**. Never uninstall the app for an update, that deletes its readings.

## Remove

Stop and remove the login services, for each of `recorder`, `phone` and `vault`:

```sh
launchctl bootout "gui/$(id -u)/local.straplab.recorder"
rm ~/Library/LaunchAgents/local.straplab.recorder.plist
```

Your readings and keys stay in `~/Library/Application Support/Strap Lab` until you delete that folder yourself. Uninstalling the phone app deletes the readings on the phone. The backups stay in your Drive until you delete them there.

## When something does not work

| Message or sign | What to do |
| --- | --- |
| `Missing uv` or `Missing java, gradle …` | Repeat the `brew install` and `export PATH` lines from step 1 in this window. |
| `No strap found` | Wear the strap, charge it, switch off Bluetooth on phones that use it, allow Bluetooth for Terminal under System Settings → Privacy & Security. |
| `Setup was interrupted before` | The first setup stopped halfway. Move the named files away and repeat `./setup.sh strap`. |
| `This installation already has a strap` | A second strap needs its own Mac user account. The archive belongs to one strap. |
| Dashboard shows no pulse | See [Startup and sync checks](RUN-OFFLINE.md#startup-and-sync-checks). |
| Phone does not find the Mac | Same Wi-Fi, no guest network, no VPN. See [troubleshooting](ANDROID.md#handoff-and-troubleshooting). |
| Script answers `claimed` | Someone called it before you. Delete the property `key` under **Project Settings → Script properties** and run the command again. |
| `This Drive already holds a Strap Lab archive` | You already have backups there. Continue with [Recovery](RECOVERY.md) so that your old key is used. |

Never post recordings, diagnostic files, dashboard links, recovery files or anything from `Phone` and `Vault` in a public issue. Reproduce the problem with the demo instead.
