#!/usr/bin/env python3
"""Barrage Finance AI Virtual Studio: local CLI.

FFmpeg does the media work (inspection, test clip, original audio, export).
The scene change itself is done by a video-to-video provider (manual import)
or by the conservative local compositing path (composite.py).

Nothing is uploaded anywhere by this script.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRESETS = json.loads((HERE / "presets.json").read_text())["presets"]
REF_W, REF_H = 1672, 941
CROP_W = round(REF_H * 9 / 16)  # 529
OUT_W, OUT_H = 1080, 1920

BASE_PROMPT = (
    "Edit the supplied real talking-head video to match the selected design reference. "
    "Replace the surrounding room, chair and visible wardrobe with the set, seat and outfit "
    "from the reference. Match the reference's camera composition, warm professional lighting, "
    "colors, textures and realistic depth of field, adjusted to the source pose. Keep the "
    "speaker's exact identity, face, hair, beard, skin tone, posture, gestures, blinking, lip "
    "motion, timing and natural expressions. Maintain fixed camera geometry and coherent "
    "shadows, cloth and chair contact across all frames. No duplicated people, face changes, "
    "mouth drift, flicker, malformed hands, added words, or text. Retain the original spoken "
    "audio and timing."
)


class StudioError(Exception):
    pass


# ---------------------------------------------------------------- helpers
def run(cmd, dry=False, capture=False):
    printable = " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd)
    if dry:
        print("[dry-run]", printable)
        return ""
    try:
        res = subprocess.run(cmd, check=True, text=True,
                             stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                             stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise StudioError(f"{cmd[0]} is not installed. Install FFmpeg (it includes ffprobe).")
    except subprocess.CalledProcessError as e:
        tail = "\n".join((e.stderr or "").strip().splitlines()[-12:])
        raise StudioError(f"Command failed: {printable}\n{tail}")
    return res.stdout if capture else ""


def probe(path):
    path = Path(path)
    if not path.exists():
        raise StudioError(f"File not found: {path}")
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
               "-show_streams", str(path)], capture=True)
    data = json.loads(out)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = [s for s in data["streams"] if s["codec_type"] == "audio"]
    if v is None:
        raise StudioError(f"No video stream in {path}")
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    rot = int(v.get("tags", {}).get("rotate", rot))
    w, h = int(v["width"]), int(v["height"])
    dw, dh = (h, w) if abs(rot) % 180 == 90 else (w, h)
    afr = Fraction(v.get("avg_frame_rate", "0/1") or "0/1")
    rfr = Fraction(v.get("r_frame_rate", "0/1") or "0/1")
    fps = afr if afr else rfr
    return {
        "path": str(path),
        "duration": float(data["format"].get("duration", v.get("duration", 0)) or 0),
        "width": w, "height": h, "rotation": rot,
        "display_width": dw, "display_height": dh,
        "fps": float(fps) if fps else 0.0,
        "fps_fraction": f"{fps.numerator}/{fps.denominator}" if fps else "0/1",
        "variable_fps": bool(afr and rfr and abs(float(afr) - float(rfr)) > 0.01),
        "video_codec": v.get("codec_name"),
        "pix_fmt": v.get("pix_fmt"),
        "frames": int(v.get("nb_frames", 0) or 0),
        "audio_streams": [{"codec": s.get("codec_name"), "channels": s.get("channels"),
                           "sample_rate": s.get("sample_rate"),
                           "duration": float(s.get("duration", 0) or 0)} for s in a],
    }


def standard_fps(f):
    """Snap a phone's measured average (e.g. 29.9988) to the nearest standard rate."""
    std = {"24000/1001": 23.976, "24/1": 24, "25/1": 25, "30000/1001": 29.97, "30/1": 30,
           "50/1": 50, "60000/1001": 59.94, "60/1": 60}
    if not f:
        return "30/1"
    best = min(std, key=lambda k: abs(std[k] - f))
    return best if abs(std[best] - f) < 0.1 else str(Fraction(f).limit_denominator(1001))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def preset_or_fail(name):
    if name not in PRESETS:
        raise StudioError(f"Unknown preset '{name}'. Run: studio.py references")
    return PRESETS[name]


