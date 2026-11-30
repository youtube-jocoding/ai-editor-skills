"""Premiere-importable FCP7 XML (<xmeml version="5">) for a vertical Shorts sequence.

Structure follows an FCP7 XML exporter that the team already
round-trips with Premiere; added here: a 1080x1920 sequence, one clipitem per
shot that points at the ORIGINAL source file, and a Basic Motion filter per
clip carrying scale / centre (and centre keyframes for pans).

Premiere-side meaning of the numbers (also written to the sidecar CSV):
    Scale    = 100 * output px per source px
    Position = where the source frame centre lands in the sequence, in px
FCP7 XML stores the centre as an offset from the sequence centre. Two
normalisations are seen in the wild, so both are supported:
    center_mode="clip" : offset / source clip size   (default)
    center_mode="seq"  : offset / sequence size
Premiere Pro 26.2.2 reads the value as a fraction of the SOURCE CLIP size
(measured 2026-11-12: an XML written in "seq" mode came in with the x offset
1920/1080 times too large and the y offset 1080/1920 times too small).
"""
from __future__ import annotations

import csv
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from xml.dom import minidom


def path_to_file_url(p: Path) -> str:
    # same form as an exporter that already round-trips with Premiere
    return "file://" + quote(str(p.resolve()), safe="/")


def _rate(parent: ET.Element, fps: float) -> None:
    r = ET.SubElement(parent, "rate")
    ntsc = abs(fps - round(fps)) > 0.01
    ET.SubElement(r, "timebase").text = str(int(round(fps)))
    ET.SubElement(r, "ntsc").text = "TRUE" if ntsc else "FALSE"


def _timecode(parent: ET.Element, fps: float) -> None:
    tc = ET.SubElement(parent, "timecode")
    _rate(tc, fps)
    ET.SubElement(tc, "string").text = "00:00:00:00"
    ET.SubElement(tc, "frame").text = "0"
    ET.SubElement(tc, "displayformat").text = "NDF"


def _sample(parent: ET.Element, w: int, h: int, fps: float) -> None:
    sc = ET.SubElement(parent, "samplecharacteristics")
    _rate(sc, fps)
    ET.SubElement(sc, "width").text = str(w)
    ET.SubElement(sc, "height").text = str(h)
    ET.SubElement(sc, "anamorphic").text = "FALSE"
    ET.SubElement(sc, "pixelaspectratio").text = "square"
    ET.SubElement(sc, "fielddominance").text = "none"


def _file(fid: str, path: Path, fps: float, w: int, h: int, dur_frames: int, audio: bool) -> ET.Element:
    f = ET.Element("file", attrib={"id": fid})
    ET.SubElement(f, "name").text = path.name
    ET.SubElement(f, "pathurl").text = path_to_file_url(path)
    _rate(f, fps)
    ET.SubElement(f, "duration").text = str(dur_frames)
    _timecode(f, fps)
    media = ET.SubElement(f, "media")
    v = ET.SubElement(media, "video")
    _sample(v, w, h, fps)
    if audio:
        a = ET.SubElement(media, "audio")
        sc = ET.SubElement(a, "samplecharacteristics")
        ET.SubElement(sc, "depth").text = "16"
        ET.SubElement(sc, "samplerate").text = "48000"
        ET.SubElement(a, "channelcount").text = "2"
    return f


def _param(effect: ET.Element, pid: str, name: str, value=None, vmin=None, vmax=None) -> ET.Element:
    p = ET.SubElement(effect, "parameter", attrib={"authoringApp": "PremierePro"})
    ET.SubElement(p, "parameterid").text = pid
    ET.SubElement(p, "name").text = name
    if vmin is not None:
        ET.SubElement(p, "valuemin").text = str(vmin)
        ET.SubElement(p, "valuemax").text = str(vmax)
    if value is not None:
        if isinstance(value, tuple):
            v = ET.SubElement(p, "value")
            ET.SubElement(v, "horiz").text = f"{value[0]:.6f}"
            ET.SubElement(v, "vert").text = f"{value[1]:.6f}"
        else:
            ET.SubElement(p, "value").text = f"{value:.4f}" if isinstance(value, float) else str(value)
    return p


