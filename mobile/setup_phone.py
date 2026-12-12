"""Install the read-only companion, or reissue a local pairing code on this Mac."""
from http.client import HTTPSConnection
from pathlib import Path
import hashlib
import io
import zipfile
import os
import plistlib
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import bridge
import outbound
from pair_page import write_page

ROOT = bridge.HOME
LABEL = 'local.straplab.phone'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
RUNTIME = bridge.BASE / 'runtime/bin/python'


def install():
    if PLIST.exists():
        raise SystemExit('Existing phone service preserved. Use pair for a fresh code.')
    if not (ROOT/bridge.APK).is_file() or not (bridge.BASE/'app-0.7/coach.py').is_file():
        raise SystemExit('Missing Android build or recorder')
    for name in ['bridge.py','pair_page.py','outbound.py','discover.py','setup_phone.py']:
        bridge.atomic(ROOT/name, (HERE/name).read_bytes())
    config = dict(Label=LABEL, ProgramArguments=[str(RUNTIME),'-I','-B',str(ROOT/'bridge.py')],
                  ProcessType='Background',RunAtLoad=True,KeepAlive=True,ThrottleInterval=20,
                  Umask=0o077,WorkingDirectory=str(ROOT))
    bridge.atomic(PLIST, plistlib.dumps(config))
    subprocess.run(['/bin/launchctl','bootstrap',f'gui/{os.getuid()}',str(PLIST)],check=True)
    print('Phone service registered separately from recorder')


def current_wifi():
    selected = bridge.interface()
    if not selected:
        raise SystemExit('Connect the Mac to a trusted private Wi-Fi network.')
    return selected[0]


def check_host(ip):
    """Use only the two endpoints already included in the signed Android app."""
    hosts = (ROOT / 'hosts.txt').read_text(encoding='ascii').splitlines()
    if f'https://{ip}:{bridge.TLS_PORT}' in hosts:
        return ip
    for endpoint in hosts:
        match = re.fullmatch(rf'https://([A-Za-z0-9-]+[.]local):{bridge.TLS_PORT}', endpoint)
        if not match:
            continue
        name = match[1]
        try:
            results = socket.getaddrinfo(name, bridge.TLS_PORT, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror:
            continue
        if {row[4][0] for row in results} == {ip}:
            return name
    raise SystemExit('Wi-Fi address changed. Check the original home Wi-Fi and Mac local name.')


def check(ip):
    """Compatibility test for the retired 1.0 endpoint. Never used by 1.1."""
    # Trust only the new local CA. Use the same hostname checks as a phone.
    host = check_host(ip)
    tls = ssl.create_default_context(cafile=str(ROOT/'strap-ca.pem'))
    for i in range(25):
        try:
            # macOS routes this Mac's own Wi-Fi address through lo0.
            secure = HTTPSConnection(host,bridge.TLS_PORT,context=tls,timeout=4,
                                     source_address=('127.0.0.1',0))
            try:
                secure.request('GET','/report?span=21600')
                res = secure.getresponse()
                if res.status != 401 or res.read():
                    raise RuntimeError('Expected rejection before pairing')
            finally:
                secure.close()
            return
        except ssl.SSLCertVerificationError:
            raise SystemExit('Cannot verify the Mac certificate. Check the home Wi-Fi and installation.')
        except OSError:
            time.sleep(1)
    raise RuntimeError('The Wi-Fi service is unavailable')


RELEASE = 'Strap-Lab-Pixel-1.2.zip'


def package(root):
    """Keep the distributor allowlist small. The code only appears on the Mac."""
    apk = (root / bridge.APK).read_bytes()
    with zipfile.ZipFile(io.BytesIO(apk)) as app:
        if 'assets/hosts.txt' not in app.namelist() or 'classes.dex' not in app.namelist():
            raise ValueError('Missing companion assets')
        if app.read('res/raw/strap_ca.pem') != (root / 'strap-ca.pem').read_bytes():
            raise ValueError('This installer was built for a different Mac')
        if any(n.endswith(('.p12','.key','.pass','.json','.sqlite')) for n in app.namelist()):
            raise ValueError('Private material in release')
    checksum = hashlib.sha256(apk).hexdigest()
    instructions = (
        'Strap Lab for Pixel 10  |  1.2\n\n'
        'Extract this archive in Files. Open Strap-Lab.apk and confirm installation.\n'
        'Keep Android security checks turned on. Use only a copy from your own Mac.\n'
        'Choose Update and keep your existing pairing. Do not uninstall.\n'
        'Only for a new pairing, tap Pair Mac and enter the code shown on the Mac.\n'
        'Tap Record, allow nearby devices and confirm your strap.\n'
        'Keep the Mac and Pixel on home Wi-Fi for automatic local sync.\n'
        'Use Pixel Address.command on the Mac if discovery is unavailable.\n'
        'The one-time code is never included in this package.\n')
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(bridge.APK, apk)
        z.writestr('Install.txt', instructions)
        z.writestr('SHA256.txt', checksum+'  '+bridge.APK+'\n')
    with zipfile.ZipFile(bundle) as z:
        assert z.testzip() is None and z.read(bridge.APK) == apk
    bridge.atomic(root / RELEASE, bundle.getvalue())
    return checksum


def issue():
    current_wifi()
    bridge.tls_context(ROOT)
    sha = package(ROOT)
    code = f'{secrets.randbelow(10**10):010d}'
    expires = int(time.time()) + 7200
    write_page(ROOT / bridge.PAIR_PAGE, code, expires, sha)
    bridge.Pairing(ROOT).issue(code, secrets.token_urlsafe(27), expires)
    subprocess.run(['/usr/bin/open',str(ROOT/bridge.PAIR_PAGE)],check=True)
    print('Private Pixel 10 setup opened. Expires',time.strftime('%H:%M %Z',time.localtime(expires)))


def pixel_address():
    print('On your Pixel 10, open Strap Lab and tap Pair Mac to see its Wi-Fi address.')
    value = input('Phone IPv4 address (or auto for discovery only) > ').strip()
    if value == 'auto':
        bridge.atomic(ROOT / outbound.ADDRESS, b'')
        print('Automatic discovery only.')
        return
    address = outbound.local_peer(value, bridge.interface())
    if not address:
        raise SystemExit('Use the private address shown in the app on this Wi-Fi.')
    bridge.atomic(ROOT / outbound.ADDRESS, address.encode('ascii'))
    print('Local fallback saved. Leave Strap Lab open on the phone and tap Pair Mac or Sync.')


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:] == ['install']:
        install()
    elif sys.argv[1:] == ['pair']:
        issue()
    elif sys.argv[1:] == ['address']:
        pixel_address()
    else:
        raise SystemExit('Specify install, pair or address.')
