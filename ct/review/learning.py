"""Learning check, run after a person's review of an episode ("반영").

Two kinds of reviewed lines:
  견본 (sample)  lines the reviewer marked as certain (≥95 % sure). Only these teach the voice bank.
  확인 (checked) every line whose speaker the reviewer confirmed or changed. These are the fixed exam
                 that measures accuracy, in this episode and in every later one (voices/truth_bank.json).
1. Filter   the reviewer's word is trusted: a sample is only dropped for technical reasons (under 1 s of
            speech, song, nothing transcribed, timecode near a jump). A sample the tool itself would have
            got wrong is marked "tool_confused" — those teach the most.
2. Test     score the exam with and without the new samples (2-fold, so a line never tests itself) and
            re-score earlier episodes' exams; save only if nothing gets worse (or the reviewer says save anyway).
3. Tune     recompute the "auto" margin so auto lines stay ≥95 % right on all exam lines so far.
4. Report   learning_report.json for the screen.

Files: voices/learned.npz (accepted samples), voices/truth_bank.json (reviewed labels per episode),
voices/calibration.json (thresholds the speaker step reads).
"""

import glob
import time
from pathlib import Path

import numpy as np

from ct.core.util import dump, load
from ct.shows import show
from ct.speakers import speaker

MIN_SPEECH_MS = 1000
BAD_FLAGS = {
    "song",
    "no_speech",
    "no_transcript",
    "time_near_jump",
}  # the sound itself is unusable
AUTO_TARGET, MID_TARGET = 0.95, 0.85
MIN_LINES_FOR_TUNING = 30


# ---------- data ----------


def episode_data(job):
    """Vectors of every line in row order, reviewed cast labels {n: code} (the exam) and sample rows."""
    job = Path(job)
    caches = sorted(
        glob.glob(str(job / "vectors_*.npz")), key=lambda p: Path(p).stat().st_mtime
    )
    attached = load(job / "attached.json")
    if not caches or not attached:
        return None
    vectors = np.load(caches[-1])["rows"]
    order = [a["n"] for a in attached]
    if len(order) != len(vectors):
        return None
    final = {r["n"]: r for r in load(job / "final.json")["rows"]}
    labels, samples = {}, set()
    for key, c in load(job / "corrections.json", {}).items():
        n = int(key)
        if n not in final:
            continue
        code = c.get("speaker") if c.get("speaker") is not None else final[n]["speaker"]
        if code in show.cast() and (
            c.get("speaker") is not None
            or c.get("action") == "confirm"
            or c.get("sample")
        ):
            labels[n] = code
            if c.get("sample"):
                samples.add(n)
    return {
        "vectors": vectors,
        "order": order,
        "attached": {a["n"]: a for a in attached},
        "template": {t["n"]: t for t in load(job / "template_rows.json")},
        "final": final,
        "labels": labels,
        "samples": samples,
    }


def learned_entries():
    path = show.voices() / "learned.npz"
    if not path.is_file():
        return []
    data = np.load(path)
    return list(zip(data["vectors"], data["labels"], [str(x) for x in data["sources"]]))


def base_bank(exclude_tag=None):
    """Enrolment clips + learned samples, leaving out one episode's own samples (so it is measured fairly)."""
    path = show.voices() / "centroids.npz"
    if path.is_file():
        data = np.load(path)
        vectors, labels = data["clip_vectors"], data["clip_labels"]
    else:  # a new show whose voices come only from samples
        vectors, labels = np.zeros((0, 192), dtype=np.float32), np.zeros(
            0, dtype=np.int64
        )
    kept = [
        e
        for e in learned_entries()
        if not (exclude_tag and e[2].startswith(exclude_tag + ":"))
    ]
    if kept:
        vectors = np.concatenate([vectors, np.array([e[0] for e in kept])])
        labels = np.concatenate(
            [labels, np.array([e[1] for e in kept], dtype=labels.dtype)]
        )
    return vectors, labels, [e[2] for e in kept]


# ---------- step 1 ----------


