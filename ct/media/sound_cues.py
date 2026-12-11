"""5-2단계. 감정 태그(8-4단계)에 쓸 대사별 음향 단서를 로컬에서 계산한다. Claude를 호출하거나 오디오를 전송하지 않는다.

회차 오디오(대사 트랙이 있으면 해당 트랙)에서 두 가지를 측정한다.
- 음량: 각 대사에서 가장 큰 0.3초 구간을 회차 전체와 비교한 강건 z 점수로 외침 등을 찾는다.
- 소리 종류: PANNs Cnn14로 AudioSet 분류별 확률을 프레임마다 구해 웃음·속삭임·한숨·신음·울음·고함을 추정한다.
방송 음성은 압축되어 대사 간 음량 차이가 약 1 dB이고, 말에 겹친 웃음 점수도 낮다(시험 회차 최고 0.34). 감정 단계에서 이 단서를 문맥과 함께
판단한다.

모델은 ~/panns_data/Cnn14_DecisionLevelMax_mAP=0.385.pth를 사용한다. 한 번 내려받으면 오프라인으로 쓸 수 있고,
없으면 음량만 계산한다. 오디오와 대사 시간을 기준으로 jobs/<show>/EPxx/sound_cues.json에 결과를 캐시한다.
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
FPS = 100  # 모델의 초당 프레임 수
BLOCK_S = 600  # 메모리 사용량을 줄이기 위해 오디오를 10분씩 모델에 입력한다.
PEAK_WINDOW_S = 0.3
# 감정 단계에 전달할 기준. 시험 회차에서 33개 행이 z≥2, 11개 행이 웃음 확률≥0.2였다.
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
    """EVENTS 그룹의 프레임별 확률을 {이름: 배열}로 반환한다. 모델이 없으면 None이다."""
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
    """오디오가 있는 행별로 {n: {"loud": z, "laugh": p, ...}}를 계산해 캐시한다."""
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
    """감정 프롬프트에 넣을 짧은 한국어 단서. 두드러진 소리가 없으면 빈 문자열이다."""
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
