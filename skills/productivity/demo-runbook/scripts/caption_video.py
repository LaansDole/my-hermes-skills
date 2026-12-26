#!/usr/bin/env python3
"""Burn step captions, the mouse pointer and a browser address bar into screencast frames; encode the MP4.

Usage: python3 caption_video.py <frames_dir> <captions.json> <out_dir> [--width 1280] [--crf 27]

<frames_dir> comes from record_screencast.py (JPEGs, times.txt with the URL per frame, pointer.txt).
<captions.json> (see templates/captions.example.json) lists captions keyed to WALL-CLOCK times of the
recording ("HH:MM:SS" or "HH:MM:SS.f" on "date"), so each caption shows what is on screen at that moment.
Every frame gets an address bar with the live URL on top and the pointer where the last real mouse
event put it (gliding into each new position, a ring on each press). Idle gaps between frames are
capped at "max_gap" seconds; nothing else is cut.

Outputs in <out_dir>: <video>.mp4, chapters.json ([{title, t}]) and steps.json
([{t, label, line1, list}] for captions that carry a "list" entry), both in VIDEO seconds,
which build_demo_page.py turns into the clickable step list.
"""
import argparse
import bisect
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

FONT_CANDIDATES = [
    ("/System/Library/Fonts/HelveticaNeue.ttc", 1, 0),          # macOS: bold face index 1, regular 0
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0, None),
]
BAR_H = 56        # address bar height (px)
GLIDE = 0.35      # s the painted pointer takes to travel into each new position
GLIDE_STEPS = 6   # sub-frames per glide
RING = 0.6        # s a press ring stays on screen


def parse_wall(date: str, hms: str) -> float:
    """Epoch seconds for 'HH:MM:SS' or 'HH:MM:SS.f' on date (local time, like times.txt)."""
    fmt = "%Y-%m-%d %H:%M:%S.%f" if "." in hms else "%Y-%m-%d %H:%M:%S"
    return datetime.datetime.strptime(f"{date} {hms}", fmt).timestamp()


def load_spec(path: str) -> dict:
    with open(path) as f:
        spec = json.load(f)
    for cap in spec["captions"]:
        cap["_t"] = parse_wall(spec["date"], cap["at"])
    spec["captions"].sort(key=lambda c: c["_t"])
    return spec


def caption_at(captions: list, t: float):
    """The last caption whose time is <= t (None before the first)."""
    cur = None
    for cap in captions:
        if cap["_t"] <= t:
            cur = cap
        else:
            break
    return cur


def read_times(frames_dir: str) -> list:
    """[(file, epoch s, viewport css width, url)]; refuses recordings without a URL per frame."""
    rows = []
    with open(os.path.join(frames_dir, "times.txt")) as f:
        for line in f:
            if line.strip():
                parts = line.rstrip("\n").split(" ", 3)
                if len(parts) < 4:
                    sys.exit("times.txt has no URL per frame: re-record with this skill's record_screencast.py")
                rows.append((parts[0], float(parts[1]), float(parts[2]), parts[3]))
    return rows


def read_pointer(frames_dir: str) -> list:
    """[(epoch s, 'move'|'down', css x, css y)] from record_screencast.py."""
    path = os.path.join(frames_dir, "pointer.txt")
    if not os.path.exists(path):
        sys.exit("pointer.txt missing: re-record with this skill's record_screencast.py")
    with open(path) as f:
        return [(float(t), k, float(x), float(y)) for t, k, x, y in (ln.split() for ln in f if ln.strip())]


def pointer_breaks(events: list) -> list:
    """Wall times where the painted pointer changes: glide steps, events, press-ring ends."""
    pts = set()
    for t, kind, _, _ in events:
        pts.update(t - GLIDE * k / GLIDE_STEPS for k in range(GLIDE_STEPS + 1))
        if kind == "down":
            pts.add(t + RING)
    return sorted(pts)


def pointer_at(events: list, t: float, home: tuple) -> tuple:
    """(css x, css y, ring) at wall time t; starts at `home` until the first mouse event."""
    x, y = home
    last_down = nxt = None
    for te, kind, ex, ey in events:
        if te > t:
            nxt = (te, ex, ey)
            break
        x, y = ex, ey
        if kind == "down":
            last_down = te
    if nxt and nxt[0] - t < GLIDE:
        f = 1 - (nxt[0] - t) / GLIDE
        f = f * f * (3 - 2 * f)  # ease in-out
        x, y = x + (nxt[1] - x) * f, y + (nxt[2] - y) * f
    return x, y, last_down is not None and t < last_down + RING  # same sum as the break, so the ring ends exactly there


