"""Preview renderer: crop/pan each shot into the Shorts canvas and burn styled subtitles.

Text is drawn with Pillow (this ffmpeg build has no libass/drawtext), frames
are piped to ffmpeg for encoding. Nothing here decides timing or framing; it
only draws what plan.json and lines.json say.

All text sizes in style.json are GLYPH HEIGHTS in px on the 1080-wide canvas
(the ink height of a Hangul syllable), measured from the channel's Shorts.
The font size is derived per font, so swapping the font keeps the look.
"""
from __future__ import annotations

import glob
import math
import re
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from framing import crop_x_at
from subs import display_word

# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------

_font_cache: dict = {}
_ratio_cache: dict = {}


def find_font(entries: list) -> tuple[str, int]:
    """First existing font wins. Entry: "path", "path#index" or a glob pattern ("*" allowed)."""
    for entry in entries:
        path, _, idx = str(entry).partition("#")
        path = str(Path(path).expanduser())
        hits = sorted(glob.glob(path)) if "*" in path else ([path] if Path(path).is_file() else [])
        if not hits:
            continue
        if idx:
            return hits[0], int(idx)
        if hits[0].lower().endswith(".ttc"):
            for i in (16, 14, 6, 4, 0):  # prefer the heaviest face in a collection
                try:
                    f = ImageFont.truetype(hits[0], 40, index=i)
                    if any(k in f.getname()[1] for k in ("Heavy", "ExtraBold", "Bold", "Black")) or i == 0:
                        return hits[0], i
                except Exception:
                    continue
        return hits[0], 0
    raise FileNotFoundError(f"none of the fonts exist: {entries}")