def _motion(clip: ET.Element, scale_pct: float, centers: list[tuple[int, tuple[float, float]]]) -> None:
    """centers: [(when_frame, (horiz, vert)), ...]; one entry = static."""
    filt = ET.SubElement(clip, "filter")
    eff = ET.SubElement(filt, "effect")
    ET.SubElement(eff, "name").text = "Basic Motion"
    ET.SubElement(eff, "effectid").text = "basic"
    ET.SubElement(eff, "effectcategory").text = "motion"
    ET.SubElement(eff, "effecttype").text = "motion"
    ET.SubElement(eff, "mediatype").text = "video"
    _param(eff, "scale", "Scale", float(scale_pct), 0, 1000)
    _param(eff, "rotation", "Rotation", 0, -8640, 8640)
    c = _param(eff, "center", "Center", centers[0][1])
    if len(centers) > 1:
        for when, (hz, vt) in centers:
            kf = ET.SubElement(c, "keyframe")
            ET.SubElement(kf, "when").text = str(when)
            v = ET.SubElement(kf, "value")
            ET.SubElement(v, "horiz").text = f"{hz:.6f}"
            ET.SubElement(v, "vert").text = f"{vt:.6f}"
    _param(eff, "centerOffset", "Anchor Point", (0.0, 0.0))
    _param(eff, "antiflicker", "Anti-flicker Filter", 0, "0.0", "1.0")


def _crop(clip: ET.Element, top_pct: float, bottom_pct: float) -> None:
    filt = ET.SubElement(clip, "filter")
    eff = ET.SubElement(filt, "effect")
    ET.SubElement(eff, "name").text = "Crop"
    ET.SubElement(eff, "effectid").text = "crop"
    ET.SubElement(eff, "effectcategory").text = "motion"
    ET.SubElement(eff, "effecttype").text = "motion"
    ET.SubElement(eff, "mediatype").text = "video"
    for pid, name, val in (("left", "left", 0.0), ("right", "right", 0.0),
                           ("top", "top", top_pct), ("bottom", "bottom", bottom_pct)):
        _param(eff, pid, name, float(val), 0, 100)


def premiere_values(p: dict, frame: int, src_w: int, src_h: int, window: list[int]) -> dict:
    """Premiere Motion values for shot plan `p` at clip frame `frame`."""
    from framing import crop_x_at

    wx, wy, ww, wh = window
    c = p["crop"]
    if p["layout"] == "fit_blur":
        s = ww / c["w"]
        pic_cy = c["y"] + c["h"] / 2
        return {"scale": s * 100, "x": wx + (src_w / 2 - c["x"]) * s, "y": wy + wh / 2 + (src_h / 2 - pic_cy) * s}
    s = wh / c["h"]
    x0 = crop_x_at(p, frame)
    return {"scale": s * 100, "x": wx + (src_w / 2 - x0) * s, "y": wy + (src_h / 2 - c["y"]) * s}