def fit(parts: list, total: float) -> list:
    """Shorten the longest parts first until they sum to `total`: glides and press rings keep their real length."""
    if total >= sum(parts):
        return [p * total / sum(parts) for p in parts]
    left = total
    for i, p in enumerate(sorted(parts)):
        level = left / (len(parts) - i)
        if p > level:
            return [min(q, level) for q in parts]
        left -= p
    return parts


def plan(rows: list, spec: dict, breaks: list = ()) -> tuple:
    """Return (entries, chapters, steps).

    entries: [(row_or_card, duration, wall_time_or_None)] in video order; a frame is split at the
    pointer `breaks` inside its real interval so the pointer can move over a static screen.
    chapters/steps carry VIDEO seconds. Intro/outro cards are optional.
    """
    max_gap = float(spec.get("max_gap", 4))
    intro_s = float(spec.get("intro", {}).get("seconds", 6)) if spec.get("intro") else 0.0
    outro_s = float(spec.get("outro", {}).get("seconds", 7)) if spec.get("outro") else 0.0
    entries = []
    if intro_s:
        entries.append(("__intro__", intro_s, None))
    for i, row in enumerate(rows):
        t = row[1]
        gap = max((rows[i + 1][1] if i + 1 < len(rows) else t + 1.5) - t, 1e-3)
        dur = min(max(gap, 0.04), max_gap)
        edges = [t, *breaks[bisect.bisect_right(breaks, t):bisect.bisect_left(breaks, t + gap)], t + gap]
        parts = fit([b - a for a, b in zip(edges, edges[1:])], dur)
        entries.extend((row, part, a) for part, a in zip(parts, edges))
    if outro_s:
        entries.append(("__outro__", outro_s, None))

    chapters = [{"title": spec["intro"].get("chapter", "Intro"), "t": 0.0}] if intro_s else []
    steps, seen_caps = [], set()
    vt = 0.0
    for _, dur, wall in entries:
        if wall is not None:
            cap = caption_at(spec["captions"], wall)
            if cap is not None and id(cap) not in seen_caps:
                seen_caps.add(id(cap))
                if cap.get("chapter"):
                    chapters.append({"title": cap["chapter"], "t": round(vt, 1)})
                if cap.get("list"):
                    steps.append({"t": round(vt, 1), "list": cap["list"], "label": cap.get("label", ""),
                                  "chapter": cap.get("chapter")})
        vt += dur
    return entries, chapters, steps


def _fonts():
    from PIL import ImageFont
    for path, bold, regular in FONT_CANDIDATES:
        if os.path.exists(path):
            def f(size, b=True, path=path, bold=bold, regular=regular):
                idx = bold if b else (regular if regular is not None else bold)
                return ImageFont.truetype(path, size, index=idx)
            return f
    return lambda size, b=True: ImageFont.load_default()


def draw_caption(img, cap, font):
    from PIL import Image, ImageDraw
    if cap is None:
        return img
    label, line1, line2 = cap.get("label", ""), cap.get("line1", ""), cap.get("line2", "")
    img = img.convert("RGBA")
    w, h = img.size
    bar_h = 118 if line2 else 84
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rectangle([0, h - bar_h, w, h], fill=(15, 15, 20, 215))
    d.rectangle([0, h - bar_h, 10, h], fill=(66, 133, 244, 255))
    d.text((34, h - bar_h + 14), label.upper(), font=font(22), fill=(140, 180, 255, 255))
    d.text((34, h - bar_h + 42), line1, font=font(34), fill=(255, 255, 255, 255))
    if line2:
        d.text((34, h - bar_h + 84), line2, font=font(24, False), fill=(205, 205, 210, 255))
    return Image.alpha_composite(img, overlay).convert("RGB")


def draw_card(title, lines, size, font):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (17, 17, 22))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 14, size[1]], fill=(66, 133, 244))
    d.text((90, int(size[1] * 0.27)), title, font=font(64), fill=(255, 255, 255))
    y = int(size[1] * 0.27) + 110
    for ln in lines:
        d.text((90, y), ln, font=font(30, False), fill=(210, 210, 215))
        y += 50
    return img


