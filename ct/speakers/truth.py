"""Step 6-1 · ground truth: a person listens to sampled rows and marks who speaks.

make(job): 20 random rows (what the accuracy number means) + 10 rows where Claude overrode the
           voice guess (to see whether content judgement helps). Clips + a blind page
           (no machine guesses shown).
score(job, labels): accuracy of the voice step and of the final step-7 speaker.
"""

import html
import random
from pathlib import Path

from ct.core.util import dump, ffmpeg, load
from ct.shows import show

RANDOM_ROWS, CHANGED_ROWS = (
    20,
    10,
)  # ~10 minutes of listening; partial marking still scores
PAD_MS, CONTEXT_MS = 300, 3000
OTHER, NONE, UNSURE = "OTHER", "NONE", "UNSURE"


def label_list():
    return [*show.cast(), OTHER, NONE, UNSURE]


def label_text():
    return {**{c: f"{c} · {show.names()[c]}" for c in show.cast()}, **BASE_TEXT}


BASE_TEXT = {
    OTHER: "다른 사람 (가이드·직원 등)",
    NONE: "말소리 없음·노래",
    UNSURE: "모르겠음",
}


def sample(rows, enrolled_rows, seed=2):
    """rows: step-7 output. Rows used for voice enrolment are excluded (they would flatter the score)."""
    pool = [r for r in rows if r["n"] not in enrolled_rows]
    rng = random.Random(seed)
    picked = rng.sample(pool, min(RANDOM_ROWS, len(pool)))
    chosen = {r["n"] for r in picked}
    changed = [
        r
        for r in pool
        if r["speaker"] != r["voice_guess"]
        and r["n"] not in chosen
        and r["speaker"] in show.cast()
    ]
    extra = rng.sample(changed, min(CHANGED_ROWS, len(changed)))
    return [{"n": r["n"], "set": "random"} for r in picked] + [
        {"n": r["n"], "set": "changed"} for r in extra
    ]


def make(job, seed=2, log=print):
    job = Path(job)
    episode = job.name
    translated = load(job / "translated.json")["rows"]
    attached = {a["n"]: a for a in load(job / "attached.json")}
    enrolled = load(show.voices() / "enrolled.json")
    enrolled_rows = {
        int(i.split("_")[1]) for ids in enrolled["accepted"].values() for i in ids
    }
    items = sample(translated, enrolled_rows, seed)
    rng = random.Random(seed + 1)
    rng.shuffle(items)  # mix both sets so the listener cannot tell them apart
    folder = show.voices() / "truth" / episode
    (folder / "clips").mkdir(parents=True, exist_ok=True)
    by_n = {r["n"]: r for r in translated}
    for index, item in enumerate(items, 1):
        a = attached[item["n"]]
        start = a["start_ms"] + a["offset_ms"]
        end = a["end_ms"] + a["offset_ms"]
        if a["speech_span_ms"]:
            start, end = min(start, a["speech_span_ms"][0]), max(
                end, a["speech_span_ms"][1]
            )
        for name, pad in (("line", PAD_MS), ("context", CONTEXT_MS)):
            path = folder / "clips" / f"{item['n']:04d}_{name}.wav"
            if not path.is_file():
                ffmpeg(
                    "-i",
                    job / "audio.flac",
                    "-af",
                    f"atrim=start={max(0, start - pad) / 1000:.3f}:end={(end + pad) / 1000:.3f},asetpts=PTS-STARTPTS",
                    "-c:a",
                    "pcm_s16le",
                    path,
                )
        item.update(order=index, time=a["start"], ko=a["ko"], en=by_n[item["n"]]["en"])
    dump(folder / "sample.json", {"job": str(job), "seed": seed, "items": items})
    write_page(folder, episode, items)
    log(f"  정답지 {len(items)}행 · {folder / 'index.html'}")
    return items


def write_page(folder, episode, items):
    buttons = "".join(
        f'<button data-v="{label}">{html.escape(label_text()[label])}</button>'
        for label in label_list()
    )
    blocks = []
    for item in items:
        blocks.append(
            f'<div class="row" data-n="{item["n"]}"><div class="head"><b>{item["order"]}/{len(items)}</b> · '
            f'{item["n"]}행 · {item["time"]}</div>'
            f'<div class="audio"><span>이 줄</span><audio controls preload="none" src="clips/{item["n"]:04d}_line.wav"></audio>'
            f'<span>앞뒤 3초 포함</span><audio controls preload="none" src="clips/{item["n"]:04d}_context.wav"></audio></div>'
            f'<div class="ko">{html.escape(item["ko"] or "(받아쓰기 없음)")}</div>'
            f'<div class="en">{html.escape(item["en"] or "")}</div><div class="btns">{buttons}</div></div>'
        )
    page = f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>정답지 {episode}</title>
