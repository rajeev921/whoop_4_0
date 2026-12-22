"""Private, offline pairing instructions opened on the Mac only."""
from datetime import datetime
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo


VERSION = '1.40'
RELEASE = f'Strap-Lab-Pixel-{VERSION}.zip'


def write_page(path: Path, pin: str, expiry: float, sha256: str):
    """Atomically publish a mode-0600 HTML file. Never use as an HTTP response."""
    path = Path(path)
    if not re.fullmatch('[0-9]{10}', pin) or not re.fullmatch('[0-9A-Fa-f]{64}', sha256):
        raise ValueError('Invalid pairing code or APK checksum')
    expires = datetime.fromtimestamp(expiry, ZoneInfo('Europe/Berlin')).strftime('%d %b %Y · %H:%M:%S %Z')
    content = (_TEMPLATE
               .replace('{VERSION}', VERSION).replace('{RELEASE}', RELEASE)
               .replace('{PIN}', pin[:5] + ' ' + pin[5:])
               .replace('{EXPIRES}', expires).replace('{SHA256}', sha256))
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        private = Path(temp) / 'pair.html'
        private.write_text(content, encoding='utf-8')
        private.chmod(0o600)
        os.replace(private, path)


_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Strap Lab · Pixel 10</title>
<style>
*{box-sizing:border-box}body{margin:0;padding:5vh 4%;background:#eef4ef;color:#103832;font:16px/1.5 'Avenir Next',sans-serif}
main{max-width:870px;margin:auto}header{display:flex;align-items:center;justify-content:space-between;font-size:20px;font-weight:650}
small,footer,aside{font-size:14px;color:#49635e}h1{font-size:clamp(29px,4vw,42px);line-height:1.15;letter-spacing:-.04em;margin:28px 0 8px}
p{margin:0 0 12px}.intro{font-size:17px;margin-bottom:24px}
section{display:grid;grid-template-columns:1fr 1.16fr;align-items:center;background:white;border-radius:22px;border:1px solid #d6e0d9;overflow:hidden}
figure{margin:0;padding:24px 28px}figure h2{color:#176547}
article{padding:26px 28px;background:#113b38;color:white;align-self:stretch}
h2{font-size:18px;color:#a8f3ce;margin:0 0 6px}h2+ p{color:#e0ede6}h2:nth-of-type(2){margin-top:24px}
code{display:block;font:600 clamp(26px,4vw,38px) ui-monospace,monospace;letter-spacing:.025em;white-space:nowrap;margin-top:12px}
article small{color:#ffdc9b}aside{margin:20px 0}footer{border-top:1px solid #cad9d0;padding-top:12px}
samp{font-size:13px;overflow-wrap:anywhere;user-select:all}
@media(max-width:720px){section{grid-template-columns:1fr}figure{max-width:365px;margin:auto}article{padding:22px}header{font-size:17px}}
</style></head>
<body><main><header>Strap Lab <small>Private · Keep this page on your Mac</small></header>
<h1>Connect your Pixel 10</h1>
<p class="intro">Strap Lab {VERSION} · Use the same home Wi-Fi for pairing and local sync.</p>
<section><figure><h2>1 &nbsp; Install on the Pixel</h2>
<p>In Files, extract <b>{RELEASE}</b>. Open <b>Strap-Lab.apk</b> and confirm installation. Choose Update if already installed.</p>
<p>Use only the package from your Mac. Keep Android security checks on.</p></figure>
<article><h2>2 &nbsp; Open Strap Lab on the Pixel</h2>
<p>Tap <b>Pair Mac</b>, enter these ten digits and tap <b>Pair</b>. Keep the code private.</p>
<code>{PIN}</code><small>Expires {EXPIRES}</small></article></section>
<aside><b>Look for Mac connected</b> · Tap Record and confirm your strap to record on the Pixel.
If the phone still shows Waiting, use <b>Pixel Address.command</b> on the Mac and enter the Wi-Fi address shown in Pair Mac.</aside>
<footer>Signed APK · SHA-256<br><samp>{SHA256}</samp></footer>
</main></body></html>"""
