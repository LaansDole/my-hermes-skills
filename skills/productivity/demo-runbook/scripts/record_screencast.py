#!/usr/bin/env python3
"""Record a sandbox Chrome page as timestamped JPEG frames (CDP Page.startScreencast).

Usage: python3 record_screencast.py <frames_dir> <stop_file> [--port 9333]

Writes into <frames_dir>, until <stop_file> exists:
  NNNNNN.jpg   screencast frames
  times.txt    "<file> <epoch s> <viewport css width> <page url>" per frame; the URL follows full
               navigations and SPA pushState/replaceState, so caption_video.py paints the live address bar
  pointer.txt  "<epoch s> move|down <css x> <css y>" per real mouse event in the top frame, so
               caption_video.py paints the pointer (headless Chrome renders neither cursor nor browser UI)
Chrome only sends frames when the screen changes, so the timestamps (not a fixed frame rate) carry
the timing; caption_video.py rebuilds real durations.
"""
import argparse
import base64
import json
import os
import time
import urllib.request

import websocket  # pip install websocket-client

# Reports real mouse events (cdp.py click/clickel) through a CDP binding; installed by this
# recorder's session only, so it never exists outside a recording.
POINTER_JS = ("(()=>{if(window!==top||window.__demoPtrOn)return;window.__demoPtrOn=1;"
              "const s=k=>e=>{try{__demoPointer(k+' '+e.clientX+' '+e.clientY)}catch(_){}};"
              "addEventListener('mousemove',s('move'),true);addEventListener('mousedown',s('down'),true)})()")


def page_target(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as r:
        pages = [t for t in json.loads(r.read()) if t.get("type") == "page"]
    if not pages:
        raise SystemExit(f"no page target on :{port}")
    return pages[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frames_dir")
    ap.add_argument("stop_file")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CDP_PORT", "9333")))
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--max-width", type=int, default=1600)
    ap.add_argument("--max-height", type=int, default=1000)
    a = ap.parse_args()

    os.makedirs(a.frames_dir, exist_ok=True)
    page = page_target(a.port)
    url, main_frame = page.get("url", ""), page["id"]  # top-level frame id == target id
    ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=2, suppress_origin=True)
    calls = [("Page.enable", {}), ("Runtime.enable", {}), ("Runtime.addBinding", {"name": "__demoPointer"}),
             ("Page.addScriptToEvaluateOnNewDocument", {"source": POINTER_JS}),
             ("Runtime.evaluate", {"expression": POINTER_JS}),
             ("Page.startScreencast", {"format": "jpeg", "quality": a.quality, "maxWidth": a.max_width,
                                       "maxHeight": a.max_height, "everyNthFrame": 1})]
    for msg_id, (method, params) in enumerate(calls, 1):
        ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))
    n = 0
    with open(os.path.join(a.frames_dir, "times.txt"), "w") as times, \
            open(os.path.join(a.frames_dir, "pointer.txt"), "w") as pointer:
        while not os.path.exists(a.stop_file):
            try:
                m = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            meth, p = m.get("method"), m.get("params", {})
            if meth == "Page.frameNavigated" and not p["frame"].get("parentId"):
                url = p["frame"]["url"] + p["frame"].get("urlFragment", "")  # CDP splits off '#...'
            elif meth == "Page.navigatedWithinDocument" and p.get("frameId") == main_frame:
                url = p["url"]
            elif meth == "Runtime.bindingCalled" and p.get("name") == "__demoPointer":
                pointer.write(f"{time.time():.3f} {p['payload']}\n")
                pointer.flush()
            elif meth == "Page.screencastFrame":
                name = f"{n:06d}.jpg"
                with open(os.path.join(a.frames_dir, name), "wb") as f:
                    f.write(base64.b64decode(p["data"]))
                times.write(f"{name} {time.time():.3f} {p['metadata']['deviceWidth']:g} {url}\n")
                times.flush()
                n += 1
                ws.send(json.dumps({"id": len(calls) + n, "method": "Page.screencastFrameAck",
                                    "params": {"sessionId": p["sessionId"]}}))
    ws.send(json.dumps({"id": len(calls) + n + 1, "method": "Page.stopScreencast"}))
    print(f"frames={n}")


if __name__ == "__main__":
    main()
