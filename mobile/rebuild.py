"""Rebuild a Pixel release in isolation. Never replace a live installation."""
import argparse
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

if __package__:
    from . import build, setup_phone
else:
    import build
    import setup_phone

bridge = build.bridge
SIGNING = ('signing.p12', 'signing.pass')
TLS = ('server.pem', 'server.key', 'strap-ca.pem', 'hosts.txt')
REPOSITORY = 'https://dl.google.com/android/repository/'
# Verified against Google's repository2-3.xml, then pinned by SHA-256.
PLATFORM = 'platform-36_r02.zip'
TOOLS = 'build-tools_r36_macosx.zip'
CHECKSUMS = {
    PLATFORM: '37607369a28c5b640b3a7998868d45898ebcb777565a0e85f9acf36f29631d2e',
    TOOLS: '04e7f3a72044de4926fa038fa0e251a37bba1e1c3fb8beab6f8401bfd9eb4bf3',
}


def sdk_files(root, archives=None):
    """Unpack only pinned SDK content into a new private build directory."""
    sdk = root / 'sdk'
    sdk.mkdir()
    for name, expected in CHECKSUMS.items():
        path = (archives or root) / name
        if not archives:
            with urllib.request.urlopen(REPOSITORY + name, timeout=90) as src, path.open('xb') as dst:
                shutil.copyfileobj(src, dst)
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'Android SDK checksum mismatch for {name}')
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                if name == PLATFORM:
                    archive.extractall(sdk / 'platforms')
                else:
                    for entry in archive.infolist():
                        dest = Path(archive.extract(entry, sdk / 'build-tools'))
                        if entry.external_attr >> 16 & 0o111:
                            dest.chmod(0o700)
    (sdk/'build-tools/android-16').rename(sdk/'build-tools/36.0.0')
    return sdk


def identity(apk, tools):
    report = subprocess.check_output(
        [tools/'apksigner', 'verify', '--print-certs', apk], text=True)
    signatures = re.findall(r'certificate SHA-256 digest: ([0-9a-f]{64})', report)
    info = subprocess.check_output([tools/'aapt2', 'dump', 'badging', apk], text=True)
    package = re.search(r"^package: name='local[.]straplab[.]phone' versionCode='([0-9]+)'", info)
    if len(signatures) != 1 or not package:
        raise ValueError('Unexpected APK signer count or package')
    return signatures[0], int(package[1])


def check_tls(phone):
    bridge.tls_context(phone)  # Verify server private key matches the certificate.
    host, = re.findall(r'^https://([A-Za-z0-9-]+[.]local):[0-9]+$',
                       (phone/'hosts.txt').read_text('ascii'), re.MULTILINE)
    build.run('openssl', 'verify', '-CAfile', phone/'strap-ca.pem',
              '-verify_hostname', host, phone/'server.pem', quiet=True)
    return host


def new_tls(path):
    wifi = bridge.interface()
    if not wifi or not shutil.which('scutil'):
        raise ValueError('Join private Wi-Fi on the replacement Mac first')
    host = subprocess.check_output(['scutil', '--get', 'LocalHostName'], text=True).strip()
    build.make_material(path, host + '.local', wifi[0])


def copy_private(src, dest):
    if src.is_symlink() or not src.is_file():
        raise ValueError('Missing or unsafe private input ' + src.name)
    with src.open('rb') as data, dest.open('xb') as target:
        os.fchmod(target.fileno(), 0o600)
        shutil.copyfileobj(data, target)


def rebuild(base, output, *, archives=None, fresh=False, renew_tls=False):
    if os.path.lexists(output) or output.resolve().is_relative_to(base.resolve()):
        raise ValueError('Choose a new output directory outside the installation')
    if fresh and renew_tls:
        raise ValueError('Choose only one identity mode')
    old = base/'Phone'
    if fresh and any(os.path.lexists(old/f) for f in SIGNING + TLS + (
            'paired.sha256', bridge.APK, setup_phone.RELEASE)):
        raise ValueError('Refusing to replace or fork an existing phone identity')
    cutoff = float((base/'collection-start').read_text('ascii'))
    if not 1577836800 <= cutoff <= time.time():
        raise ValueError('Restore the original collection boundary first')
    for command in ('java', 'javac', 'keytool', 'openssl', 'gradle'):
        if not shutil.which(command):
            raise RuntimeError('Missing required tool ' + command)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        phone = root/'Phone'
        phone.mkdir(mode=0o700)
        copy_private(base/'collection-start', root/'collection-start')
        tls = old
        if fresh or renew_tls:
            tls = root/'new'
            new_tls(tls)
        for name in TLS:
            copy_private(tls/name, phone/name)
        for name in SIGNING:
            copy_private((tls if fresh else old)/name, phone/name)
        host = check_tls(phone)
        sdk = sdk_files(root, archives)
        tools = next((sdk/'build-tools').glob('*/aapt2')).parent
        previous = None
        if not fresh:
            reference = root/'previous.apk'
            if (old/bridge.APK).is_file():
                copy_private(old/bridge.APK, reference)
            else:
                with zipfile.ZipFile(old/setup_phone.RELEASE) as bundle:
                    reference.write_bytes(bundle.read(bridge.APK))
            previous = identity(reference, tools)
            if not renew_tls:
                with zipfile.ZipFile(reference) as before:
                    if before.read('res/raw/strap_ca.pem') != (phone/'strap-ca.pem').read_bytes():
                        raise ValueError('Original phone trust anchor mismatch')
                    if f'https://{host}:{bridge.TLS_PORT}' not in before.read('assets/hosts.txt').decode().splitlines():
                        raise ValueError('Original certified name mismatch')
        build.build(sdk, phone)
        signer, version = identity(phone/bridge.APK, tools)
        if previous and (signer != previous[0] or version < previous[1]):
            raise ValueError('APK signer changed or version downgraded')
        with zipfile.ZipFile(phone/bridge.APK) as app:
            if int(app.read('assets/cutoff.txt')) != math.ceil(cutoff * 1000):
                raise ValueError('Unexpected APK cutoff')
        checksum = setup_phone.package(phone)
        output.mkdir(mode=0o700)
        if fresh or renew_tls:
            # Keep the new trust material separate from the distributable ZIP.
            private = output/'Private'
            private.mkdir(mode=0o700)
            for name in TLS + (SIGNING if fresh else ()):
                copy_private(phone/name, private/name)
        copy_private(phone/bridge.APK, output/bridge.APK)
        copy_private(phone/setup_phone.RELEASE, output/setup_phone.RELEASE)
        return checksum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=bridge.BASE)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--archives', type=Path, help='Use locally cached SDK ZIPs')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--renew-tls', action='store_true', help='Keep original APK signer, stage new TLS')
    mode.add_argument('--fresh', action='store_true', help='Only for a new identity and no existing app')
    digest = rebuild(**vars(parser.parse_args()))
    print('Verified', setup_phone.RELEASE, 'APK SHA-256', digest)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError,
            zipfile.BadZipFile) as exc:
        # A failed OpenSSL command may include a private host name or file path.
        sys.exit('Rebuild failed. ' + (str(exc) if type(exc) in (ValueError, RuntimeError)
                                       else type(exc).__name__) + ' See ANDROID-REBUILD.md.')