def draw_pointer(img, x, y, ring):
    """Arrow pointer with its tip at (x, y) frame px; a blue ring under it right after a press."""
    from PIL import Image, ImageDraw
    s = max(img.width / 1600, 0.6) * 1.6
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    if ring:
        r = 20 * s
        d.ellipse((x - r, y - r, x + r, y + r), fill=(66, 133, 244, 80), outline=(66, 133, 244, 255), width=3)
    arrow = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]
    d.polygon([(x + px * s, y + py * s) for px, py in arrow], fill=(20, 20, 20, 255), outline=(255, 255, 255, 255),
              width=2)
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def add_url_bar(img, url, font):
    """Chrome-like address bar above the frame showing `url` (headless Chrome has no browser UI)."""
    from PIL import Image, ImageDraw
    w = img.width
    out = Image.new("RGB", (w, img.height + BAR_H), (255, 255, 255))
    out.paste(img, (0, BAR_H))
    d = ImageDraw.Draw(out)
    d.rectangle((0, 0, w, BAR_H), fill=(222, 225, 230))
    for i, col in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):  # window dots
        d.ellipse((16 + i * 22, BAR_H // 2 - 6, 28 + i * 22, BAR_H // 2 + 6), fill=col)
    x0, x1, y0, y1 = 96, w - 16, 10, BAR_H - 10
    d.rounded_rectangle((x0, y0, x1, y1), radius=(y1 - y0) // 2, fill=(255, 255, 255))
    tx, ty = x0 + 16, BAR_H // 2
    if url.startswith("https://"):  # padlock
        d.rounded_rectangle((tx, ty - 2, tx + 12, ty + 8), radius=2, fill=(95, 99, 104))
        d.arc((tx + 2, ty - 9, tx + 10, ty + 3), 180, 360, fill=(95, 99, 104), width=2)
        tx += 26
    text = re.sub(r"^https?://", "", url or "about:blank")
    if d.textlength(text, font=font) > x1 - 16 - tx:
        while text and d.textlength(text + "...", font=font) > x1 - 16 - tx:
            text = text[:-1]
        text += "..."
    host, _, rest = text.partition("/")
    d.text((tx, ty), host, font=font, fill=(32, 33, 36), anchor="lm")
    if rest:
        d.text((tx + d.textlength(host, font=font), ty), "/" + rest, font=font, fill=(95, 99, 104), anchor="lm")
    d.line((0, BAR_H - 1, w, BAR_H - 1), fill=(200, 203, 208))
    return out


def render(frames_dir, spec, out_dir, width=1280, crf=27):
    from PIL import Image
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found")
    rows = read_times(frames_dir)
    events = read_pointer(frames_dir)
    entries, chapters, steps = plan(rows, spec, pointer_breaks(events))
    font = _fonts()
    url_font = font(20, False)
    work = os.path.join(out_dir, "frames")
    os.makedirs(work, exist_ok=True)
    fw, fh = Image.open(os.path.join(frames_dir, rows[0][0])).size
    home = (rows[0][2] / 2, fh * rows[0][2] / fw / 2)  # viewport centre until the first mouse event
    files = []
    for n, (src, dur, wall) in enumerate(entries):
        out = os.path.join(work, f"{n:06d}.jpg")
        if src in ("__intro__", "__outro__"):
            card = spec["intro" if src == "__intro__" else "outro"]
            draw_card(card["title"], card.get("lines", []), (fw, fh + BAR_H), font).save(out, quality=90)
        else:
            name, _, css_w, url = src
            img = draw_caption(Image.open(os.path.join(frames_dir, name)), caption_at(spec["captions"], wall), font)
            k = img.width / css_w
            x, y, ring = pointer_at(events, wall, home)
            add_url_bar(draw_pointer(img, x * k, y * k, ring), url, url_font).save(out, quality=85)
        files.append((out, dur))
    lst = os.path.join(out_dir, "concat.txt")
    with open(lst, "w") as f:
        for path, dur in files:
            f.write(f"file '{os.path.abspath(path)}'\nduration {dur:.3f}\n")
        f.write(f"file '{os.path.abspath(files[-1][0])}'\n")
    mp4 = os.path.join(out_dir, spec.get("video", "demo.mp4"))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
                    "-vf", f"fps=25,scale={width}:-2,format=yuv420p", "-c:v", "libx264", "-crf", str(crf),
                    "-preset", "slow", "-movflags", "+faststart", "-an", mp4], check=True)
    json.dump(chapters, open(os.path.join(out_dir, "chapters.json"), "w"), indent=1)
    json.dump(steps, open(os.path.join(out_dir, "steps.json"), "w"), indent=1)
    total = sum(d for _, d in files)
    print(f"wrote {mp4} ({total:.1f} s), {len(chapters)} chapters, {len(steps)} list steps")
    return mp4


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frames_dir")
    ap.add_argument("captions")
    ap.add_argument("out_dir")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--crf", type=int, default=27)
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    render(os.path.abspath(a.frames_dir), load_spec(a.captions), os.path.abspath(a.out_dir), a.width, a.crf)


if __name__ == "__main__":
    main()
