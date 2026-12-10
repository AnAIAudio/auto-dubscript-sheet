"""검토자에게 음성 견본 후보를 제시하고 화자를 확신하는 행만 남긴다.

한 사람이 1.5초 이상 혼자 말한 구간을 서로 다른 장면에서 출연자별로 비슷한 수만큼 고른다. 절반은 사람이 확인하면 학습 효과가 큰 불확실한 행으로
채우고, 나머지는 장소와 분위기를 고루 담도록 회차 전반에 분산한다. ‘확실하지 않음’으로 건너뛴 후보는 해당 회차에서 다시 제시하지 않는다.
"""

from pathlib import Path

from ct.core.util import dump, load
from ct.review.learning import BAD_FLAGS
from ct.shows import show

PER_PERSON = 8
MIN_MS = 1500
SCENE_MS = 120_000  # 2분 구간마다 한 사람당 최대 한 건을 제시한다.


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
        )  # 나머지 견본은 회차 전체에 고르게 분산한다.
        for r in sure[::step] + sure:
            take(r)
        for r in unsure:  # 확실한 행이 부족하면 불확실한 행으로 채운다.
            take(r)
        offers += picked
    return sorted(offers, key=lambda r: r["n"])


def items(job):
    """검토 화면의 항목 형식으로 견본 후보를 반환한다."""
    job = Path(job)
    by_n = {r["n"]: r for r in load(job / "final.json")["rows"]}
    tpl = {t["n"]: t for t in load(job / "template_rows.json")}
    corrections = {int(k): v for k, v in load(job / "corrections.json", {}).items()}
    out = []
    for o in candidates(job):
        row = by_n[o["n"]]
        c = corrections.get(
            o["n"], {}
        )  # 기존에 수정한 행이 견본으로 채택되어도 수정 사항을 유지한다.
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
