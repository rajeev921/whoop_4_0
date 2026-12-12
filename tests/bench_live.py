"""Radio-free Python callback to browser DOM benchmark with a temporary archive."""
import asyncio
import math
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import archive
import continuous
import lab
import protocol
import strap_sim


class Device:
    def __init__(self):
        self.services = strap_sim.Services(True)
        self.callbacks = {}
        self.is_connected = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.is_connected = False

    async def start_notify(self, char, callback):
        self.callbacks[char.uuid] = callback

    async def read_gatt_char(self, char):
        return bytes([80])


async def run(folder, playwright):
    device = SimpleNamespace(address="synthetic-bench")
    pin = continuous.identity(device)
    db = archive.Archive(folder / "bench.sqlite", pin, pinned=True, compact=True)
    state = {"station": True}
    recorder = continuous.Recorder(db, pin, state, raw=False)
    options = dict(feed=recorder.feed) if hasattr(recorder, "feed") else {}
    server = lab.server(db.path, state, 0, "test", **options)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = Device()
    job = asyncio.create_task(recorder.session(lambda *a, **k: client, device))
    browser = await playwright.chromium.launch(channel="chrome", headless=True)
    try:
        page = await browser.new_page()
        page.on("pageerror", lambda e: print("Browser error", e))
        await page.goto(f"http://127.0.0.1:{server.server_port}/monitor#test")
        await page.locator('#primary:not(:empty)').wait_for()
        await page.evaluate("""() => {
            window.seen = {};
            const observe = () => {
                const reading = document.querySelector('#pulseNow');
                const count = reading ? Number(reading.textContent) - 60 :
                  Number(document.querySelector('#primary > small')?.textContent.match(/(\\d+) seconds with pulse/)?.[1]);
                if (count > 0 && count <= 15)
                    for (let i=1;i<=count;i++) window.seen[i] ??= performance.timeOrigin+performance.now();
            };
            new MutationObserver(observe).observe(document.body,{subtree:true,childList:true});
        }""")
        await asyncio.sleep(.2)
        starts = []
        for i in range(1, 16):
            starts.append(time.time() * 1000)
            client.callbacks[protocol.HR](None, bytes([0, 60 + i]))
            await asyncio.sleep(1.01)
        for _ in range(90):
            if await page.evaluate('Boolean(window.seen[15])'):
                break
            await asyncio.sleep(.1)
        seen = await page.evaluate("window.seen")
        delays = sorted(seen[str(i+1)] - t for i, t in enumerate(starts))
        print("Chrome", browser.version, "n", len(delays), "distinct updates", len(set(seen.values())),
              "ms median/p95/max", *(round(x, 2) for x in
              [statistics.median(delays), delays[math.ceil(.95*len(delays))-1], delays[-1]]))
        assert len(set(seen.values())) == 15 or not options
    finally:
        job.cancel()
        try:
            await job
        except asyncio.CancelledError:
            pass
        await browser.close()
        server.shutdown()
        server.server_close()
        db.close()


async def main():
    async with async_playwright() as playwright:
        with tempfile.TemporaryDirectory() as folder:
            await run(Path(folder), playwright)


if __name__ == "__main__":
    asyncio.run(main())
