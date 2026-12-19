"""Conservative local compositing: keep the real person (and what they hold or sit
against in front of them), replace the room with an empty plate.

Per frame: MediaPipe multiclass selfie segmentation -> person matte, temporal
smoothing (EMA) to stop edge flicker, light feathering, optional plate blur for
depth of field, and a partial color match of the person toward the plate.

Limits (honest): it cannot change clothing or the chair. Parts of the chair
behind you that are outside the person matte get replaced by the plate, so a
plain chair hidden behind your body works best; a big visible chair may be cut.
Runs fully locally; nothing is uploaded.
"""
import subprocess
from pathlib import Path

import cv2
import numpy as np

W, H = 1080, 1920


def _segmenter(model):
    from mediapipe.tasks.python import BaseOptions, vision
    if not Path(model).exists():
        raise RuntimeError(
            f"Segmentation model missing: {model}\nDownload it once:\n  curl -L -o {model} "
            "https://storage.googleapis.com/mediapipe-models/image_segmenter/"
            "selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite")
    opts = vision.ImageSegmenterOptions(
        base_options=BaseOptions(model_asset_path=str(model)),
        running_mode=vision.RunningMode.VIDEO, output_confidence_masks=True)
    return vision.ImageSegmenter.create_from_options(opts)


def _color_match(fg, plate, matte, strength):
    """Shift the person's LAB mean/std a little toward the plate's ambient light."""
    if strength <= 0:
        return fg
    lab_f = cv2.cvtColor(fg, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_p = cv2.cvtColor(plate, cv2.COLOR_BGR2LAB).astype(np.float32)
    m = matte > 0.5
    if m.sum() < 1000:
        return fg
    out = lab_f.copy()
    for c in (1, 2):  # chroma only: keep the person's own brightness and skin detail
        fm = lab_f[..., c][m].mean()
        pm = lab_p[..., c].mean()
        target = fm + (pm - fm) * strength
        out[..., c] = lab_f[..., c] - fm + target
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def run(src, plate, out, model, blur=6.0, color=0.35, smooth=0.6, keep_bottom=0.0, erode=2):
    import mediapipe as mp
    seg = _segmenter(model)
    plate_img = cv2.imread(str(plate))
    if plate_img is None:
        raise RuntimeError(f"Cannot read plate image: {plate}")
    ph, pw = plate_img.shape[:2]
    s = max(W / pw, H / ph)
    plate_img = cv2.resize(plate_img, (round(pw * s), round(ph * s)), interpolation=cv2.INTER_LANCZOS4)
    y0, x0 = (plate_img.shape[0] - H) // 2, (plate_img.shape[1] - W) // 2
    plate_img = plate_img[y0:y0 + H, x0:x0 + W]
    if blur > 0:
        plate_img = cv2.GaussianBlur(plate_img, (0, 0), blur)
    plate_f = plate_img.astype(np.float32)

    # rows kept from the real video (e.g. the table you lean on), with a soft 24 px edge
    keep = np.zeros((H, 1), np.float32)
    if keep_bottom > 0:
        y = int(H * (1 - keep_bottom))
        keep[y:] = 1.0
        ramp = np.linspace(0, 1, 24, dtype=np.float32)[:, None]
        keep[max(y - 24, 0):y] = ramp[-(y - max(y - 24, 0)):]
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode + 1, 2 * erode + 1)) if erode else None

    cap = cv2.VideoCapture(str(src))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    enc = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
         "-r", f"{fps}", "-i", "-", "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "14",
         "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    prev = None
    i = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame.shape[1] != W or frame.shape[0] != H:
                frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = seg.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb),
                                        int(i * 1000 / fps))
            # class 0 = background; person = 1 - background confidence
            matte = 1.0 - res.confidence_masks[0].numpy_view().astype(np.float32)
            matte = cv2.resize(matte, (W, H), interpolation=cv2.INTER_LINEAR)
            if prev is not None:
                matte = smooth * prev + (1 - smooth) * matte
            prev = matte
            m = np.clip((matte - 0.45) / 0.3, 0, 1)  # tighten the soft ramp
            if kernel is not None:
                m = cv2.erode(m, kernel)  # pull the edge in: removes the dark halo of the old room
            m = cv2.GaussianBlur(m, (0, 0), 1.5)
            m = np.maximum(m, keep)[..., None]
            fg = _color_match(frame, plate_img, m[..., 0], color).astype(np.float32)
            comp = fg * m + plate_f * (1 - m)
            enc.stdin.write(np.clip(comp, 0, 255).astype(np.uint8).tobytes())
            i += 1
    finally:
        cap.release()
        enc.stdin.close()
        enc.wait()
        seg.close()
    if i == 0:
        raise RuntimeError(f"No frames read from {src}")
    return out