def export(out: Path, *, name: str, source: Path, src_info: dict, plans: list[dict], segments: list[dict],
           window: list[int], canvas: list[int], picture: dict, overlay_png: Path | None = None,
           srt: Path | None = None, center_mode: str = "clip", flags_as_markers: bool = True,
           subtitle_stills: list[dict] | None = None) -> Path:
    fps = src_info["fps"]
    src_w, src_h = src_info["width"], src_info["height"]
    seq_w, seq_h = canvas
    src_frames = int(round(src_info["duration"] * fps))
    total = plans[-1]["f1"]

    def norm(x: float, y: float) -> tuple[float, float]:
        if center_mode == "clip":
            return (x - seq_w / 2) / src_w, (y - seq_h / 2) / src_h
        return (x - seq_w / 2) / seq_w, (y - seq_h / 2) / seq_h

    def src_frame(clip_frame: int) -> int:
        for s in segments:
            if s["f0"] <= clip_frame < s["f1"] or (clip_frame == s["f1"] == total):
                return int(round(s["src_start"] * fps)) + (clip_frame - s["f0"])
        s = segments[-1]
        return int(round(s["src_start"] * fps)) + (clip_frame - s["f0"])

    xmeml = ET.Element("xmeml", attrib={"version": "5"})
    seq = ET.SubElement(xmeml, "sequence", attrib={"id": "sequence-1"})
    ET.SubElement(seq, "name").text = name
    ET.SubElement(seq, "duration").text = str(total)
    _rate(seq, fps)
    ET.SubElement(seq, "in").text = "-1"
    ET.SubElement(seq, "out").text = "-1"
    _timecode(seq, fps)
    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    fmt = ET.SubElement(video, "format")
    _sample(fmt, seq_w, seq_h, fps)

    v1 = ET.SubElement(video, "track")
    first = True
    need_crop = picture["top"] > 0 or picture["bottom"] < src_h
    for p in plans:
        clip = ET.SubElement(v1, "clipitem", attrib={"id": f"clipitem-v1-{p['index'] + 1}"})
        label = f"shot{p['index'] + 1:02d}" + (" CHECK " + ",".join(p["flags"]) if p["flags"] else "")
        ET.SubElement(clip, "name").text = label
        ET.SubElement(clip, "enabled").text = "TRUE"
        ET.SubElement(clip, "duration").text = str(src_frames)
        _rate(clip, fps)
        ET.SubElement(clip, "start").text = str(p["f0"])
        ET.SubElement(clip, "end").text = str(p["f1"])
        cin = src_frame(p["f0"])
        ET.SubElement(clip, "in").text = str(cin)
        ET.SubElement(clip, "out").text = str(cin + (p["f1"] - p["f0"]))
        ET.SubElement(clip, "alphatype").text = "none"
        ET.SubElement(clip, "pixelaspectratio").text = "square"
        ET.SubElement(clip, "anamorphic").text = "FALSE"
        if first:
            clip.append(_file("file-1", source, fps, src_w, src_h, src_frames, True))
            first = False
        else:
            ET.SubElement(clip, "file", attrib={"id": "file-1"})
        a = premiere_values(p, p["f0"], src_w, src_h, window)
        centers = [(cin, norm(a["x"], a["y"]))]
        if p.get("pan_cx"):
            b = premiere_values(p, p["f1"] - 1, src_w, src_h, window)
            # keyframe times are in source-media frames (same space as <in>/<out>)
            centers.append((cin + (p["f1"] - 1 - p["f0"]), norm(b["x"], b["y"])))
        _motion(clip, a["scale"], centers)
        if need_crop and p["layout"] == "crop":
            _crop(clip, 100.0 * picture["top"] / src_h, 100.0 * (src_h - picture["bottom"]) / src_h)

    if overlay_png and overlay_png.is_file():
        v2 = ET.SubElement(video, "track")
        clip = ET.SubElement(v2, "clipitem", attrib={"id": "clipitem-v2-1"})
        ET.SubElement(clip, "name").text = overlay_png.name
        ET.SubElement(clip, "enabled").text = "TRUE"
        ET.SubElement(clip, "duration").text = str(total)
        _rate(clip, fps)
        ET.SubElement(clip, "start").text = "0"
        ET.SubElement(clip, "end").text = str(total)
        ET.SubElement(clip, "in").text = "0"
        ET.SubElement(clip, "out").text = str(total)
        ET.SubElement(clip, "alphatype").text = "straight"
        ET.SubElement(clip, "pixelaspectratio").text = "square"
        ET.SubElement(clip, "anamorphic").text = "FALSE"
        clip.append(_file("file-2", overlay_png, fps, seq_w, seq_h, total, False))

    if subtitle_stills:  # V3: one transparent full-frame PNG per subtitle, styled like the preview
        v3 = ET.SubElement(video, "track")
        for k, it in enumerate(subtitle_stills, 1):
            f0, f1 = max(0, int(it["f0"])), min(total, int(it["f1"]))
            if f1 <= f0:
                continue
            clip = ET.SubElement(v3, "clipitem", attrib={"id": f"clipitem-v3-{k}"})
            ET.SubElement(clip, "name").text = f"sub {it['id']}"
            ET.SubElement(clip, "enabled").text = "TRUE"
            ET.SubElement(clip, "duration").text = str(total)
            _rate(clip, fps)
            ET.SubElement(clip, "start").text = str(f0)
            ET.SubElement(clip, "end").text = str(f1)
            ET.SubElement(clip, "in").text = "0"
            ET.SubElement(clip, "out").text = str(f1 - f0)
            ET.SubElement(clip, "alphatype").text = "straight"
            ET.SubElement(clip, "pixelaspectratio").text = "square"
            ET.SubElement(clip, "anamorphic").text = "FALSE"
            clip.append(_file(f"file-sub-{k}", Path(it["path"]), fps, seq_w, seq_h, total, False))

    audio = ET.SubElement(media, "audio")
    afmt = ET.SubElement(audio, "format")
    sc = ET.SubElement(afmt, "samplecharacteristics")
    ET.SubElement(sc, "depth").text = "16"
    ET.SubElement(sc, "samplerate").text = "48000"
    ET.SubElement(audio, "numOutputChannels").text = "2"
    for ch in (1, 2):
        tr = ET.SubElement(audio, "track")
        for k, s in enumerate(segments, 1):
            clip = ET.SubElement(tr, "clipitem", attrib={"id": f"clipitem-a{ch}-{k}"})
            ET.SubElement(clip, "name").text = source.name
            ET.SubElement(clip, "enabled").text = "TRUE"
            ET.SubElement(clip, "duration").text = str(src_frames)
            _rate(clip, fps)
            ET.SubElement(clip, "start").text = str(s["f0"])
            ET.SubElement(clip, "end").text = str(s["f1"])
            cin = int(round(s["src_start"] * fps))
            ET.SubElement(clip, "in").text = str(cin)
            ET.SubElement(clip, "out").text = str(cin + (s["f1"] - s["f0"]))
            ET.SubElement(clip, "file", attrib={"id": "file-1"})
            st = ET.SubElement(clip, "sourcetrack")
            ET.SubElement(st, "mediatype").text = "audio"
            ET.SubElement(st, "trackindex").text = str(ch)

    if flags_as_markers:  # sequence markers on every shot that needs a human look
        for p in plans:
            if not p["flags"]:
                continue
            mk = ET.SubElement(seq, "marker")
            ET.SubElement(mk, "name").text = f"CHECK shot{p['index'] + 1:02d}"
            ET.SubElement(mk, "comment").text = ", ".join(p["flags"])
            ET.SubElement(mk, "in").text = str(p["f0"])
            ET.SubElement(mk, "out").text = str(p["f1"])

    if srt:
        xmeml.insert(0, ET.Comment(f" Subtitles: import {srt.name} as captions (File > Import). "))
    pretty = minidom.parseString(ET.tostring(xmeml, encoding="unicode")).toprettyxml(indent="  ")
    body = pretty.split("\n", 1)[1] if pretty.startswith("<?xml") else pretty
    out = out.with_suffix(".xml")
    out.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + body.lstrip(), encoding="utf-8")
    return out