def reference_crop(preset, refs_dir, out_png, width=OUT_W, height=OUT_H):
    """9:16 crop of a reference, scaled to the output size (look target / plate)."""
    src = Path(refs_dir) / preset["file"]
    if not src.exists():
        raise StudioError(f"Reference image missing: {src}")
    x = max(0, min(preset["crop_x"], REF_W - CROP_W))
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
         f"crop={CROP_W}:{REF_H}:{x}:0,scale={width}:{height}:flags=lanczos",
         "-frames:v", "1", str(out_png)])
    return out_png


def provider_prompt(preset, mode):
    if mode == "background":
        body = (
            "Replace only the room behind the speaker with this set: " + preset["set"] + ". "
            "Keep the speaker, their clothing and their chair exactly as filmed. Keep the speaker's "
            "exact identity, face, hair, beard, skin tone, gestures, blinking, lip motion and timing. "
            "Fixed camera, warm professional lighting, realistic depth of field. "
            "No duplicated people, no added text or logos, no flicker."
        )
    else:
        body = BASE_PROMPT
        body += " Set: " + preset["set"] + "."
        body += " Seat: " + preset["seat"] + "."
        if preset.get("wardrobe"):
            body += " Wardrobe: " + preset["wardrobe"] + "."
    body += " Do not show: " + preset["avoid"] + "."
    return body


def job_path(job):
    p = Path(job)
    if p.is_file():
        p = p.parent
    if not (p / "job.json").exists():
        raise StudioError(f"Not a job folder (no job.json): {p}")
    return p


def load_job(job):
    p = job_path(job)
    return p, json.loads((p / "job.json").read_text())


def save_job(p, data):
    (p / "job.json").write_text(json.dumps(data, indent=2))


def compare_sheet(src, result, out_png, times, dry=False):
    """Source (left) vs result (right) at the given times, stacked vertically."""
    tiles = []
    tmp = Path(out_png).with_suffix("")
    tmp.mkdir(parents=True, exist_ok=True)
    for i, t in enumerate(times):
        for tag, f in (("src", src), ("res", result)):
            o = tmp / f"{i:02d}_{tag}.png"
            run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(f), "-frames:v", "1",
                 "-vf", "scale=360:640:force_original_aspect_ratio=decrease,pad=360:640:(ow-iw)/2:(oh-ih)/2,"
                 f"drawtext=text='{tag} {t:.2f}s':x=8:y=8:fontsize=22:fontcolor=white:box=1:boxcolor=black@0.6",
                 str(o)], dry=dry)
            tiles.append(o)
    if dry:
        return
    inputs = []
    for t in tiles:
        inputs += ["-i", str(t)]
    n = len(times)
    layout = "|".join(f"{c * 360}_{r * 640}" for r in range(n) for c in range(2))
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex",
         f"xstack=inputs={2 * n}:layout={layout}", "-frames:v", "1", str(out_png)])
    shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------- commands
def cmd_references(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tiles = []
    for i, (name, p) in enumerate(PRESETS.items(), 1):
        tag = "PERSON: framing/wardrobe only" if p["has_person"] else "set / plate"
        print(f"{i:>2}. {name:<24} {p['label']}  [{tag}]")
        if not args.no_images:
            o = out / f"{i:02d}_{name}.png"
            reference_crop(p, args.refs, o, 270, 480)
            lab = out / f"{i:02d}_{name}_lab.png"
            run(["ffmpeg", "-y", "-v", "error", "-i", str(o), "-vf",
                 f"drawtext=text='{i} {name}':x=6:y=6:fontsize=18:fontcolor=white:box=1:boxcolor=black@0.6",
                 str(lab)])
            o.unlink()
            tiles.append(lab)
    if tiles:
        cols = 5
        inputs = sum((["-i", str(t)] for t in tiles), [])
        layout = "|".join(f"{(k % cols) * 270}_{(k // cols) * 480}" for k in range(len(tiles)))
        sheet = out / "reference_selector.png"
        run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex",
             f"xstack=inputs={len(tiles)}:layout={layout}:fill=black", "-frames:v", "1", str(sheet)])
        for t in tiles:
            t.unlink()
        print(f"\nSelector sheet: {sheet}")


