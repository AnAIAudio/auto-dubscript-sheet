"""Step 6 · speaker by voice.

Per row: one ECAPA vector = mean of (transcribed speech span, template window), episode mean removed
(channel compensation for TV audio). Rows are scored against the enrolled cast centroids, then
re-scored with kNN over a bank of enrolment clips + this episode's most confident rows.

Measured on a test episode against the unverified reference sheet: ~79 % overall, ~95 % on the most
confident ~740 rows. Voice alone cannot tell guides/locals from cast reliably, so this step only
suggests; step 7 (content + voice hints) makes the final call. Final thresholds come from the
100-row ground truth (step 6-1).
"""

import hashlib
import json
from pathlib import Path

import numpy as np

from ct.core.util import dump, load
from ct.shows import show
from ct.speakers.voice import Embedder, load_audio

K = 15
BANK_TOP, BANK_MARGIN = 0.35, 0.08  # rows good enough to join the kNN bank
AUTO_MARGIN = 0.21  # kNN vote margin for "auto" (provisional: ≈95 % on ~700 test episode rows vs ref)
MID_MARGIN = 0.10  # ≈90 % cumulative on a test episode ref
MAYBE_NON_CAST = 0.05  # best centroid score below this: maybe not a cast member


def _norm(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def row_spans(rows):
    template = [
        [r["start_ms"] + r["offset_ms"], r["end_ms"] + r["offset_ms"]] for r in rows
    ]
    speech = [r["speech_span_ms"] or t for r, t in zip(rows, template)]
    return speech, template


def row_vectors(job, rows, log=print):
    """Cached by the exact spans and audio, so reruns cost nothing."""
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
    """Clip vectors saved at enrolment time + learned samples. Empty arrays for a show with no voices yet."""
    path = show.voices() / "centroids.npz"
    if path.is_file():
        data = np.load(path)
        vectors, labels = data["clip_vectors"], data["clip_labels"]
    else:
        vectors, labels = np.zeros((0, DIM), dtype=np.float32), np.zeros(
            0, dtype=np.int64
        )
    learned = show.voices() / "learned.npz"
    if learned.is_file():  # lines a person confirmed or corrected in the review screen
        extra = np.load(learned)
        if len(extra["labels"]):
            vectors = np.concatenate([vectors, extra["vectors"]])
            labels = np.concatenate([labels, extra["labels"]])
    return vectors, labels, load(show.voices() / "enrolled.json", {})


def classify(rows_v, enroll_v, enroll_labels):
    """Return (centroid scores, kNN votes) after episode-mean removal."""
    mean = rows_v.mean(axis=0)
    R, E = _norm(rows_v - mean), _norm(enroll_v - mean)
    # a member with no voice yet gets a zero centroid: never guessed by voice (content decides)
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
    for i, row in enumerate(confident):  # a row must not vote for itself
        sims[row, len(E) + i] = -np.inf
    nearest = np.argsort(-sims, axis=1)[:, :K]
    near_sims = np.take_along_axis(sims, nearest, axis=1)
    near_sims = np.where(
        np.isfinite(near_sims), near_sims, 0.0
    )  # a small bank can hand back the masked self-match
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


GUEST_LEAD = 0.12  # a guest voice must beat every cast centroid and the other guests by this much


def _guest_scores(job, attached, rows_v):
    """This episode's guests (jobs/<show>/EPxx/guest_voices.json: {"GUEST 1": [row numbers], ...}), built from lines
    whose speaker is certain. Guests change every episode, so they never go into the show's voice bank.
    """
    spec = load(Path(job) / "guest_voices.json", {})
    spec = {code: ns for code, ns in spec.items() if not code.startswith("_") and ns}
    if not spec:
        return None
    index = {row["n"]: i for i, row in enumerate(attached)}
    spec = {code: [index[n] for n in ns if n in index] for code, ns in spec.items()}
    spec = {
        code: idx for code, idx in spec.items() if idx
    }  # rows renumbered since: skip, never crash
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
    )  # re-tuned on reviewed lines by the learning check
    auto_margin = calibration.get("auto_margin") or AUTO_MARGIN
    mid_margin = calibration.get("mid_margin") or MID_MARGIN
    rows_v = row_vectors(job, attached, log)
    enroll_v, enroll_labels, enrolled = enrolled_vectors()
    members = {int(k) for k in set(enroll_labels.tolist())}
    if len(members) < 2:
        # new show, or only one member enrolled (e.g. name tags found for one person): every line would "sound
        # like" that one person with a big margin, so the voice says nothing. Content decides every line.
        return _no_voices(job, attached, enrolled)
    # a member missing from the bank is heard as whoever is closest: never "auto" until everyone is enrolled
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
            ):  # sounds like this episode's guest more than any cast member or other guest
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
