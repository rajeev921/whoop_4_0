"""Build the Android viewer with the public trust anchor for this Mac."""
from pathlib import Path
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bridge
import shell
import android_project


def run(*cmd, quiet=False):
    return subprocess.run([str(s) for s in cmd], check=True,
                          capture_output=quiet)


def make_material(dest, host, ip):
    if not re.fullmatch(r'[A-Za-z0-9-]+\.local',host):
        raise ValueError('Unexpected Mac hostname')
    ipaddress.IPv4Address(ip)
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    openssl = shutil.which('openssl')
    if not openssl:
        raise RuntimeError('OpenSSL 3 required')
    spec = dest / 'hosts.txt'
    if (dest / 'strap-ca.pem').exists():
        for name in ('server.pem', 'server.key', 'signing.p12', 'signing.pass', 'hosts.txt'):
            if not (dest / name).is_file():
                raise RuntimeError('Incomplete existing service. Preserve existing keys.')
        return
    if any((dest / k).exists() for k in ('server.key', 'server.pem', 'signing.p12', 'signing.pass')):
        raise RuntimeError('Existing keys present')
    with tempfile.TemporaryDirectory(dir=dest) as folder:
        work = Path(folder)
        ca = work / 'strap-ca.pem'
        key = work / 'temporary-ca.key'
        run(openssl, 'req', '-new', '-x509', '-newkey', 'ec', '-pkeyopt',
            'ec_paramgen_curve:prime256v1', '-nodes', '-days', '3650',
            '-keyout', key, '-out', ca, '-subj', '/CN=Strap Lab local pairing',
            '-addext','basicConstraints=critical,CA:TRUE,pathlen:0',
            '-addext','keyUsage=critical,keyCertSign,cRLSign', quiet=True)
        run(openssl, 'req', '-new', '-newkey', 'ec', '-pkeyopt',
            'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', work/'server.key',
            '-out', work/'req.csr', '-subj', '/CN=Strap Lab local report', quiet=True)
        ext = ('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
               'extendedKeyUsage=serverAuth\n'
               f'subjectAltName=DNS:{host},IP:{ip}\n')
        (work/'extensions').write_text(ext)
        run(openssl,'x509','-req','-in',work/'req.csr','-CA',ca,'-CAkey',key,
            '-days','1095','-sha256','-CAcreateserial','-extfile',work/'extensions',
            '-out',work/'server.pem', quiet=True)
        run(openssl,'verify','-CAfile',ca,'-verify_hostname',host,work/'server.pem',quiet=True)
        run(openssl,'verify','-CAfile',ca,'-verify_ip',ip,work/'server.pem',quiet=True)
        pw = work/'signing.pass'
        pw.write_text(secrets.token_hex(30)+'\n')
        run('keytool','-genkeypair','-alias','strap','-keyalg','RSA','-keysize','3072',
            '-validity','9200','-storetype','PKCS12','-keystore',work/'signing.p12',
            '-storepass:file',pw,'-dname','CN=Strap Lab Private Android',quiet=True)
        for file in ('strap-ca.pem','server.pem','server.key','signing.p12','signing.pass'):
            (work/file).replace(dest/file)
        bridge.atomic(spec, ''.join(f'https://{h}:{bridge.TLS_PORT}\n' for h in (ip, host)).encode())


def check_report_build(manifest, source):
    """Keep the paired report on the same release as the Android installer."""
    version = ElementTree.parse(manifest).getroot().get(
        '{http://schemas.android.com/apk/res/android}versionCode')
    reported = re.findall(r'\bstatic final int REPORT_BUILD = ([0-9]+);', source)
    if reported != [version] or 'new JSONArray().put(REPORT_BUILD)' not in source:
        raise ValueError('Pixel comparison build differs from the Android manifest')


def build(sdk, dest):
    tools = next((sdk/'build-tools').glob('*/aapt2')).parent
    android = HERE / 'android'
    check_report_build(android/'AndroidManifest.xml',
                       (android/'src/local/straplab/phone/PixelStore.java').read_text())
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        res, assets = work/'res', work/'assets'
        shutil.copytree(android/'res', res)
        for d in (assets,res/'raw'):
            d.mkdir()
        shutil.copyfile(dest/'strap-ca.pem',res/'raw/strap_ca.pem')
        # Only the certificate's DNS identity is needed with outbound dialing.
        names = [s for s in (dest/'hosts.txt').read_text('ascii').splitlines()
                 if re.fullmatch(r'https://[a-zA-Z0-9-]+[.]local:[0-9]+',s)]
        if len(names) != 1:
            raise RuntimeError('Expected one certified Mac name')
        (assets/'hosts.txt').write_text(names[0]+'\n', encoding='ascii')
        since = float((dest.parent/'collection-start').read_text())
        if not 1577836800 <= since < 1e10:
            raise RuntimeError('Invalid collection boundary')
        (assets/'cutoff.txt').write_text(str(math.ceil(since * 1000)), encoding='ascii')
        (assets/'index.html').write_text(shell.page(),encoding='utf-8')
        shutil.copyfile(HERE.parent/'NOTICE.md', assets/'NOTICE.md')
        unsigned = android_project.assemble(android, work, sdk)
        run(tools/'zipalign','4',unsigned,work/'aligned.apk')
        apk = work/bridge.APK
        run(tools/'apksigner','sign','--ks',dest/'signing.p12','--ks-key-alias','strap',
            '--ks-pass','file:'+str(dest/'signing.pass'),'--out',apk,work/'aligned.apk')
        run(tools/'apksigner','verify','--verbose',apk)
        run(tools/'zipalign','-c','4',apk)
        if b'application-debuggable' in run(tools/'aapt2','dump','badging',apk,quiet=True).stdout:
            raise RuntimeError('Refusing a debuggable release')
        with zipfile.ZipFile(apk) as z:
            names = set(z.namelist())
            required = {'classes.dex','AndroidManifest.xml','assets/index.html','assets/NOTICE.md',
                        'assets/hosts.txt','assets/cutoff.txt','res/raw/strap_ca.pem'}
            if required - names:
                raise RuntimeError('Missing app assets ' + ', '.join(sorted(required - names)))
            if z.read('res/raw/strap_ca.pem') != (dest/'strap-ca.pem').read_bytes():
                raise RuntimeError('Incorrect trust anchor')
            if any(name.endswith(('.p12','.pass','.key','.sqlite','.json')) for name in names):
                raise RuntimeError('Unexpected private material')
        bridge.atomic(dest/bridge.APK, apk.read_bytes())
        print('Signed, aligned, public assets checked, APK bytes', apk.stat().st_size)


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv) != 2:
        raise SystemExit('Supply the Android 36 SDK directory')
    address = bridge.interface()
    if not address:
        raise SystemExit('Join the private home Wi-Fi first')
    hostname = subprocess.check_output(['/usr/sbin/scutil','--get','LocalHostName'],text=True).strip()
    make_material(bridge.HOME, hostname+'.local',address[0])
    build(Path(sys.argv[1]), bridge.HOME)