def cmd_inspect(args):
    info = probe(args.video)
    print(json.dumps(info, indent=2))
    warn = []
    if info["display_width"] / max(info["display_height"], 1) > 0.6:
        warn.append("Not portrait 9:16: the export will crop the sides to fill 1080x1920.")
    if info["display_height"] < 1920:
        warn.append(f"Height {info['display_height']} < 1920: export will be upscaled.")
    if info["variable_fps"]:
        warn.append("Variable frame rate (normal for iPhone): the test clip is converted to constant FPS.")
    if not info["audio_streams"]:
        warn.append("No audio stream found.")
    if info["duration"] > 15:
        warn.append("Longer than 15 s: pick a 5-10 s window with --start/--duration for the first test.")
    for w in warn:
        print("note:", w)
    if args.frames:
        out = Path(args.frames)
        out.mkdir(parents=True, exist_ok=True)
        d = info["duration"]
        for i, t in enumerate([0, d * 0.25, d * 0.5, d * 0.75, max(d - 0.1, 0)]):
            run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", args.video,
                 "-frames:v", "1", str(out / f"frame_{i}_{t:05.2f}s.png")])
        print(f"Review frames: {out}")


def cmd_prepare(args):
    preset = preset_or_fail(args.preset)
    info = probe(args.video)
    start = args.start
    dur = min(args.duration, max(info["duration"] - start, 0))
    if dur <= 0.5:
        raise StudioError("The chosen window is empty: check --start and --duration.")
    fps = standard_fps(info["fps"])
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    job = Path(args.out) / f"{stamp}_{args.preset}_{args.mode}"
    print(f"Job: {job}\nSource: {args.video} ({info['display_width']}x{info['display_height']}, "
          f"{info['fps']:.3f} fps, {info['duration']:.2f}s)\nWindow: {start:.2f}s + {dur:.2f}s, preset "
          f"{args.preset}, mode {args.mode}")
    if not args.dry_run:
        job.mkdir(parents=True)
    vf = (f"scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
          f"crop={OUT_W}:{OUT_H},setsar=1")
    seek = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(args.video)]
    # 1) test clip at 1080x1920, constant fps, original audio as AAC: this is the upload file
    run(["ffmpeg", "-y", "-v", "error", *seek, "-vf", vf, "-r", fps, "-fps_mode", "cfr",
         "-c:v", "libx264", "-preset", "slow", "-crf", "14", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(job / "test_source.mp4")],
        dry=args.dry_run)
    # 2) original audio, untouched sample-wise (PCM), for the final remux
    if info["audio_streams"]:
        run(["ffmpeg", "-y", "-v", "error", *seek, "-vn", "-c:a", "pcm_s24le",
             str(job / "original_audio.wav")], dry=args.dry_run)
    # 3) first frame (for the edited first-frame target) and review frames
    run(["ffmpeg", "-y", "-v", "error", "-i", str(job / "test_source.mp4"), "-frames:v", "1",
         str(job / "first_frame.png")], dry=args.dry_run)
    # 4) the look target crop of the chosen reference
    if not args.dry_run:
        reference_crop(preset, args.refs, job / "reference_9x16.png")
    else:
        print(f"[dry-run] crop reference {preset['file']} -> reference_9x16.png")
    prompt = provider_prompt(preset, args.mode)
    if args.dry_run:
        print("\nProvider prompt:\n" + prompt)
        return
    (job / "provider_prompt.txt").write_text(prompt + "\n")
    t = probe(job / "test_source.mp4")
    data = {
        "created": stamp, "preset": args.preset, "mode": args.mode,
        "source": {"path": str(Path(args.video).resolve()), "sha256": sha256(args.video),
                   "start": start, "duration": dur, "probe": info},
        "test_source": {"duration": t["duration"], "fps": t["fps_fraction"], "frames": t["frames"]},
        "has_audio": bool(info["audio_streams"]),
        "versions": [],
    }
    save_job(job, data)
    print(f"\nReady. Files in {job}:\n  test_source.mp4      upload this to the provider (after approval)\n"
          f"  first_frame.png      edit this into the target look first\n"
          f"  reference_9x16.png   the look target\n  provider_prompt.txt  paste into the provider\n"
          f"  original_audio.wav   kept for the final remux\n"
          f"Then: studio.py finalize {job} --generated <provider_result.mp4>")


