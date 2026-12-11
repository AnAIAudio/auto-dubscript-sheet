"""6단계. 음성으로 화자를 추정한다.

각 행에서 실제 발화 구간과 템플릿 시간 구간의 ECAPA 벡터를 평균내고, 회차 평균을 빼 방송 음향 채널의 차이를 보정한다. 등록한 출연자 중심 벡터와
비교한 뒤 등록 클립과 이번 회차의 확실한 행을 모아 kNN으로 다시 점수를 매긴다.

시험 회차의 미검증 기준 시트 대비 전체 정확도는 약 79%, 가장 확실한 약 740개 행은 약 95%였다. 음성만으로 가이드·현지인과 출연자를 안정적으로
구별하기 어려워 여기서는 후보를 제시하고 7단계에서 대사 내용과 음성 단서로 확정한다. 최종 임계값은 6-1단계에서 만든 정답 100행에서 구한다.
"""

import hashlib
import json
from pathlib import Path

import numpy as np

from ct.core.util import dump, load
from ct.shows import show
from ct.speakers.voice import Embedder, load_audio

K = 15
BANK_TOP, BANK_MARGIN = 0.35, 0.08  # kNN 참조 자료에 넣을 만큼 신뢰도가 높은 행
AUTO_MARGIN = 0.21  # 자동 판정에 필요한 kNN 득표 차이. 시험 회차 약 700행에서 기준표 대비 약 95%를 기록한 잠정값이다.
MID_MARGIN = 0.10  # 시험 회차 기준표 대비 누적 정확도 약 90%
MAYBE_NON_CAST = (
    0.05  # 가장 가까운 출연자 중심 벡터 점수도 이 값보다 낮으면 출연자가 아닐 수 있다.
)