def font(spec: tuple[str, int], size: int) -> ImageFont.FreeTypeFont:
    key = (spec, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(spec[0], size, index=spec[1])
    return _font_cache[key]


def glyph_ratio(spec: tuple[str, int]) -> float:
    """Ink height of a Hangul syllable block divided by the font size."""
    if spec not in _ratio_cache:
        f = font(spec, 200)
        img = Image.new("L", (1400, 420), 0)
        ImageDraw.Draw(img).text((40, 210), "말을하면할수록", font=f, fill=255, anchor="lm")
        ys = np.where(np.array(img).sum(axis=1) > 0)[0]
        _ratio_cache[spec] = (ys[-1] - ys[0] + 1) / 200 if len(ys) else 0.9
    return _ratio_cache[spec]


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------------------
# Text engine
# ---------------------------------------------------------------------------
# A block is a list of lines; a line is a list of segments:
#   {"text", "color", "glyph_h", "font": (path, index), "glue": bool}
# glue=True means "no word gap before this segment" (keyword + particle).

def draw_block(lines: list[list[dict]], *, outline: int = 0, outline_color: str = "#000000",
               shadow: tuple[int, int] = (0, 0), slant_deg: float = 0.0, scale_x: float = 1.0,
               space_ratio: float = 0.306, line_gap_px: float = 24, char_gap_ratio: float = 0.0,
               max_width: int | None = None) -> Image.Image:
    """Render to a tight RGBA image. Segments of one line share a baseline."""
    laid = []
    for segs in lines:
        x = 0.0
        base_h = max(s["glyph_h"] for s in segs)
        items = []
        for k, s in enumerate(segs):
            f = font(s["font"], max(8, int(round(s["glyph_h"] / glyph_ratio(s["font"])))))
            if k and not s.get("glue"):
                x += space_ratio * min(base_h, max(s["glyph_h"], segs[k - 1]["glyph_h"])) / max(scale_x, 1e-3)
            extra = char_gap_ratio * s["glyph_h"]
            w = f.getlength(s["text"]) + extra * max(0, len(s["text"]) - 1)
            items.append((s, f, x, w, extra))
            x += w
        laid.append((items, x, base_h))
    pad = outline + max(abs(shadow[0]), abs(shadow[1])) + 8
    width = int(max(w for _i, w, _h in laid) + 2 * pad)
    heights = [h for _i, _w, h in laid]
    asc = [int(h * 1.12) for h in heights]  # room above the baseline
    desc = [int(h * 0.14) for h in heights]
    total_h = int(sum(a + d for a, d in zip(asc, desc)) + line_gap_px * (len(laid) - 1) + 2 * pad)
    stroke_layer = Image.new("L", (width, total_h), 0)
    fill_layer = Image.new("RGBA", (width, total_h), (0, 0, 0, 0))
    ds, df = ImageDraw.Draw(stroke_layer), ImageDraw.Draw(fill_layer)
    y = pad
    for (items, w, _h), a, d_ in zip(laid, asc, desc):
        x0 = (width - w) / 2
        baseline = y + a
        for s, f, x, _w, extra in items:
            if extra:
                cx = x0 + x
                for ch in s["text"]:
                    ds.text((cx, baseline), ch, font=f, fill=255, anchor="ls", stroke_width=outline, stroke_fill=255)
                    df.text((cx, baseline), ch, font=f, fill=_rgb(s["color"]) + (255,), anchor="ls")
                    cx += f.getlength(ch) + extra
            else:
                ds.text((x0 + x, baseline), s["text"], font=f, fill=255, anchor="ls",
                        stroke_width=outline, stroke_fill=255)
                df.text((x0 + x, baseline), s["text"], font=f, fill=_rgb(s["color"]) + (255,), anchor="ls")
        y += a + d_ + line_gap_px
    img = Image.new("RGBA", (width, total_h), (0, 0, 0, 0))
    black = Image.new("RGBA", (width, total_h), _rgb(outline_color) + (255,))
    if shadow != (0, 0) and (outline or True):
        sh = Image.new("L", (width, total_h), 0)
        sh.paste(stroke_layer, (int(shadow[0]), int(shadow[1])))
        img.paste(black, (0, 0), sh)
    if outline:
        img.paste(black, (0, 0), stroke_layer)
    img = Image.alpha_composite(img, fill_layer)
    if abs(scale_x - 1.0) > 1e-3:
        img = img.resize((max(1, int(round(img.width * scale_x))), img.height), Image.LANCZOS)
    if abs(slant_deg) > 0.05:  # lean the top to the right
        t = math.tan(math.radians(slant_deg))
        extra = int(abs(t) * img.height) + 2
        img = img.transform((img.width + extra, img.height), Image.AFFINE,
                            (1, t, -t * img.height, 0, 1, 0), resample=Image.BICUBIC)
    bbox = img.getbbox()
    if bbox:
        img = img.crop(bbox)
    if max_width and img.width > max_width:
        r = max_width / img.width
        img = img.resize((max_width, max(1, int(round(img.height * r)))), Image.LANCZOS)
    return img


# ---------------------------------------------------------------------------
# Subtitles
# ---------------------------------------------------------------------------

def chunk_image(chunk: dict, words: list[dict], style: dict, fonts: dict, max_width: int) -> Image.Image | None:
    sub = style["subtitle"]
    dropped = set(chunk.get("dropped", []))
    emph = {int(e["word"]): e for e in chunk.get("emphasis", [])}
    is_emph = bool(emph)
    reg, em = sub["regular"], sub["emphasis"]
    lines = []
    for ids in chunk["line_words"]:
        segs = []
        for i in ids:
            if i in dropped:
                continue
            text = display_word(words[i]["w"])
            if is_emph:
                rest_h = em["rest_glyph_height"]
                if i in emph:
                    n = max(1, min(len(text), int(emph[i].get("chars") or len(text))))
                    key_h = rest_h * float(emph[i].get("scale") or em["keyword_scale"])
                    segs.append({"text": text[:n], "color": em["keyword_color"], "glyph_h": key_h,
                                 "font": fonts["emphasis"]})
                    if text[n:]:
                        segs.append({"text": text[n:], "color": em["rest_color"], "glyph_h": rest_h,
                                     "font": fonts["emphasis"], "glue": True})
                else:
                    segs.append({"text": text, "color": em["rest_color"], "glyph_h": rest_h,
                                 "font": fonts["emphasis"]})
            else:
                colour = reg["colors"]["dialogue" if chunk.get("role") == "dialogue" else "narration"]
                segs.append({"text": text, "color": colour, "glyph_h": reg["glyph_height"], "font": fonts["subtitle"]})
        if segs:
            lines.append(segs)
    if not lines:
        return None
    if chunk.get("suffix"):
        lines[-1][-1] = dict(lines[-1][-1], text=lines[-1][-1]["text"] + chunk["suffix"])
    st = em if is_emph else reg
    return draw_block(lines, outline=st["outline"], shadow=tuple(st["shadow"]), slant_deg=st["slant_deg"],
                      scale_x=st.get("scale_x", 1.0), space_ratio=sub["word_gap_ratio"],
                      char_gap_ratio=st.get("char_gap_ratio", 0.0),
                      line_gap_px=sub["line_gap_px"], max_width=max_width)


def subtitle_layers(chunks: list[dict], words: list[dict], style: dict) -> list[dict]:
    """Pre-render every subtitle; returns [{start, end, rgba, x, y, bbox}] in canvas coordinates."""
    wx, wy, ww, wh = style["window"]
    lay = style["layouts"][style["layout"]]
    fonts = {"subtitle": find_font(style["fonts"]["subtitle"]), "emphasis": find_font(style["fonts"]["emphasis"])}
    max_w = int(ww * style["subtitle"]["max_width_ratio"])
    layers = []
    for ch in chunks:
        img = chunk_image(ch, words, style, fonts, max_w)
        if img is None:
            continue
        n_lines = len([ln for ln in ch["line_words"] if any(i not in set(ch.get("dropped", [])) for i in ln)])
        if ch.get("emphasis"):
            centre = style["subtitle"]["emphasis"]["center_y"] if n_lines == 1 else lay.get("subtitle_center_y_two_line", 0.83)
        else:
            centre = lay["subtitle_center_y"] if n_lines == 1 else lay.get("subtitle_center_y_two_line", lay["subtitle_center_y"])
        if style["layout"] == "full":
            centre = lay["subtitle_center_y"]
        x = wx + (ww - img.width) // 2
        y = int(wy + wh * centre - img.height / 2)
        y = min(y, wy + wh - img.height - 6)
        layers.append({"id": ch["id"], "start": ch["start"], "end": ch["end"], "rgba": np.array(img),
                       "x": x, "y": y, "bbox": [x + 6, y + 6, x + img.width - 6, y + img.height - 6]})
    return layers


# ---------------------------------------------------------------------------
# Title bar and work-title bar
# ---------------------------------------------------------------------------
# Memo markup:  *노랑*  **빨강**  ***분홍***  ~작게~  ^크게^   " / " = line break
#               a line that starts with "!" is drawn 1.2x larger per "!"

MARK = re.compile(r"(\*\*\*[^*]+\*\*\*|\*\*[^*]+\*\*|\*[^*]+\*|~[^~]+~|\^[^^]+\^)")


def parse_title(title: str) -> list[dict]:
    """-> [{"scale": line scale, "tokens": [{"text", "color": base|em1|em2|em3, "size": auto|small|big, "glue"}]}]"""
    out = []
    for raw in re.split(r"\s+/\s+|\n", title.strip()):
        raw = raw.strip()
        bangs = len(raw) - len(raw.lstrip("!"))
        raw = raw.lstrip("!").strip()
        toks, prev_open = [], False
        for part in MARK.split(raw):
            if not part:
                continue
            if not part.strip():
                prev_open = False
                continue
            colour, size, text = "base", "auto", part
            if part.startswith("***"):
                colour, text = "em3", part[3:-3]
            elif part.startswith("**"):
                colour, text = "em2", part[2:-2]
            elif part.startswith("*"):
                colour, text = "em1", part[1:-1]
            elif part.startswith("~"):
                size, text = "small", part[1:-1]
            elif part.startswith("^"):
                size, text = "big", part[1:-1]
            for k, w in enumerate(text.split()):
                glue = k == 0 and prev_open and not text[:1].isspace() and bool(toks)
                toks.append({"text": w, "color": colour, "size": size, "glue": glue})
            prev_open = not text[-1:].isspace()
        if toks:
            out.append({"scale": 1.2 ** bangs, "tokens": toks})
    return out


def title_plain(title: str) -> str:
    return " ".join(t["text"] for ln in parse_title(title) for t in ln["tokens"])


def _balance(tokens: list[dict], n_lines: int) -> list[list[dict]]:
    if n_lines <= 1 or len(tokens) <= 1:
        return [tokens]
    total = sum(len(t["text"]) for t in tokens)
    target = total / n_lines
    lines, cur, acc = [], [], 0
    for k, t in enumerate(tokens):
        left_words, left_lines = len(tokens) - k, n_lines - len(lines)
        if cur and not t.get("glue") and acc + len(t["text"]) / 2 > target and left_lines > 1 \
                and left_words >= left_lines - 1:
            lines.append(cur)
            cur, acc = [], 0
        cur.append(t)
        acc += len(t["text"])
    lines.append(cur)
    return lines


def title_image(title: str, style: dict) -> Image.Image | None:
    tcfg = style["title"]
    lay = style["layouts"][style["layout"]]
    spec = find_font(style["fonts"]["title"])
    parsed = parse_title(title)
    if not parsed:
        return None
    if len(parsed) == 1 and len(parsed[0]["tokens"]) > 2:  # no explicit breaks: balance into lines
        n = 2 if sum(len(t["text"]) for t in parsed[0]["tokens"]) <= 18 else 3
        parsed = [{"scale": parsed[0]["scale"], "tokens": ln} for ln in _balance(parsed[0]["tokens"], n)]
    parsed = parsed[: tcfg["max_lines"]]
    bx, by, bw, bh = lay["title_box"]
    base_h = tcfg["glyph_height"]
    for _ in range(14):
        imgs = []
        for ln in parsed:
            has_colour = any(t["color"] != "base" for t in ln["tokens"])
            segs = []
            for t in ln["tokens"]:
                size = t["size"]
                if size == "auto":
                    size = "small" if (tcfg["auto_hierarchy"] and has_colour and t["color"] == "base") else "big"
                gh = base_h * ln["scale"] * (tcfg["small_scale"] if size == "small" else 1.0)
                segs.append({"text": t["text"], "color": tcfg["colors"][t["color"]], "glyph_h": gh,
                             "font": spec, "glue": t.get("glue", False)})
            im = draw_block([segs], scale_x=tcfg.get("scale_x", 1.0), space_ratio=tcfg["word_gap_ratio"])
            if im.width > bw:  # too wide: tighten the word gaps, squeeze horizontally (as the real titles do), then shrink
                im = draw_block([segs], scale_x=tcfg.get("scale_x", 1.0),
                                space_ratio=tcfg.get("tight_word_gap_ratio", tcfg["word_gap_ratio"]))
            if im.width > bw:
                f = max(tcfg.get("min_squeeze", 0.8), bw / im.width)
                im = im.resize((max(1, int(im.width * f)), im.height), Image.LANCZOS)
            if im.width > bw:
                r = bw / im.width
                im = im.resize((bw, max(1, int(im.height * r))), Image.LANCZOS)
            imgs.append(im)
        gap = tcfg["line_gap_px"]
        total = sum(i.height for i in imgs) + gap * (len(imgs) - 1)
        if total <= bh or base_h <= tcfg["min_glyph_height"]:
            break
        base_h *= 0.94
    block = Image.new("RGBA", (max(i.width for i in imgs), total), (0, 0, 0, 0))
    y = 0
    for im in imgs:
        block.alpha_composite(im, ((block.width - im.width) // 2, y))
        y += im.height + gap
    return block


def build_canvas(style: dict, title: str, work_title: str, work_logo: str | None = None):
    """Static background (BGR) with the title block and work-title bar, plus the RGBA overlay alone."""
    cw, ch = style["canvas"]
    lay = style["layouts"][style["layout"]]
    tcfg = style["title"]
    overlay = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if title.strip():
        block = title_image(title, style)
        if block is not None:
            bx, by, bw, bh = lay["title_box"]
            if style["layout"] == "full":  # drawn over the picture: needs an outline to stay readable
                edge = Image.new("RGBA", block.size, (0, 0, 0, 0))
                a = np.array(block.split()[3])
                a = cv2.dilate(a, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
                edge.putalpha(Image.fromarray(a))
                block = Image.alpha_composite(edge, block)
            if block.height > bh:
                block.thumbnail((bw, bh))
            overlay.alpha_composite(block, (bx + (bw - block.width) // 2, by + (bh - block.height) // 2))
    wt = style["work_title"]
    if lay.get("work_title_center_y"):
        cy = lay["work_title_center_y"]
        if work_logo and Path(work_logo).is_file():
            logo = Image.open(work_logo).convert("RGBA")
            r = min(wt["logo_height"] / logo.height, wt["logo_max_width"] / logo.width)
            logo = logo.resize((max(1, int(logo.width * r)), max(1, int(logo.height * r))), Image.LANCZOS)
            overlay.alpha_composite(logo, ((cw - logo.width) // 2, cy - logo.height // 2))
        elif work_title.strip():
            spec = find_font(style["fonts"]["work_title"])
            segs = [{"text": w, "color": wt["color"], "glyph_h": wt["glyph_height"], "font": spec}
                    for w in work_title.split()]
            block = draw_block([segs], space_ratio=0.5, char_gap_ratio=wt["char_gap_ratio"],
                               max_width=wt["logo_max_width"])
            overlay.alpha_composite(block, ((cw - block.width) // 2, cy - block.height // 2))
    img = Image.alpha_composite(Image.new("RGBA", (cw, ch), (0, 0, 0, 255)), overlay)
    base = np.array(img.convert("RGB"))[:, :, ::-1].copy()
    return base, np.array(overlay)


# ---------------------------------------------------------------------------
# Optional grade (off by default)
# ---------------------------------------------------------------------------

def grade_lut(g: dict | None) -> np.ndarray | None:
    """Per-channel 8-bit LUT (shape 256x3, BGR) from {"lift", "gain", "gamma"} per channel lists (BGR)."""
    if not g:
        return None
    x = np.arange(256, dtype=np.float32) / 255.0
    lut = np.zeros((256, 3), np.uint8)
    for c in range(3):
        y = np.clip(g["lift"][c] + g["gain"][c] * np.power(x, g["gamma"][c]), 0, 1)
        lut[:, c] = (y * 255 + 0.5).astype(np.uint8)
    return lut


def apply_grade(img: np.ndarray, lut: np.ndarray | None, sat: float = 1.0) -> np.ndarray:
    if lut is None:
        return img
    out = np.empty_like(img)
    for c in range(3):
        out[:, :, c] = lut[:, c][img[:, :, c]]
    if abs(sat - 1.0) > 0.01:
        hsv = cv2.cvtColor(out, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * sat, 0, 255)
        out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    return out


# ---------------------------------------------------------------------------
# Frame composition
# ---------------------------------------------------------------------------

def _blend(dst: np.ndarray, rgba: np.ndarray, x: int, y: int) -> None:
    h, w = rgba.shape[:2]
    H, W = dst.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    src = rgba[y0 - y:y1 - y, x0 - x:x1 - x]
    a = src[:, :, 3:4].astype(np.float32) / 255.0
    roi = dst[y0:y1, x0:x1].astype(np.float32)
    dst[y0:y1, x0:x1] = (roi * (1 - a) + src[:, :, 2::-1].astype(np.float32) * a).astype(np.uint8)


def window_image(frame: np.ndarray, p: dict, f: int, win_w: int, win_h: int, picture: dict,
                 mask_band: bool = False) -> np.ndarray:
    H, W = frame.shape[:2]
    c = p["crop"]
    if mask_band and picture.get("band"):
        y = int(picture["band"]["top"] * H)
        xa = max(0, int(c["x"]) - 40)
        xb = min(W, int(c["x"] + c["w"]) + 40)
        strip = frame[y:picture["bottom"], xa:xb]
        if strip.size:  # blur only what the crop can show
            frame = frame.copy()
            small = cv2.resize(strip, (max(1, strip.shape[1] // 8), max(1, strip.shape[0] // 8)), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(small, (0, 0), 2.5)
            frame[y:picture["bottom"], xa:xb] = cv2.resize(small, (strip.shape[1], strip.shape[0]), interpolation=cv2.INTER_LINEAR)
    if p["layout"] == "fit_blur":
        x0, y0 = int(round(c["x"])), int(round(c["y"]))
        w0, h0 = int(round(c["w"])), int(round(c["h"]))
        pic = frame[y0:y0 + h0, max(0, x0):x0 + w0]
        bw = int(min(pic.shape[1], h0 * win_w / win_h))
        bx = (pic.shape[1] - bw) // 2
        bg = cv2.resize(pic[:, bx:bx + bw], (win_w // 12, win_h // 12), interpolation=cv2.INTER_AREA)
        bg = cv2.GaussianBlur(bg, (0, 0), 3)
        bg = (cv2.resize(bg, (win_w, win_h), interpolation=cv2.INTER_LINEAR).astype(np.float32) * 0.5).astype(np.uint8)
        fh = min(win_h, int(round(h0 * win_w / pic.shape[1])))
        fg = cv2.resize(pic, (win_w, fh), interpolation=cv2.INTER_AREA)
        top = (win_h - fh) // 2
        bg[top:top + fh] = fg
        return bg
    x = crop_x_at(p, f)
    if p.get("pan_cx"):
        s = win_h / c["h"]
        M = np.float32([[s, 0, -x * s], [0, s, -c["y"] * s]])
        return cv2.warpAffine(frame, M, (win_w, win_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    xi, yi = int(round(x)), int(round(c["y"]))
    wi, hi = int(round(c["w"])), int(round(c["h"]))
    xi = max(0, min(W - wi, xi))
    yi = max(0, min(H - hi, yi))
    return cv2.resize(frame[yi:yi + hi, xi:xi + wi], (win_w, win_h), interpolation=cv2.INTER_CUBIC)


def render(clip: Path, out: Path, plans: list[dict], layers: list[dict], style: dict, picture: dict,
           title: str, work_title: str, fps_num: int, fps_den: int, n_frames: int,
           mask_band: bool = False, stills_dir: Path | None = None, work_logo: str | None = None,
           grade: dict | None = None) -> dict:
    cw, ch = style["canvas"]
    wx, wy, ww, wh = style["window"]
    base, title_ov = build_canvas(style, title, work_title, work_logo)
    full_bleed = style["layout"] == "full"
    lut = grade_lut(grade)
    sat = float((grade or {}).get("saturation", 1.0))
    fps = fps_num / fps_den
    shot_of = np.zeros(n_frames, dtype=np.int32)
    for i, p in enumerate(plans):
        shot_of[p["f0"]:p["f1"]] = i
    still_frames = {(p["f0"] + p["f1"]) // 2: p["index"] for p in plans} if stills_dir else {}
    if stills_dir:
        stills_dir.mkdir(parents=True, exist_ok=True)

    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    vcodec = ["-c:v", "h264_videotoolbox", "-b:v", "5M"] if "h264_videotoolbox" in encoders \
        else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{cw}x{ch}",
           "-r", f"{fps_num}/{fps_den}", "-i", "-", "-i", str(clip), "-map", "0:v", "-map", "1:a?",
           *vcodec, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest",
           "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    cap = cv2.VideoCapture(str(clip))
    li = 0
    written = 0
    stills = []
    for f in range(n_frames):
        ok, frame = cap.read()
        if not ok:
            break
        p = plans[int(shot_of[f])]
        canvas = base.copy()
        canvas[wy:wy + wh, wx:wx + ww] = apply_grade(window_image(frame, p, f, ww, wh, picture, mask_band), lut, sat)
        if full_bleed:
            _blend(canvas, title_ov, 0, 0)
        t = f / fps
        while li < len(layers) and layers[li]["end"] <= t:
            li += 1
        if li < len(layers) and layers[li]["start"] <= t < layers[li]["end"]:
            L = layers[li]
            _blend(canvas, L["rgba"], L["x"], L["y"])
        proc.stdin.write(canvas.tobytes())
        written += 1
        if f in still_frames:
            sp = stills_dir / f"shot_{still_frames[f]:03d}.jpg"
            cv2.imwrite(str(sp), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])
            stills.append(sp)
    cap.release()
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg encode failed")
    return {"frames": written, "stills": [str(s) for s in stills]}


def export_subtitle_pngs(layers: list[dict], style: dict, out_dir: Path, fps: float) -> list[dict]:
    """Full-canvas transparent PNG per subtitle, for a Premiere track that looks like the preview."""
    cw, ch = style["canvas"]
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.png"):
        old.unlink()
    items = []
    for L in layers:
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        canvas.alpha_composite(Image.fromarray(L["rgba"], "RGBA"), (max(0, L["x"]), max(0, L["y"])))
        path = out_dir / f"{L['id']}.png"
        canvas.save(path, optimize=False, compress_level=6)
        f0, f1 = int(round(L["start"] * fps)), int(round(L["end"] * fps))
        if f1 > f0:
            items.append({"path": path, "f0": f0, "f1": f1, "id": L["id"]})
    return items


def contact_sheet(stills: list[str], out: Path, cols: int = 8, tile_w: int = 270) -> None:
    tiles = []
    for s in stills:
        im = cv2.imread(s)
        if im is None:
            continue
        tiles.append(cv2.resize(im, (tile_w, int(im.shape[0] * tile_w / im.shape[1])), interpolation=cv2.INTER_AREA))
    if not tiles:
        return
    rows = []
    for r in range(0, len(tiles), cols):
        row = tiles[r:r + cols]
        while len(row) < cols:
            row.append(np.zeros_like(tiles[0]))
        rows.append(np.hstack(row))
    cv2.imwrite(str(out), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
