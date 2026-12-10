"""견본 고르기: lines offered to the reviewer as voice samples. They keep only the ones they are sure of.

A good sample: one cast member speaking alone for ≥1.5 s, from different scenes, about the same number
per person. Half the offers are lines the tool is unsure about (those teach the most once a person
vouches for them), half are spread over the episode so every place and mood is covered.
Skipped offers ("not sure") are remembered and never offered again for that episode.
"""

from pathlib import Path

from ct.core.util import dump, load
from ct.review.learning import BAD_FLAGS
from ct.shows import show

PER_PERSON = 8
MIN_MS = 1500
SCENE_MS = 120_000  # at most one offer per person per 2-minute stretch


def candidates(job, per_person=PER_PERSON):
    job = Path(job)
    final = load(job / "final.json")["rows"]
    final_speaker = {r["n"]: r["speaker"] for r in final}
    attached = {a["n"]: a for a in load(job / "attached.json")}
    template = {t["n"]: t for t in load(job / "template_rows.json")}
    voice = {s["n"]: s for s in load(job / "speakers.json", {"rows": []})["rows"]}
    corrections = {int(k): v for k, v in load(job / "corrections.json", {}).items()}
    skipped = set(load(job / "sample_skips.json", []))
    already = {n for n, c in corrections.items() if c.get("sample")}
    pool = {c: [] for c in show.cast()}
    for row in final:
        n = row["n"]
        c = corrections.get(n, {})
        code = c.get("speaker") or row["speaker"]
        if code not in show.cast() or n in skipped or n in already:
            continue
        a = attached[n]
        span = a["speech_span_ms"]
        flags = (
            set(a["flags"]) | set(row["flags"]) | set(template[n].get("time_flags", []))
        )
        if not span or span[1] - span[0] < MIN_MS or flags & BAD_FLAGS:
            continue
        v = voice.get(n, {})
        pool[code].append(
            {
                "n": n,
                "code": code,
                "start_ms": span[0],
                "margin": v.get("margin", 0),
                "voice": v.get("voice_guess"),
                "unsure": v.get("level") != "auto" or v.get("voice_guess") != code,
            }
        )
    offers = []
    have = {
        code: sum(
            1
            for n in already
            if (corrections[n].get("speaker") or final_speaker.get(n)) == code
        )
        for code in show.cast()
    }
    for code, rows in pool.items():
        want = max(0, per_person - have[code])
        if not want:
            continue
        unsure = sorted((r for r in rows if r["unsure"]), key=lambda r: r["margin"])
        sure = sorted((r for r in rows if not r["unsure"]), key=lambda r: r["start_ms"])
        picked, scenes = [], set()

        def take(r):
            scene = r["start_ms"] // SCENE_MS
            if scene in scenes or len(picked) >= want:
                return
            scenes.add(scene)
            picked.append(r)

        for r in unsure:
            if len(picked) >= want // 2:
                break
            take(r)
        step = max(
            1, len(sure) // max(1, want)
        )  # spread the rest evenly over the episode
        for r in sure[::step] + sure:
            take(r)
        for r in unsure:  # not enough sure lines: fill with unsure ones
            take(r)
        offers += picked
    return sorted(offers, key=lambda r: r["n"])


def items(job):
    """Offers in the review screen's item shape."""
    job = Path(job)
    by_n = {r["n"]: r for r in load(job / "final.json")["rows"]}
    tpl = {t["n"]: t for t in load(job / "template_rows.json")}
    corrections = {int(k): v for k, v in load(job / "corrections.json", {}).items()}
    out = []
    for o in candidates(job):
        row = by_n[o["n"]]
        c = corrections.get(
            o["n"], {}
        )  # keep an earlier correction of this line when it becomes a sample
        out.append(
            {
                "n": o["n"],
                "start": tpl[o["n"]]["start"],
                "priority": 0,
                "speaker": row["speaker"],
                "voice": o["voice"] or "-",
                "es": row["es"],
                "ko": row["ko"],
                "en": row.get("en", ""),
                "reasons": (
                    "툴이 헷갈려한 줄 · 확실하면 가장 많이 배워요"
                    if o["unsure"]
                    else "다른 장면의 견본"
                ),
                "done": False,
                "new_speaker": c.get("speaker"),
                "new_es": c.get("es"),
                "sample": False,
            }
        )
    return out


def skip(job, n):
    path = Path(job) / "sample_skips.json"
    dump(path, sorted(set(load(path, [])) | {n}))