def filter_samples(ep, tag):
    """Returns (accepted, skipped). The reviewer's label is trusted; only unusable sound is skipped."""
    path = show.voices() / "centroids.npz"
    centroids = (
        np.load(path)["centroids"]
        if path.is_file()
        else np.zeros((len(show.cast()), ep["vectors"].shape[1]))
    )
    mean = ep["vectors"].mean(axis=0)
    accepted, skipped = [], []
    for n in sorted(ep["samples"]):
        code = ep["labels"][n]
        a = ep["attached"][n]
        flags = (
            set(a["flags"])
            | set(ep["final"][n]["flags"])
            | set(ep["template"][n].get("time_flags", []))
        )
        span = a["speech_span_ms"]
        if not span or span[1] - span[0] < MIN_SPEECH_MS:
            skipped.append({"n": n, "code": code, "reason": "말소리 1초 미만"})
            continue
        bad = sorted(flags & BAD_FLAGS)
        if bad:
            skipped.append({"n": n, "code": code, "reason": "표시: " + ", ".join(bad)})
            continue
        v = ep["vectors"][ep["order"].index(n)] - mean
        v = v / (np.linalg.norm(v) or 1)
        c = centroids - mean
        c = c / np.maximum(np.linalg.norm(c, axis=1, keepdims=True), 1e-9)
        scores = c @ v
        own = float(scores[show.cast().index(code)])
        best_other = max(
            (float(s), show.cast()[k])
            for k, s in enumerate(scores)
            if show.cast()[k] != code
        )
        accepted.append(
            {
                "n": n,
                "code": code,
                "source": f"{tag}:{n}",
                "own": round(own, 3),
                "closest_other": best_other[1],
                "other": round(best_other[0], 3),
                "tool_confused": best_other[0] > own,
            }
        )
    return accepted, skipped


# ---------- step 2 ----------


def _accuracy(ep, bank_v, bank_l, test):
    if not test:
        return None, []
    _, votes = speaker.classify(ep["vectors"], bank_v, bank_l)
    idx = [ep["order"].index(n) for n in test]
    guess = votes[idx].argmax(axis=1)
    ranked = np.sort(votes[idx], axis=1)
    margins = (ranked[:, -1] - ranked[:, -2]).tolist()
    right = [show.cast()[g] == ep["labels"][n] for g, n in zip(guess, test)]
    return sum(right) / len(right), list(zip(margins, right))


def compare(ep, samples, bank):
    """This episode: 2-fold (samples from one half, test on the other). Returns (before, after, details)."""
    bank_v, bank_l, _ = bank
    test = sorted(ep["labels"])
    before, base_pairs = _accuracy(ep, bank_v, bank_l, test)
    folds = [[s for s in samples if s["n"] % 2 == k] for k in (0, 1)]
    right, pairs = 0, []
    for k in (0, 1):
        train = folds[1 - k]
        part = [n for n in test if n % 2 == k]
        if not part:
            continue
        add_v = [ep["vectors"][ep["order"].index(s["n"])] for s in train]
        v = np.concatenate([bank_v, np.array(add_v)]) if add_v else bank_v
        labels = (
            np.concatenate(
                [
                    bank_l,
                    np.array(
                        [show.cast().index(s["code"]) for s in train],
                        dtype=bank_l.dtype,
                    ),
                ]
            )
            if add_v
            else bank_l
        )
        acc, p = _accuracy(ep, v, labels, part)
        right += acc * len(part)
        pairs += p
    after = right / len(test) if test else None
    return before, after, base_pairs, pairs


def other_episodes(tag, bank, new_v, new_l):
    """Accuracy on earlier episodes' reviewed lines with the current bank vs. the bank plus new samples."""
    results = []
    for job in sorted(show.current().jobs.glob("EP*")):
        if (
            job.name == tag
            or not (job / "corrections.json").is_file()
            or not (job / "final.json").is_file()
        ):
            continue
        ep = episode_data(job)
        if not ep or not ep["labels"]:
            continue
        test = sorted(ep["labels"])
        before, _ = _accuracy(ep, bank[0], bank[1], test)
        after, pairs = _accuracy(
            ep,
            np.concatenate([bank[0], new_v]) if len(new_v) else bank[0],
            np.concatenate([bank[1], new_l]) if len(new_l) else bank[1],
            test,
        )
        results.append(
            {
                "episode": job.name,
                "lines": len(test),
                "before": round(before, 3),
                "after": round(after, 3),
                "pairs": pairs,
            }
        )
    return results


