# Barrage Finance AI Virtual Studio

A local workflow that turns a real recorded talking-head clip into one that matches a chosen
studio reference, while keeping your real face, voice, lip movements and timing.

- **FFmpeg** does inspection, the test cut, original-audio remux and the 1080×1920 export.
- The **scene change** comes from either:
  - a video-to-video provider (Runway Aleph / Higgsfield Genjutsu). You upload the prepared
    clip yourself after approving the cost, then import the result with `finalize`, or
  - the **local composite** path: it keeps you and your clothes and replaces only the room.
    It cannot change the outfit or the chair.

Nothing is uploaded by these scripts. `input/`, `output/`, `references/` and `models/` are
git-ignored because this repository is public. Keep your clips and reference images there.

## Setup

```bash
# FFmpeg 6+ required
pip install -r requirements-composite.txt          # only for the composite path
# Linux only: sudo apt-get install libegl1 libgles2
mkdir -p models && curl -L -o models/selfie_multiclass_256x256.tflite \
  https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite
# put the reference images in references/
```

## Steps

```bash
python3 studio.py references                        # list presets + output/references/reference_selector.png
python3 studio.py inspect input/test.mp4 --frames output/review
python3 studio.py prepare input/test.mp4 --preset warm-portrait --start 0 --duration 8 [--mode background] [--dry-run]
# -> output/<job>/ test_source.mp4, first_frame.png, reference_9x16.png, provider_prompt.txt, original_audio.wav

# A) provider result, downloaded manually:
python3 studio.py finalize output/<job> --generated ~/Downloads/result.mp4 --provider runway --gesture-times 3.2
# B) local composite (room only):
python3 studio.py composite output/<job> [--plate empty_room.png] --gesture-times 3.2
```

`finalize` always throws away the provider's audio and puts back the original. It resamples to the
source FPS and exports H.264/AAC 1080×1920. It writes `result_vNNN.mp4`, a source-vs-result
`compare_vNNN.png` and a record of each version in `job.json`. A result shorter than the source
is refused (no silent stretching or padding) unless you pass `--allow-short`.

## Presets

`presets.json` holds the 9:16 crop, set, seat, wardrobe and what to avoid (gear) for each reference.
References that show a person (`has_person: true`) are framing/wardrobe targets only. `composite`
refuses to use them as a background so the reference person never appears behind you.
For those, generate an empty-room plate first and pass `--plate`.