<style>
:root{{color-scheme:light}} html,body{{background:#fff}}
body{{font:15px -apple-system,sans-serif;max-width:900px;margin:20px auto;padding:0 16px;color:#222}}
#bar{{position:sticky;top:0;background:#fff;padding:10px 0;border-bottom:1px solid #ddd;z-index:1}}
.row{{padding:12px;border-radius:8px;margin:10px 0;background:#f6f6f6}} .row.done{{background:#eef7ee}}
.head{{font-size:13px;color:#555}} .audio{{display:flex;gap:8px;align-items:center;margin:6px 0;font-size:12px;color:#666}}
audio{{width:240px;height:32px}} .ko{{font-size:16px;margin:4px 0}} .en{{font-size:13px;color:#777}}
.btns{{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}}
button{{padding:6px 10px;border:1px solid #bbb;border-radius:6px;background:#fff;cursor:pointer;font-size:13px}}
button.on{{background:#1565c0;color:#fff;border-color:#1565c0}}
</style>
<h1>정답지 {episode} · 누가 말하나요?</h1>
<div id="bar"><b>이 줄</b>을 듣고 말하는 사람을 고르세요. 헷갈리면 <b>앞뒤 3초 포함</b>을 들어 보세요.
여러 명이 겹치면 이 줄의 대사를 주로 말한 사람. 툴의 추정은 일부러 숨겨 두었어요. · <span id="count"></span></div>
{''.join(blocks)}
<script>
const KEY = "jwtool-truth-{episode}";
const state = JSON.parse(localStorage.getItem(KEY) || "{{}}");
function render() {{
  document.querySelectorAll(".row").forEach(el => {{
    const v = state[el.dataset.n];
    el.classList.toggle("done", !!v);
    el.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.v === v));
  }});
  document.getElementById("count").textContent = Object.keys(state).length + " / {len(items)} 완료";
}}
document.addEventListener("click", e => {{
  const v = e.target.dataset.v; if (!v) return;
  const row = e.target.closest(".row");
  state[row.dataset.n] = v; localStorage.setItem(KEY, JSON.stringify(state)); render();
}});
document.addEventListener("play", e => {{
  document.querySelectorAll("audio").forEach(a => {{ if (a !== e.target) a.pause(); }});
}}, true);
window.truthResult = () => state;
render();
</script></html>"""
    (folder / "index.html").write_text(page, "utf-8")


def _cast_or_other(code):
    return code if code in show.cast() else OTHER if code else NONE


def score(job, labels):
    """labels: {n: label}. Returns accuracy of voice and final speaker, overall and per set."""
    job = Path(job)
    folder = show.voices() / "truth" / job.name
    items = load(folder / "sample.json")["items"]
    rows = {r["n"]: r for r in load(job / "translated.json")["rows"]}
    labels = {int(k): v for k, v in labels.items()}
    result = {}
    for subset in ("random", "changed"):
        judged = [
            i
            for i in items
            if i["set"] == subset and labels.get(i["n"]) not in (None, UNSURE)
        ]
        detail = []
        for item in judged:
            row, truth = rows[item["n"]], labels[item["n"]]
            detail.append(
                {
                    "n": item["n"],
                    "truth": truth,
                    "voice": row["voice_guess"],
                    "voice_level": row["voice_level"],
                    "final": _cast_or_other(row["speaker"]),
                    "voice_ok": row["voice_guess"] == truth,
                    "final_ok": _cast_or_other(row["speaker"]) == truth,
                }
            )
        cast_only = [d for d in detail if d["truth"] in show.cast()]
        result[subset] = {
            "judged": len(detail),
            "unsure": sum(
                labels.get(i["n"]) == UNSURE for i in items if i["set"] == subset
            ),
            "final_accuracy": round(
                sum(d["final_ok"] for d in detail) / max(1, len(detail)), 3
            ),
            "voice_accuracy_cast_rows": round(
                sum(d["voice_ok"] for d in cast_only) / max(1, len(cast_only)), 3
            ),
            "final_accuracy_cast_rows": round(
                sum(d["final_ok"] for d in cast_only) / max(1, len(cast_only)), 3
            ),
            "by_voice_level": {
                lvl: f"{sum(d['final_ok'] for d in detail if d['voice_level'] == lvl)}/"
                f"{sum(d['voice_level'] == lvl for d in detail)}"
                for lvl in ("auto", "mid", "low")
            },
            "truth_counts": {
                label: sum(d["truth"] == label for d in detail)
                for label in label_list()[:-1]
            },
            "rows": detail,
        }
    dump(job / "truth_score.json", {"labels": labels, **result})
    return result
