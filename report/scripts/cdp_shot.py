"""Знімок сторінки через Chrome DevTools Protocol з РЕАЛЬНИМ очікуванням.

Для сторінок із нескінченним потоком (SSE на вкладці «Логи») `--virtual-time-budget` не працює:
віртуальний час чекає завершення мережевих запитів, а потік не завершується ніколи.
    python report/scripts/cdp_shot.py <url> <out.png> [wait_sec] [width] [height]
"""
import asyncio, base64, json, subprocess, sys, tempfile, time, urllib.request

import websockets


async def main(url: str, out: str, wait: float, w: int, h: int) -> None:
    port = 9333
    prof = tempfile.mkdtemp()
    chrome = subprocess.Popen(
        ["google-chrome", "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
         f"--user-data-dir={prof}", f"--remote-debugging-port={port}", f"--window-size={w},{h}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                ws_url = next(t["webSocketDebuggerUrl"] for t in tabs if t.get("type") == "page")
                break
            except Exception:
                time.sleep(0.2)
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            n = 0

            async def call(method, **params):
                nonlocal n
                n += 1
                await ws.send(json.dumps({"id": n, "method": method, "params": params}))
                while True:
                    msg = json.loads(await ws.recv())
                    if msg.get("id") == n:
                        return msg.get("result", {})

            await call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
            await call("Page.navigate", url=url)
            await asyncio.sleep(wait)
            shot = await call("Page.captureScreenshot", format="png")
            with open(out, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
    finally:
        chrome.terminate()
        chrome.wait(10)


if __name__ == "__main__":
    a = sys.argv[1:]
    asyncio.run(main(a[0], a[1], float(a[2]) if len(a) > 2 else 8, int(a[3]) if len(a) > 3 else 1440,
                     int(a[4]) if len(a) > 4 else 1100))