def cmd_finalize(args):
    job, data = load_job(args.job)
    gen = probe(args.generated)
    src = job / "test_source.mp4"
    target = data["test_source"]["duration"]
    fps = data["test_source"]["fps"]
    frame = 1 / float(Fraction(fps))
    diff = gen["duration"] - target
    print(f"Generated: {gen['display_width']}x{gen['display_height']} {gen['fps']:.3f} fps "
          f"{gen['duration']:.3f}s (source {target:.3f}s, diff {diff:+.3f}s)")
    if diff < -frame * 1.5 and not args.allow_short:
        raise StudioError(
            f"The provider result is {abs(diff):.2f}s shorter than the source. It will not be stretched "
            "or padded silently. Re-run the provider with the full duration, or pass --allow-short to cut "
            "the original audio to the generated length (the report will say so).")
    if abs(gen["fps"] - float(Fraction(fps))) > 0.05:
        print(f"note: provider FPS {gen['fps']:.3f} differs from source {float(Fraction(fps)):.3f}; "
              "frames are resampled to the source FPS (timing is kept, motion may look slightly different).")
    out_dur = min(target, gen["duration"])
    n = len(data["versions"]) + 1
    out = job / f"result_v{n:03d}.mp4"
    vf = (f"scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
          f"crop={OUT_W}:{OUT_H},setsar=1,fps={fps}")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(args.generated)]
    if data["has_audio"]:
        cmd += ["-i", str(job / "original_audio.wav"), "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "256k"]
    else:
        cmd += ["-map", "0:v:0"]
    cmd += ["-vf", vf, "-t", f"{out_dur:.3f}", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-movflags", "+faststart", str(out)]
    run(cmd, dry=args.dry_run)
    if args.dry_run:
        return
    res = probe(out)
    a = res["audio_streams"][0]["duration"] if res["audio_streams"] else 0
    sheet = job / f"compare_v{n:03d}.png"
    times = [0.05, out_dur * 0.33, out_dur * 0.66, max(out_dur - 0.15, 0)]
    times += [float(t) for t in (args.gesture_times or [])]
    compare_sheet(src, out, sheet, sorted(times))
    report = {
        "version": n, "provider": args.provider, "generated_input": str(Path(args.generated).resolve()),
        "generated_probe": gen, "output": str(out),
        "output_probe": {k: res[k] for k in ("width", "height", "fps_fraction", "duration", "video_codec")},
        "audio": "original audio remuxed; provider audio discarded" if data["has_audio"] else "no audio",
        "audio_duration": a, "duration_diff_vs_source": round(res["duration"] - target, 3),
        "cut_short": diff < -frame * 1.5, "compare_sheet": str(sheet), "notes": args.notes,
    }
    data["versions"].append(report)
    save_job(job, data)
    print(json.dumps(report["output_probe"], indent=2))
    print(f"Audio: {report['audio']} ({a:.3f}s)")
    if report["cut_short"]:
        print("WARNING: the result is shorter than the source; the original audio was cut to match.")
    print(f"Result: {out}\nCompare sheet: {sheet}\nCheck the sheet and play the result before approving.")


def cmd_composite(args):
    job, data = load_job(args.job)
    preset = preset_or_fail(data["preset"])
    plate = args.plate
    if not plate:
        if preset["has_person"]:
            raise StudioError(
                f"Preset '{data['preset']}' has a person in it, so it cannot be a background plate "
                "(the reference person would appear behind you). Give --plate with an empty-room "
                "image generated from this reference, or use a set preset.")
        plate = job / "plate_from_reference.png"
        reference_crop(preset, args.refs, plate)
        print("note: plate cropped straight from the reference; any gear left in the crop stays visible. "
              "An empty, cleaned plate works better.")
    try:
        import composite  # noqa: local module, needs requirements-composite.txt
    except ImportError as e:
        raise StudioError(f"Compositing needs extra packages ({e}). "
                          "Run: pip install -r requirements-composite.txt")
    n = len(data["versions"]) + 1
    raw = job / f"composite_v{n:03d}_video.mp4"
    try:
        composite.run(src=job / "test_source.mp4", plate=Path(plate), out=raw,
                      model=Path(args.model), blur=args.plate_blur, color=args.color_match,
                      smooth=args.smooth, keep_bottom=args.keep_bottom, erode=args.erode)
    except (RuntimeError, OSError) as e:
        hint = (" On Linux, MediaPipe needs libEGL: sudo apt-get install libegl1 libgles2."
                if "libEGL" in str(e) or "libGLES" in str(e) else "")
        raise StudioError(f"Compositing failed: {e}.{hint}")
    args.generated = str(raw)
    args.provider = "local-composite"
    cmd_finalize(args)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refs", default=str(HERE / "references"), help="reference images folder")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("references", help="list presets and make a selector sheet")
    s.add_argument("--out", default=str(HERE / "output" / "references"))
    s.add_argument("--no-images", action="store_true")
    s.set_defaults(fn=cmd_references)

    s = sub.add_parser("inspect", help="ffprobe a source clip and extract review frames")
    s.add_argument("video")
    s.add_argument("--frames", help="folder for review frames")
    s.set_defaults(fn=cmd_inspect)

    s = sub.add_parser("prepare", help="cut the test clip and build a job folder")
    s.add_argument("video")
    s.add_argument("--preset", required=True)
    s.add_argument("--mode", choices=["full", "background"], default="full")
    s.add_argument("--start", type=float, default=0.0)
    s.add_argument("--duration", type=float, default=8.0)
    s.add_argument("--out", default=str(HERE / "output"))
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_prepare)

    def finalize_opts(s):
        s.add_argument("job")
        s.add_argument("--allow-short", action="store_true")
        s.add_argument("--gesture-times", nargs="*", type=float, help="extra compare times (s)")
        s.add_argument("--notes", default="")
        s.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("finalize", help="import a provider result: original audio, 1080x1920, report")
    finalize_opts(s)
    s.add_argument("--generated", required=True, help="video downloaded from the provider")
    s.add_argument("--provider", default="manual")
    s.set_defaults(fn=cmd_finalize)

    s = sub.add_parser("composite", help="conservative local path: keep you+chair, replace the room")
    finalize_opts(s)
    s.add_argument("--plate", help="empty background plate image (no people)")
    s.add_argument("--model", default=str(HERE / "models" / "selfie_multiclass_256x256.tflite"))
    s.add_argument("--plate-blur", type=float, default=6.0, help="background blur (depth of field)")
    s.add_argument("--color-match", type=float, default=0.35, help="0-1 pull of your colors to the set")
    s.add_argument("--smooth", type=float, default=0.6, help="0-0.9 temporal matte smoothing")
    s.add_argument("--keep-bottom", type=float, default=0.0,
                   help="share of the frame height, from the bottom, kept from the real video (a table)")
    s.add_argument("--erode", type=int, default=2, help="pixels to pull the person edge in")
    s.set_defaults(fn=cmd_composite)

    args = ap.parse_args()
    try:
        args.fn(args)
    except StudioError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