# ---------- step 3 ----------


def tune(pairs):
    """Smallest margin that keeps ≥95 % (auto) / ≥85 % (mid) correct among lines at or above it."""
    if len(pairs) < MIN_LINES_FOR_TUNING:
        return None
    ordered = sorted(pairs, key=lambda p: -p[0])
    result = {}
    for name, target in (("auto_margin", AUTO_TARGET), ("mid_margin", MID_TARGET)):
        right, best = 0, None
        for i, (margin, ok) in enumerate(ordered, 1):
            right += ok
            if i >= 10 and right / i >= target:
                best = margin
        result[name] = round(float(best), 3) if best is not None else None
    if result["auto_margin"] is None:
        return None
    result["mid_margin"] = min(
        result["mid_margin"] or result["auto_margin"], result["auto_margin"]
    )
    return result


# ---------- run ----------


def run(job, force=False):
    job = Path(job)
    tag = job.name
    ep = episode_data(job)
    if not ep:
        return {"status": "skipped", "reason": "목소리 벡터나 결과가 없어요."}
    if not ep["labels"]:
        return {"status": "skipped", "reason": "화자를 확인한 줄이 없어요."}
    bank = base_bank(
        exclude_tag=tag
    )  # this episode's earlier samples never count as "before"
    accepted, skipped = filter_samples(ep, tag)
    new = accepted
    before, after, base_pairs, new_pairs = compare(ep, new, bank)
    new_v = (
        np.array([ep["vectors"][ep["order"].index(s["n"])] for s in new])
        if new
        else np.zeros((0, bank[0].shape[1]))
    )
    new_l = np.array([show.cast().index(s["code"]) for s in new], dtype=bank[1].dtype)
    others = other_episodes(tag, bank, new_v, new_l)
    worse = (after is not None and before is not None and after + 1e-9 < before) or any(
        o["after"] + 0.01 < o["before"] for o in others
    )
    saved = bool(new) and (not worse or force)
    if (
        saved
    ):  # this episode's samples are replaced as a whole, so re-applying gives the same bank
        entries = [e for e in learned_entries() if not e[2].startswith(tag + ":")]
        entries += [
            (v, show.cast().index(s["code"]), s["source"]) for s, v in zip(new, new_v)
        ]
        np.savez(
            show.voices() / "learned.npz",
            vectors=np.array([e[0] for e in entries]),
            labels=np.array([e[1] for e in entries]),
            sources=np.array([e[2] for e in entries]),
        )
    # truth bank: reviewed labels per episode, used for tuning across episodes
    truth = load(show.voices() / "truth_bank.json", {})
    truth[tag] = {str(n): c for n, c in ep["labels"].items()}
    dump(show.voices() / "truth_bank.json", truth)
    pairs = (new_pairs if saved else base_pairs) + [
        p for o in others for p in o["pairs"]
    ]
    calibration = tune(pairs)
    if calibration:
        dump(
            show.voices() / "calibration.json",
            {
                **calibration,
                "lines": len(pairs),
                "episodes": sorted(truth),
                "updated": time.strftime("%Y-%m-%d %H:%M"),
            },
        )
    report = {
        "status": "saved" if saved else "not_saved" if new else "nothing_new",
        "measured": "이 회차 견본을 뺀 상태(학습 전)와 넣은 상태(학습 후, 2분할)로 이 회차 확인 줄을 맞힌 비율",
        "reviewed_cast_lines": len(ep["labels"]),
        "sample_lines": len(ep["samples"]),
        "accepted": accepted,
        "skipped": skipped,
        "forced": bool(force and worse and new),
        "tool_confused": sum(a["tool_confused"] for a in accepted),
        "new_samples": len(new) if saved else 0,
        "accuracy_before": round(before, 3) if before is not None else None,
        "accuracy_after": round(after, 3) if after is not None else None,
        "other_episodes": [
            {k: v for k, v in o.items() if k != "pairs"} for o in others
        ],
        "calibration": calibration,
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    dump(job / "learning_report.json", report)
    return report
