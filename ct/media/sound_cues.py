"""Step 5-2 · sound cues per row, for the emotion tags (step 8-4). Local only: no Claude, nothing sent out.

Two measurements on the episode audio (the dialogue track when the video has one):
  - loudness   the loudest 0.3 s of each row against the whole episode (robust z-score): a shout stands out
  - events     a sound-event model (PANNs Cnn14, AudioSet classes, frame by frame) → laughter / whisper / sigh /
               groan / crying / yell probability inside each row
Both are hints, not answers: on a broadcast dialogue track levels are compressed (rows differ by ~1 dB) and
laughter under speech scores low (a test episode: highest laughter 0.34). The emotion step weighs them with the context.

Model file: ~/panns_data/Cnn14_DecisionLevelMax_mAP=0.385.pth (one download, then offline). Missing → loudness only.
jobs/<show>/EPxx/sound_cues.json (cached on the audio and the row times).
"""

import hashlib
import json
import os
import time
from pathlib import Path

import numpy as np

from ct.core.util import dump, load, sha256

VERSION = 1
CHECKPOINT = Path(
    os.path.expanduser("~/panns_data/Cnn14_DecisionLevelMax_mAP=0.385.pth")
)
EVENTS = {
    "laugh": ["Laughter", "Giggle", "Chuckle, chortle", "Snicker", "Belly laugh"],
    "whisper": ["Whispering"],
    "sigh": ["Sigh"],
    "groan": ["Groan"],
    "cry": ["Crying, sobbing"],
    "yell": ["Shout", "Yell", "Screaming"],
}
FPS = 100  # model frames per second
BLOCK_S = 600  # audio fed to the model in 10-minute blocks (memory)
PEAK_WINDOW_S = 0.3
# what counts as worth telling the emotion step (measured on a test episode: 33 rows z≥2, 11 rows laugh≥0.2)
LOUD_Z = 2.0
EVENT_MIN = {
    "laugh": 0.2,
    "whisper": 0.3,
    "sigh": 0.2,
    "groan": 0.3,
    "cry": 0.2,
    "yell": 0.2,
}


def _signature(audio_path, rows):
    times = json.dumps([(r["n"], r["start_ms"], r["end_ms"]) for r in rows])
    return {
        "version": VERSION,
        "audio_sha256": sha256(audio_path),
        "rows": hashlib.sha256(times.encode()).hexdigest()[:16],
        "events_model": CHECKPOINT.name if CHECKPOINT.is_file() else None,
    }


def _loudness(audio, sr, rows):
    def db(x):
        return 20 * np.log10(np.sqrt(np.mean(x**2)) + 1e-9)

    w, hop = int(sr * PEAK_WINDOW_S), int(sr * 0.1)
    peaks = {}
    for r in rows:
        x = audio[int(r["start_ms"] * sr / 1000) : int(r["end_ms"] * sr / 1000)]
        if len(x) >= w:
            peaks[r["n"]] = max(db(x[i : i + w]) for i in range(0, len(x) - w + 1, hop))
    if not peaks:
        return {}
    v = np.array(list(peaks.values()))
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med))) * 1.4826 or 1.0
    return {n: round((p - med) / mad, 2) for n, p in peaks.items()}


def _events(audio, sr, log):
    """Frame-level probabilities {name: array} for the EVENTS groups, or None when the model is not there."""
    if not CHECKPOINT.is_file():
        log("  소리 종류 모델이 없어 음량만 봐요 (~/panns_data)")
        return None
    import torch
    import torchaudio.functional as F
    from panns_inference import SoundEventDetection, labels

    sed = SoundEventDetection(checkpoint_path=str(CHECKPOINT), device="cpu")
    index = {label: i for i, label in enumerate(labels)}
    columns = {k: [index[c] for c in names] for k, names in EVENTS.items()}
    parts = {k: [] for k in EVENTS}
    for a in range(0, len(audio), sr * BLOCK_S):
        block = F.resample(
            torch.from_numpy(audio[a : a + sr * BLOCK_S]), sr, 32000
        ).numpy()[None, :]
        out = sed.inference(block)[0]
        for k, cols in columns.items():
            parts[k].append(out[:, cols].max(axis=1).astype(np.float16))
    return {k: np.concatenate(v) for k, v in parts.items()}


def compute(job, rows, audio_path, log=print):
    """{n: {"loud": z, "laugh": p, ...}} for every row with audio (cached)."""
    job = Path(job)
    path = job / "sound_cues.json"
    signature = _signature(audio_path, rows)
    cached = load(path)
    if cached and cached.get("signature") == signature:
        return {int(n): v for n, v in cached["rows"].items()}
    import soundfile as sf

    began = time.monotonic()
    audio, sr = sf.read(str(audio_path), dtype="float32")
    loud = _loudness(audio, sr, rows)
    events = _events(audio, sr, log)
    cues = {}
    for r in rows:
        cue = {}
        if r["n"] in loud:
            cue["loud"] = loud[r["n"]]
        if events:
            a, b = r["start_ms"] * FPS // 1000, max(
                r["end_ms"] * FPS // 1000, r["start_ms"] * FPS // 1000 + 1
            )
            for k, frames in events.items():
                cue[k] = round(
                    (
                        float(frames[a:b].max())
                        if b <= len(frames) and a < len(frames)
                        else 0.0
                    ),
                    2,
                )
        cues[r["n"]] = cue
    dump(
        path,
        {
            "signature": signature,
            "seconds": round(time.monotonic() - began, 1),
            "rows": cues,
        },
    )
    return cues


def hint(cue):
    """Short Korean hint for the emotion prompt, or "" when nothing stands out."""
    parts = []
    if cue.get("loud", 0) >= LOUD_Z:
        parts.append(f"큰소리(z{cue['loud']:.1f})")
    names = {
        "laugh": "웃음기",
        "whisper": "속삭임",
        "sigh": "한숨",
        "groan": "신음",
        "cry": "울음",
        "yell": "고함",
    }
    for k, low in EVENT_MIN.items():
        if cue.get(k, 0) >= low:
            parts.append(f"{names[k]} {cue[k]:.2f}")
    return ", ".join(parts)


def summary(cues):
    return {
        "rows": len(cues),
        "loud": sum(c.get("loud", 0) >= LOUD_Z for c in cues.values()),
        **{
            k: sum(c.get(k, 0) >= low for c in cues.values())
            for k, low in EVENT_MIN.items()
        },
    }