def write_values_csv(out: Path, plans: list[dict], segments: list[dict], src_info: dict,
                     window: list[int]) -> None:
    """Premiere-native numbers per shot, for manual fixes or a plugin that sets Motion directly."""
    fps = src_info["fps"]

    def tc(frame: int) -> str:
        n = int(round(fps))
        s, f = divmod(frame, n)
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}:{f:02d}"

    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["shot", "seq_in", "seq_out", "src_in_sec", "src_out_sec", "layout", "scale_pct",
                    "position_x", "position_y", "pan_end_position_x", "confidence", "flags"])
        for p in plans:
            seg = next((s for s in segments if s["f0"] <= p["f0"] < s["f1"]), segments[-1])
            src_in = seg["src_start"] + (p["f0"] - seg["f0"]) / fps
            a = premiere_values(p, p["f0"], src_info["width"], src_info["height"], window)
            end_x = ""
            if p.get("pan_cx"):
                end_x = f"{premiere_values(p, p['f1'] - 1, src_info['width'], src_info['height'], window)['x']:.1f}"
            w.writerow([p["index"] + 1, tc(p["f0"]), tc(p["f1"]), f"{src_in:.3f}",
                        f"{src_in + (p['f1'] - p['f0']) / fps:.3f}", p["layout"], f"{a['scale']:.2f}",
                        f"{a['x']:.1f}", f"{a['y']:.1f}", end_x, p["confidence"], " ".join(p["flags"])])


def validate(path: Path, expect_clips: int, seq_size: tuple[int, int]) -> dict:
    """Structural check only (well-formed, sizes, contiguous clips). Not a Premiere import test."""
    root = ET.parse(path).getroot()
    assert root.tag == "xmeml", "root must be <xmeml>"
    seq = root.find("sequence")
    sc = seq.find("media/video/format/samplecharacteristics")
    size = (int(sc.findtext("width")), int(sc.findtext("height")))
    clips = seq.find("media/video").findall("track")[0].findall("clipitem")
    problems = []
    if size != tuple(seq_size):
        problems.append(f"sequence size {size} != {seq_size}")
    if len(clips) != expect_clips:
        problems.append(f"{len(clips)} clips != {expect_clips} shots")
    pos = 0
    for c in clips:
        s, e, i, o = (int(c.findtext(k)) for k in ("start", "end", "in", "out"))
        if s != pos:
            problems.append(f"{c.get('id')}: gap/overlap at {s} (expected {pos})")
        if e - s != o - i or e <= s:
            problems.append(f"{c.get('id')}: timeline length {e - s} != source length {o - i}")
        if c.find("filter/effect/parameter[parameterid='scale']") is None:
            problems.append(f"{c.get('id')}: no scale parameter")
        pos = e
    files = {f.get("id") for f in root.iter("file") if f.find("pathurl") is not None}
    refs = {f.get("id") for f in root.iter("file")}
    if refs - files:
        problems.append(f"file refs without definition: {refs - files}")
    tracks = seq.find("media/video").findall("track")
    sub_clips = tracks[2].findall("clipitem") if len(tracks) > 2 else []
    last = 0
    for c in sub_clips:
        s0, e0 = int(c.findtext("start")), int(c.findtext("end"))
        if s0 < last or e0 <= s0:
            problems.append(f"{c.get('id')}: subtitle still overlaps or is empty")
        last = e0
        if not Path(unquote(urlparse(c.find("file/pathurl").text).path)).is_file():
            problems.append(f"{c.get('id')}: PNG missing")
    return {"ok": not problems, "problems": problems, "clips": len(clips), "sequence": size,
            "duration_frames": pos, "markers": len(seq.findall("marker")), "video_tracks": len(tracks),
            "subtitle_stills": len(sub_clips)}