def _norm(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def row_spans(rows):
    template = [
        [r["start_ms"] + r["offset_ms"], r["end_ms"] + r["offset_ms"]] for r in rows
    ]
    speech = [r["speech_span_ms"] or t for r, t in zip(rows, template)]
    return speech, template


def row_vectors(job, rows, log=print):
    """정확한 발화 구간과 오디오를 기준으로 캐시해 재실행 시 다시 계산하지 않는다."""
    speech, template = row_spans(rows)
    audio_meta = load(Path(job) / "audio.json")
    key = hashlib.sha256(
        json.dumps([audio_meta["audio_sha256"], speech, template]).encode()
    ).hexdigest()[:16]
    cache = Path(job) / f"vectors_{key}.npz"
    if cache.is_file():
        return np.load(cache)["rows"]
    audio = load_audio(Path(job) / "audio.flac")
    embedder = Embedder()
    log("  목소리 벡터 계산 (1/2 말한 구간)")
    a = embedder.embed(audio, speech, progress=lambda d, t: log(f"    {d}/{t}"))
    log("  목소리 벡터 계산 (2/2 템플릿 구간)")
    b = embedder.embed(audio, template, progress=lambda d, t: log(f"    {d}/{t}"))
    vectors = _norm(a + b)
    np.savez(cache, rows=vectors)
    return vectors


DIM = 192


def enrolled_vectors():
    """등록 시 저장한 클립 벡터와 학습 견본을 반환한다. 등록 음성이 없는 작품은 빈 배열을 반환한다."""
    path = show.voices() / "centroids.npz"
    if path.is_file():
        data = np.load(path)
        vectors, labels = data["clip_vectors"], data["clip_labels"]
    else:
        vectors, labels = np.zeros((0, DIM), dtype=np.float32), np.zeros(
            0, dtype=np.int64
        )
    learned = show.voices() / "learned.npz"
    if learned.is_file():  # 검토자가 화면에서 확인하거나 고친 대사
        extra = np.load(learned)
        if len(extra["labels"]):
            vectors = np.concatenate([vectors, extra["vectors"]])
            labels = np.concatenate([labels, extra["labels"]])
    return vectors, labels, load(show.voices() / "enrolled.json", {})


def classify(rows_v, enroll_v, enroll_labels):
    """회차 평균을 뺀 뒤 (중심 벡터 점수, kNN 득표)를 반환한다."""
    mean = rows_v.mean(axis=0)
    R, E = _norm(rows_v - mean), _norm(enroll_v - mean)
    # 미등록 출연자는 영벡터를 사용한다. 음성으로 추정하지 않고 대사 내용으로 판정한다.
    centroids = _norm(
        np.stack(
            [
                (
                    E[enroll_labels == k].mean(axis=0)
                    if np.any(enroll_labels == k)
                    else np.zeros(R.shape[1])
                )
                for k in range(len(show.cast()))
            ]
        )
    )
    scores = R @ centroids.T
    ranked = np.sort(scores, axis=1)
    guess = scores.argmax(axis=1)
    confident = np.where(
        (ranked[:, -1] >= BANK_TOP) & (ranked[:, -1] - ranked[:, -2] >= BANK_MARGIN)
    )[0]
    bank = np.concatenate([E, R[confident]])
    labels = np.concatenate([enroll_labels, guess[confident]])
    sims = R @ bank.T
    for i, row in enumerate(confident):  # 자기 자신의 행에는 투표하지 않는다.
        sims[row, len(E) + i] = -np.inf
    nearest = np.argsort(-sims, axis=1)[:, :K]
    near_sims = np.take_along_axis(sims, nearest, axis=1)
    near_sims = np.where(
        np.isfinite(near_sims), near_sims, 0.0
    )  # 참조 자료가 적으면 제외 표시한 자기 자신이 결과에 다시 포함될 수 있다.
    votes = (
        np.stack(
            [
                (near_sims * (labels[nearest] == k)).sum(axis=1)
                for k in range(len(show.cast()))
            ],
            axis=1,
        )
        / K
    )
    return scores, votes


GUEST_LEAD = (
    0.12  # 게스트 음성 점수는 모든 출연자 및 다른 게스트보다 이 값 이상 높아야 한다.
)


def _guest_scores(job, attached, rows_v):
    """화자가 확실한 행으로 이번 회차의 게스트 음성을 구성한다(jobs/<show>/EPxx/guest_voices.json의 {"GUEST 1": [행
    번호], ...}).
    게스트는 회차마다 달라 작품 공통 음성 자료에는 넣지 않는다.
    """
    spec = load(Path(job) / "guest_voices.json", {})
    spec = {code: ns for code, ns in spec.items() if not code.startswith("_") and ns}
    if not spec:
        return None
    index = {row["n"]: i for i, row in enumerate(attached)}
    spec = {code: [index[n] for n in ns if n in index] for code, ns in spec.items()}
    spec = {
        code: idx for code, idx in spec.items() if idx
    }  # 행 번호가 바뀌었으면 오류 없이 건너뛴다.
    if not spec:
        return None
    R = _norm(rows_v - rows_v.mean(axis=0))
    codes = sorted(spec)
    centroids = _norm(np.stack([R[spec[c]].mean(axis=0) for c in codes]))
    return codes, R @ centroids.T


def _no_voices(job, attached, enrolled):
    results = [
        {
            "n": row["n"],
            "voice_guess": "",
            "level": "low",
            "margin": 0.0,
            "votes": {},
            "centroid_scores": {},
            "flags": [
                f
                for f, src in (("song", "song"), ("no_transcript", "no_speech"))
                if src in row["flags"]
            ],
        }
        for row in attached
    ]
    summary = {
        "rows": len(results),
        "levels": {"auto": 0, "mid": 0, "low": len(results)},
        "voice_guess": {},
        "maybe_non_cast": 0,
        "enrolled_provisional": True,
        "no_voices": True,
        "params": {},
    }
    dump(Path(job) / "speakers.json", {"summary": summary, "rows": results})
    return results, summary


def identify(job, attached, log=print):
    calibration = load(
        show.voices() / "calibration.json", {}
    )  # 학습 검증에서 검토 완료 행으로 다시 맞춘 임계값
    auto_margin = calibration.get("auto_margin") or AUTO_MARGIN
    mid_margin = calibration.get("mid_margin") or MID_MARGIN
    rows_v = row_vectors(job, attached, log)
    enroll_v, enroll_labels, enrolled = enrolled_vectors()
    members = {int(k) for k in set(enroll_labels.tolist())}
    if len(members) < 2:
        # 신규 작품이거나 한 사람만 등록된 경우(예: 한 사람의 이름표만 발견됨)에는 모든 행이 그 사람과
        # 큰 점수 차이로 일치하게 된다. 이 경우 음성 추정을 쓰지 않고 대사 내용으로 모든 행을 판정한다.
        return _no_voices(job, attached, enrolled)
    # 미등록자는 가장 비슷한 출연자로 오인되므로 전원이 등록될 때까지 자동 확정하지 않는다.
    partial = len(members) < len(show.cast())
    scores, votes = classify(rows_v, enroll_v, enroll_labels)
    guests = _guest_scores(job, attached, rows_v)
    results = []
    for i, (row, s, v) in enumerate(zip(attached, scores, votes)):
        order = np.argsort(-v)
        best, margin = show.cast()[int(order[0])], float(v[order[0]] - v[order[1]])
        level = (
            "auto"
            if margin >= auto_margin
            else "mid" if margin >= mid_margin else "low"
        )
        if partial and level == "auto":
            level = "mid"
        guest_votes = {}
        if guests:
            codes, g = guests
            guest_votes = {c: round(float(x), 3) for c, x in zip(codes, g[i])}
            order_g = np.argsort(-g[i])
            lead = float(
                g[i][order_g[0]]
                - max(float(s.max()), float(g[i][order_g[1]]) if len(codes) > 1 else -1)
            )
            if (
                lead >= GUEST_LEAD
            ):  # 어느 출연자나 다른 게스트보다 이번 회차의 해당 게스트 음성과 가깝다.
                best, margin = codes[int(order_g[0])], lead
                level = "auto" if lead >= 2 * GUEST_LEAD else "mid"
        flags = []
        if "song" in row["flags"]:
            flags.append("song")
        if float(s.max()) < MAYBE_NON_CAST:
            flags.append("maybe_non_cast")
        if "no_speech" in row["flags"]:
            flags.append("no_transcript")
        results.append(
            {
                "n": row["n"],
                "voice_guess": best,
                "level": level,
                "margin": round(margin, 3),
                "votes": {
                    **{c: round(float(x), 3) for c, x in zip(show.cast(), v)},
                    **guest_votes,
                },
                "centroid_scores": {
                    c: round(float(x), 3) for c, x in zip(show.cast(), s)
                },
                "flags": flags,
            }
        )
    summary = {
        "rows": len(results),
        "levels": {
            level: sum(r["level"] == level for r in results)
            for level in ("auto", "mid", "low")
        },
        "voice_guess": {
            c: sum(r["voice_guess"] == c for r in results) for c in show.cast()
        },
        "maybe_non_cast": sum("maybe_non_cast" in r["flags"] for r in results),
        "enrolled_provisional": enrolled.get("provisional", False),
        "enrolled_members": sorted(
            {show.cast()[int(k)] for k in set(enroll_labels.tolist())}
        ),
        "params": {
            "K": K,
            "AUTO_MARGIN": auto_margin,
            "MID_MARGIN": mid_margin,
            "MAYBE_NON_CAST": MAYBE_NON_CAST,
            "calibrated": bool(calibration),
        },
    }
    dump(Path(job) / "speakers.json", {"summary": summary, "rows": results})
    return results, summary
