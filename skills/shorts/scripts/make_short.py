#!/usr/bin/env python3
"""Long-form range -> vertical Shorts draft (preview mp4 + Premiere XML + SRT + flags).

The human picks the range; everything after that is automatic.

  # one memo line (영상명 is looked up in --video-dir)
  python make_short.py --memo "라이어 20:36-21:36 주인공이 거짓말을 들키는 순간" \
      --video-dir ./videos --out ./out

  # explicit file and range, with an existing cue JSON (word timestamps)
  python make_short.py --video master.mp4 --start 12:30 --end 13:05 --title "제목" \
      --cues cues.json --out ./out

  # Premiere marker export, one Short per ranged marker
  python make_short.py --markers markers.csv --video master.mp4 --out ./out

Outputs in <out>/<slug>/ : preview.mp4, preview_chat.mp4, <slug>.xml, <slug>.srt, flags.json,
plan.json, lines.json, words.json, words.txt, timing.json, premiere_values.csv,
overlay.png, debug_shots.jpg, preview_sheet.jpg, stills/.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import emphasis  # noqa: E402
import fcp7xml  # noqa: E402
import framing  # noqa: E402
import memo  # noqa: E402
import render  # noqa: E402
import subs  # noqa: E402
import transcribe  # noqa: E402
from common import Timer, ffprobe, fmt_time, load_env, load_style, parse_time, premiere_codec_warning, run, slugify, write_json  # noqa: E402


# ---------------------------------------------------------------------------
# Step 1: cut the chosen range(s) into one working clip
# ---------------------------------------------------------------------------

def extract(src: Path, ranges: list[list[float]], work: Path, info: dict) -> tuple[Path, list[dict]]:
    """Cut the range(s) into one clip. Video and audio are cut separately (audio as PCM with an
    exact sample count per piece) so that joining many pieces cannot drift out of sync."""
    import wave

    fps = info["fps"]
    rate = f"{info['fps_num']}/{info['fps_den']}"
    sr = 48000
    parts, segments, pos = [], [], 0
    pcm = bytearray()
    for k, (s, e) in enumerate(ranges):
        s = round(s * fps) / fps
        n = max(1, int(round((e - s) * fps)))
        part, wav = work / f"seg_{k:03d}.mp4", work / f"seg_{k:03d}.wav"
        wav.unlink(missing_ok=True)
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{s:.6f}", "-t", f"{n / fps:.6f}", "-i", src,
             "-map", "0:v:0", "-frames:v", n, "-r", rate, "-fps_mode", "cfr", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "14", "-g", "30", "-pix_fmt", "yuv420p", "-an", part,
             "-map", "0:a:0?", "-vn", "-ac", "2", "-ar", sr, "-c:a", "pcm_s16le", wav])
        cap = cv2.VideoCapture(str(part))
        got = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        want = int(round(got / fps * sr)) * 4  # bytes: stereo, 16 bit
        data = b""
        if wav.is_file():
            with wave.open(str(wav), "rb") as wf:
                data = wf.readframes(wf.getnframes())
            wav.unlink()
        data = data[:want] + b"\x00" * max(0, want - len(data))  # exact length for this piece
        pcm += data
        segments.append({"index": k, "src_start": round(s, 4), "src_end": round(s + got / fps, 4),
                         "f0": pos, "f1": pos + got, "clip_start": round(pos / fps, 4)})
        pos += got
        parts.append(part)
    video = work / "video_only.mp4"
    if len(parts) == 1:
        shutil.move(str(parts[0]), video)
    else:
        lst = work / "concat.txt"
        lst.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", video])
        for p in parts:
            p.unlink(missing_ok=True)
    full = work / "clip_48k.wav"
    with wave.open(str(full), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(pcm))
    clip = work / "clip.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-i", video, "-i", full, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-c:a", "aac", "-b:a", "192k", clip])
    video.unlink(missing_ok=True)
    cap = cv2.VideoCapture(str(clip))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if total != pos:  # trust the container; stretch the last segment bookkeeping
        segments[-1]["f1"] += total - pos
        segments[-1]["src_end"] = round(segments[-1]["src_start"] + (segments[-1]["f1"] - segments[-1]["f0"]) / fps, 4)
    wav16 = work / "clip.wav"
    run(["ffmpeg", "-v", "error", "-y", "-i", full, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav16])
    full.unlink(missing_ok=True)
    return clip, segments


# ---------------------------------------------------------------------------
# Flags that need both framing and subtitles
# ---------------------------------------------------------------------------

def flag_subtitle_over_face(plans: list[dict], layers: list[dict], info: dict, window: list[int]) -> None:
    wx, wy, ww, wh = window
    for p in plans:
        if p["layout"] != "crop" or not p["faces"]:
            continue
        c = p["crop"]
        s = wh / c["h"]
        for face in p["faces"]:
            fx = wx + (face["cx"] * info["width"] - c["x"]) * s
            fy = wy + (face["cy"] * info["height"] - c["y"]) * s
            fw, fh = face["w"] * info["width"] * s, face["h"] * info["height"] * s
            zone = [fx - 0.35 * fw, fy - 0.30 * fh, fx + 0.35 * fw, fy + 0.38 * fh]  # eyes..mouth
            hit = False
            for L in layers:
                if L["end"] <= p["start"] or L["start"] >= p["end"]:
                    continue
                b = L["bbox"]
                ix = min(zone[2], b[2]) - max(zone[0], b[0])
                iy = min(zone[3], b[3]) - max(zone[1], b[1])
                if ix > 0.15 * fw and iy > 0.12 * fh:
                    hit = True
                    break
            if hit:
                if "subtitle_over_face" not in p["flags"]:
                    p["flags"].append("subtitle_over_face")
                break


FLAG_NOTES = {
    "no_face": "얼굴 미검출: 인물/주목 영역/중앙 기준으로 잘랐음",
    "no_person": "인물도 미검출: 주목 영역 또는 중앙 크롭",
    "multi_face": "얼굴 2개 이상이 한 프레임에 들어감: 구도 확인",
    "faces_far_apart": "두 얼굴이 크롭 폭보다 멀리 떨어짐: 한쪽 선택 또는 블러 배경 맞춤",
    "low_confidence": "검출 신뢰도 낮음(샷의 절반 이상에서 놓쳤거나 점수 낮음)",
    "pan": "인물 이동으로 완만한 팬 적용: 속도/방향 확인",
    "face_cut": "주 인물 얼굴이 크롭 밖으로 걸침",
    "subject_moves": "인물이 샷 안에서 크게 움직여 고정 크롭을 벗어남(팬 조건 미충족)",
    "subtitle_over_face": "자막이 얼굴(눈~입)을 가림",
    "burned_text_in_frame": "원본에 박힌 글자가 화면 안에 남아 있음",
}


# ---------------------------------------------------------------------------
# One job
# ---------------------------------------------------------------------------

def run_job(job: dict, args, style: dict) -> dict:
    timer = Timer()
    src = Path(job["source"])
    title = job.get("title") or ""
    work_title = args.work_title if args.work_title is not None else job.get("name", "")
    slug = args.slug or slugify(f"{job.get('name', '')}_{fmt_time(job['segments'][0][0]).replace(':', '')}_{title}"[:60], "short")
    out_dir = Path(args.out) / slug
    work = out_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    print(f"== {slug}: {src.name} {job['segments']}", flush=True)
    info = ffprobe(src)
    source_warning = premiere_codec_warning(info, src)
    if source_warning:
        print(f"!! {source_warning}", flush=True)
    fps = info["fps"]
    window = style["window"]
    for s0, e0 in job["segments"]:
        if e0 > info["duration"] + 0.5:
            raise SystemExit(f"range {fmt_time(s0)}-{fmt_time(e0)} is beyond the end of {src.name} "
                             f"({fmt_time(info['duration'])})")

    saved = None
    if args.reuse and (out_dir / "plan.json").is_file() and (work / "clip.mp4").is_file() \
            and (out_dir / "words.json").is_file():
        saved = json.loads((out_dir / "plan.json").read_text(encoding="utf-8"))
        if saved["job"]["segments"] != job["segments"] or saved["layout"] != style["layout"] \
                or saved["picture"].get("burned_subs") != args.burned_subs:
            saved = None
    per_shot = None
    if saved:  # re-render only: framing and words come from the previous run
        print("  [reuse] framing and words from the previous run", flush=True)
        clip, segments, picture, plans = work / "clip.mp4", saved["segments"], saved["picture"], saved["shots"]
        n_frames = segments[-1]["f1"]
        band = picture.get("band")
        asr_meta = dict(saved.get("asr") or {}, reused=True)
        words = json.loads((out_dir / "words.json").read_text(encoding="utf-8"))
        for p in plans:
            p["flags"] = [f for f in p["flags"] if f != "subtitle_over_face"]
    else:
        with timer.step("1_extract"):
            clip, segments = extract(src, job["segments"], work, info)
            n_frames = segments[-1]["f1"]

        with timer.step("2_shots"):
            forced = [s["f0"] for s in segments[1:]]
            shots = framing.detect_shots(clip, n_frames, fps, forced, style["framing"])

        with timer.step("3_detect"):
            ocr = args.burned_subs != "off"
            per_shot, rows = framing.analyse(clip, shots, fps, style["framing"], backend=args.detector, ocr=ocr)

        with timer.step("4_frame"):
            top, bottom = framing.letterbox(rows, info["height"])
            band = framing.subtitle_band(per_shot) if ocr else None
            picture = {"top": top, "bottom": bottom, "letterbox": [top, bottom], "band": band,
                       "burned_subs": args.burned_subs}
            if band and args.burned_subs in ("auto", "avoid"):
                picture["bottom"] = min(bottom, int(band["top"] * info["height"]))

            def seg_of(f: int) -> int:
                return next((s["index"] for s in segments if s["f0"] <= f < s["f1"]), 0)

            plans = framing.plan(per_shot, shots, fps, info["width"], info["height"], window,
                                 style["framing"], picture, wide_policy=args.wide_policy, segment_of_frame=seg_of)
            for p in plans:
                seg = segments[p["segment"]]
                p["src_start"] = round(seg["src_start"] + (p["f0"] - seg["f0"]) / fps, 3)
                p["src_end"] = round(seg["src_start"] + (p["f1"] - seg["f0"]) / fps, 3)
            if band:  # burned text that sits above the excluded / blurred band, inside the crop
                limit = min(picture["bottom"], band["top"] * info["height"])
                for p, samples in zip(plans, per_shot):
                    c = p["crop"]
                    for s in samples:
                        for t in s.get("text", []):
                            ty0, ty1 = t["y"] * info["height"], (t["y"] + t["h"]) * info["height"]
                            tx = (t["x"] + t["w"] / 2) * info["width"]
                            if ty0 < limit - 8 and ty0 > c["y"] + 0.5 * c["h"] \
                                    and c["x"] < tx < c["x"] + c["w"] \
                                    and abs(t["x"] + t["w"] / 2 - 0.5) < 0.2 and t["h"] > 0.04 and t["conf"] >= 0.5:
                                if "burned_text_in_frame" not in p["flags"]:
                                    p["flags"].append("burned_text_in_frame")

        with timer.step("5_words"):
            asr_meta = {}
            if args.cues:
                cues = json.loads(Path(args.cues).read_text(encoding="utf-8"))
                cues = cues.get("cues", cues) if isinstance(cues, dict) else cues
                words = transcribe.words_from_cues(cues, segments)
                asr_meta = {"backend": "cues", "file": str(args.cues)}
            elif args.asr == "none":
                words = []
            else:
                words, asr_meta = transcribe.transcribe(work / "clip.wav", args.asr, Path(args.cache_dir))
            write_json(out_dir / "words.json", words)

    with timer.step("6_subtitles"):
        overrides = json.loads(Path(args.sub_overrides).read_text(encoding="utf-8")) if args.sub_overrides else None
        if args.narrator:
            overrides = {**(overrides or {}), "narrator": args.narrator}
        emph_cfg = dict(style["subtitle"]["emphasis"])
        if args.emphasis_rule:
            emph_cfg["rule"] = args.emphasis_rule
        glossary = list(emph_cfg.get("glossary") or [])
        if args.glossary:
            glossary += [ln.strip() for ln in Path(args.glossary).read_text(encoding="utf-8").splitlines() if ln.strip()]
        title_tokens = [(t["text"], t["color"] != "base") for ln in render.parse_title(title) for t in ln["tokens"]]
        keywords = subs.keywords_from_title(title_tokens, glossary)
        suffix = style["subtitle"]["regular"].get("narration_suffix", "")
        rule = emph_cfg.get("rule", "learned")
        lines = subs.build_chunks(words, style["subtitle_chunking"], overrides, max_end=n_frames / fps,
                                  keywords=keywords, emphasis_cfg=dict(emph_cfg, rule="title" if rule == "title" else "none"),
                                  narration_suffix=suffix)
        # Which lines are emphasis lines: explicit overrides > a selection file from the LLM step
        # (emphasis.py) > the baseline model learned from the channel's Shorts > nothing.
        specs, source = None, None
        if overrides and "emphasis" in overrides:
            source = "override"
        elif args.emphasis_file:
            sel = json.loads(Path(args.emphasis_file).read_text(encoding="utf-8"))
            specs = emphasis.parse_selection(sel, words, lines["chunks"])
            source = "file:" + str(sel.get("source", "selection") if isinstance(sel, dict) else "selection")
        elif rule == "learned":
            model = emphasis.load_model()
            if model:
                specs = emphasis.baseline_select(words, lines["chunks"], title_tokens, n_frames / fps, model)
                source = "baseline_model"
        if specs is not None:
            break_source = lines["source"]
            ov2 = dict(overrides or {}, emphasis=[{k: v for k, v in sp.items() if k != "p"} for sp in specs])
            ov2.setdefault("breaks", lines["breaks"])
            lines = subs.build_chunks(words, style["subtitle_chunking"], ov2, max_end=n_frames / fps,
                                      keywords=keywords, emphasis_cfg=emph_cfg, narration_suffix=suffix)
            lines["source"] = break_source
        if source:
            lines["emphasis_source"] = source
        write_json(out_dir / "lines.json", lines)
        (out_dir / "words.txt").write_text(subs.listing(words, lines["breaks"]) + "\n", encoding="utf-8")
        srt_path = out_dir / f"{slug}.srt"
        srt_path.write_text(subs.to_srt(lines["chunks"]), encoding="utf-8")
        layers = render.subtitle_layers(lines["chunks"], words, style)
        flag_subtitle_over_face(plans, layers, info, window)

    grade = None
    if args.grade:
        grade = style.get("grades", {}).get(args.grade)
        if not isinstance(grade, dict):
            raise SystemExit(f"unknown --grade {args.grade!r}; available: "
                             f"{[k for k, v in style.get('grades', {}).items() if isinstance(v, dict)]}")
    render_info = {}
    if not args.no_preview:
        with timer.step("7_render"):
            preview = out_dir / "preview.mp4"
            render_info = render.render(clip, preview, plans, layers, style, picture, title, work_title,
                                        info["fps_num"], info["fps_den"], n_frames,
                                        mask_band=(args.burned_subs == "mask"), stills_dir=out_dir / "stills",
                                        work_logo=args.work_logo, grade=grade)
            render.contact_sheet(render_info["stills"], out_dir / "preview_sheet.jpg")
        # 메신저에 올릴 작은 미리보기. preview.mp4는 수십 MB라 Slack 업로드가 시간 초과로 실패했다(2026-11-12).
        with timer.step("7b_chat_preview"):
            chat = out_dir / "preview_chat.mp4"
            run(["ffmpeg", "-v", "error", "-y", "-i", preview, "-vf", "scale=720:-2",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "1500k", "-bufsize", "3000k",
                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", chat])

    with timer.step("8_export"):
        from PIL import Image

        base, ov = render.build_canvas(style, title, work_title, args.work_logo)
        wx, wy, ww, wh = window
        overlay_png = None
        if style["layout"] != "full":
            rgba = np.dstack([base[:, :, ::-1], np.full(base.shape[:2], 255, np.uint8)])
            rgba[wy:wy + wh, wx:wx + ww, 3] = 0
            overlay_png = out_dir / "overlay.png"
            Image.fromarray(rgba, "RGBA").save(overlay_png)
        sub_stills = render.export_subtitle_pngs(layers, style, out_dir / "subs_png", fps) if args.xml_subtitles else []
        xml_path = fcp7xml.export(out_dir / f"{slug}.xml", name=f"SHORTS_{slug}", source=src, src_info=info,
                                  plans=plans, segments=segments, window=window, canvas=style["canvas"],
                                  picture=picture, overlay_png=overlay_png if args.xml_overlay else None,
                                  srt=srt_path, center_mode=args.xml_center_mode, subtitle_stills=sub_stills)
        xml_check = fcp7xml.validate(xml_path, len(plans), tuple(style["canvas"]))
        fcp7xml.write_values_csv(out_dir / "premiere_values.csv", plans, segments, info, window)
        if per_shot is not None:
            framing.debug_sheet(clip, plans, per_shot, picture, out_dir / "debug_shots.jpg")

        flagged = [p for p in plans if p["flags"]]
        by_flag = Counter(f for p in plans for f in p["flags"])
        flags_doc = {
            "source": str(src), "ranges": job["segments"], "title": title,
            "source_codec": info.get("codec"), "source_warning": source_warning,
            "summary": {"shots": len(plans), "needs_review": len(flagged), "by_flag": dict(by_flag),
                        "burned_subtitle_band": band, "picture_rows": [picture["top"], picture["bottom"]]},
            "flag_notes": {k: v for k, v in FLAG_NOTES.items() if k in by_flag},
            "needs_review": [{
                "shot": p["index"] + 1, "start": p["start"], "end": p["end"],
                "src_start": p["src_start"], "src_end": p["src_end"], "flags": p["flags"],
                "layout": p["layout"], "subject": p["subject"], "n_faces": p["n_faces"],
                "confidence": p["confidence"], "still": f"stills/shot_{p['index']:03d}.jpg",
            } for p in flagged],
        }
        write_json(out_dir / "flags.json", flags_doc)
        write_json(out_dir / "plan.json", {"job": job, "source_info": info, "segments": segments,
                                           "picture": picture, "window": window, "layout": style["layout"],
                                           "shots": plans, "asr": asr_meta, "xml_check": xml_check})

    total = round(sum(timer.steps.values()), 2)
    dur = n_frames / fps
    timing = {"clip_seconds": round(dur, 2), "steps": timer.steps, "total": total,
              "realtime_factor": round(total / dur, 2), "asr": asr_meta}
    write_json(out_dir / "timing.json", timing)
    if not args.keep_work:
        (work / "clip.wav").unlink(missing_ok=True)
    chat_preview = out_dir / "preview_chat.mp4"
    result = {"slug": slug, "out_dir": str(out_dir), "preview": str(out_dir / "preview.mp4"),
              "preview_chat": str(chat_preview) if chat_preview.exists() else None,
              "xml": str(xml_path), "srt": str(srt_path), "flags": str(out_dir / "flags.json"),
              "shots": len(plans), "needs_review": len(flagged), "by_flag": dict(by_flag),
              "subtitles": lines["stats"], "xml_check": xml_check, "timing": timing,
              "source_warning": source_warning}
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_argument_group("what to cut")
    g.add_argument("--memo", action="append", help='memo line: "영상명 12:30-13:05 제목" (repeatable)')
    g.add_argument("--memo-file", help="text file with one memo line per Short")
    g.add_argument("--markers", help="Premiere marker CSV export (ranged markers become jobs)")
    g.add_argument("--marker-filter", help="only markers containing this text, e.g. 쇼츠")
    g.add_argument("--video", help="video file (explicit; overrides 영상명 lookup)")
    g.add_argument("--video-dir", help="folder searched for the memo's 영상명")
    g.add_argument("--start", help="range start (with --video), e.g. 12:30")
    g.add_argument("--end", help="range end, e.g. 13:05")
    g.add_argument("--title", default="", help="title bar text; *노랑* **빨강** markup, ' / ' = line break")
    g.add_argument("--fps", type=float, help="timecode fps for --markers (default: probe the video)")
    o = ap.add_argument_group("options")
    o.add_argument("--out", default="out")
    o.add_argument("--slug", help="output folder name (single job only)")
    o.add_argument("--work-title", help="work name on the bottom bar (default: 영상명)")
    o.add_argument("--work-logo", help="PNG logo of the work for the bottom bar (replaces the text)")
    o.add_argument("--cues", help="cue JSON with word timestamps on the source timeline")
    o.add_argument("--asr", default="scribe", choices=["scribe", "mlx", "none"],
                   help="used only when --cues is absent")
    o.add_argument("--sub-overrides", help="JSON with break/emphasis word indices chosen by an LLM or a person")
    o.add_argument("--emphasis-file", help="emphasis.json written by `emphasis.py apply|gemini|baseline` (the LLM "
                                           "selection step); word indices only")
    o.add_argument("--emphasis-rule", choices=["learned", "title", "none"],
                   help="fallback when no --emphasis-file / override is given: learned = baseline model trained on "
                        "the channel's Shorts (default), title = words that match title keywords, none")
    o.add_argument("--glossary", help="text file, one term per line, treated like title keywords")
    o.add_argument("--grade", help="named grade from style.json 'grades' applied to the picture (off by default)")
    o.add_argument("--narrator", help="diarised speaker id of the narrator (default: guessed from text)")
    o.add_argument("--layout", default=None, choices=["titled", "full"],
                   help="titled = title bar + picture window + captions; full = full-bleed 9:16")
    o.add_argument("--burned-subs", default="auto", choices=["auto", "avoid", "mask", "off"],
                   help="how to treat subtitles already burned into the source (off for clean masters)")
    o.add_argument("--wide-policy", default="auto", choices=["auto", "fit", "main", "center"],
                   help="two faces too far apart: fit = blurred background, main = follow the main face")
    o.add_argument("--detector", default="auto", choices=["auto", "vision", "yunet"])
    o.add_argument("--style", help="style.json override")
    o.add_argument("--cache-dir", default=None, help="ASR response cache (default: <out>/.cache)")
    o.add_argument("--env-file", action="append", default=[], help=".env file with ELEVENLABS_API_KEY")
    o.add_argument("--xml-center-mode", default="clip", choices=["seq", "clip"])
    o.add_argument("--no-xml-overlay", dest="xml_overlay", action="store_false",
                   help="do not put the title-bar PNG on V2 in the XML")
    o.add_argument("--no-xml-subtitles", dest="xml_subtitles", action="store_false",
                   help="do not put the styled subtitle PNGs on V3 in the XML")
    o.add_argument("--no-preview", action="store_true", help="skip the mp4 render (XML/SRT/flags only)")
    o.add_argument("--keep-work", action="store_true")
    o.add_argument("--reuse", action="store_true",
                   help="same job again (e.g. new --sub-overrides or title): keep the previous framing "
                        "and words, redo only subtitles, render and export")
    args = ap.parse_args()

    load_env(*args.env_file, ".env")
    if args.cache_dir is None:
        args.cache_dir = str(Path(args.out) / ".cache")
    style = load_style(args.style, args.layout)

    try:
        jobs = memo.collect_jobs(args)
    except ValueError as exc:
        ap.error(str(exc))
    if args.start and args.end and args.video:
        jobs.append({"name": args.work_title or "", "segments": [[parse_time(args.start), parse_time(args.end)]],
                     "title": args.title, "raw": "", "source": str(Path(args.video).resolve())})
    if not jobs:
        ap.error("nothing to do: give --memo / --memo-file / --markers / --video+--start+--end")
    missing = [j for j in jobs if not j.get("source")]
    if missing:
        ap.error("could not find the video for: " + "; ".join(j["raw"] for j in missing) +
                 " (use --video or --video-dir)")
    results = []
    for j in jobs:
        if args.title and not j.get("title"):
            j["title"] = args.title
        results.append(run_job(j, args, style))
    if len(results) > 1:
        write_json(Path(args.out) / "batch_result.json", results)


if __name__ == "__main__":
    main()
