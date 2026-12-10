"""Step 5 · enrol the four cast voices.

candidates(): seed rows -> WAV clips + review.html (a person listens and marks each clip)
build():      accepted clips -> one centroid per cast member + leave-one-out check
"""

import html
import json
from pathlib import Path

import numpy as np

from ct.core.util import dump, ffmpeg, load
from ct.shows import show
from ct.speakers.voice import Embedder, load_audio

MIN_SPAN_MS = 1200
PAD_MS = 150
MIN_ACCEPTED = 3


def candidates(job, seeds_file, attached, log=print):
    seeds = load(seeds_file)
    by_n = {row["n"]: row for row in attached}
    folder = show.voices() / "clips"
    folder.mkdir(parents=True, exist_ok=True)
    picked = []
    for code in show.cast():
        info = seeds["cast"][code]
        for n in info["rows"]:
            row = by_n.get(n)
            if not row or not row["speech_span_ms"] or "english" in row["flags"]:
                continue
            start, end = row["speech_span_ms"]
            if end - start < MIN_SPAN_MS:
                continue
            picked.append(
                {
                    "id": f"{code}_{n:04d}",
                    "code": code,
                    "n": n,
                    "start": row["start"],
                    "span_ms": [start, end],
                    "ko": row["ko"],
                    "proof": info["proof"].get(str(n), ""),
                }
            )
    audio = load_audio(Path(job) / "audio.flac")
    embedder = Embedder()
    vectors = embedder.embed(audio, [c["span_ms"] for c in picked])
    # How much each clip sounds like the other clips of the same person (outliers are suspicious).
    for code in show.cast():
        idx = [i for i, c in enumerate(picked) if c["code"] == code]
        for i in idx:
            others = [j for j in idx if j != i]
            centre = vectors[others].mean(axis=0)
            centre /= np.linalg.norm(centre) or 1
            picked[i]["agreement"] = round(float(vectors[i] @ centre), 3)
    for clip in picked:
        start, end = clip["span_ms"]
        path = folder / f"{clip['id']}.wav"
        if not path.is_file():
            ffmpeg(
                "-i",
                Path(job) / "audio.flac",
                "-af",
                f"atrim=start={max(0, start - PAD_MS) / 1000:.3f}:end={(end + PAD_MS) / 1000:.3f},asetpts=PTS-STARTPTS",
                "-c:a",
                "pcm_s16le",
                path,
            )
        clip["file"] = f"clips/{clip['id']}.wav"
    picked.sort(key=lambda c: (show.cast().index(c["code"]), -c["agreement"]))
    dump(
        show.voices() / "candidates.json",
        {"seeds": str(seeds_file), "job": str(job), "clips": picked},
    )
    write_review_page(picked)
    log(
        f"  후보 {len(picked)}개: "
        + ", ".join(f"{c} {sum(p['code'] == c for p in picked)}" for c in show.cast())
    )
    return picked


def write_review_page(clips):
    rows = []
    for code in show.cast():
        rows.append(f"<h2>{code} · {html.escape(show.names()[code])}</h2>")
        for c in (c for c in clips if c["code"] == code):
            low = " low" if c["agreement"] < 0.45 else ""
            rows.append(
                f'<div class="clip{low}" data-id="{c["id"]}"><audio controls preload="none" src="{c["file"]}"></audio>'
                f'<div class="meta"><b>{c["n"]}행 · {c["start"]}</b> · 같은 사람 후보와 닮은 정도 {c["agreement"]:.2f}'
                f'<div class="ko">{html.escape(c["ko"])}</div><div class="proof">{html.escape(c["proof"])}</div></div>'
                '<div class="btns"><button data-v="yes">맞음</button><button data-v="no">틀림</button>'
                '<button data-v="unsure">애매</button></div></div>'
            )
    page = f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>목소리 등록 확인</title>
<style>
:root{{color-scheme:light}} html{{background:#fff}}
body{{font:15px -apple-system,sans-serif;max-width:860px;margin:24px auto;padding:0 16px;color:#222;background:#fff}}
h1{{font-size:20px}} h2{{margin-top:28px;border-bottom:1px solid #ddd;padding-bottom:4px}}
.clip{{display:flex;gap:12px;align-items:center;padding:8px;border-radius:8px;margin:6px 0;background:#f6f6f6}}
.clip.low{{background:#fff4e5}} .meta{{flex:1;font-size:13px}} .ko{{font-size:15px;margin:3px 0}}
.proof{{color:#777;font-size:12px}} audio{{width:220px}}
button{{padding:6px 10px;border:1px solid #bbb;border-radius:6px;background:#fff;cursor:pointer}}
.clip[data-v=yes] button[data-v=yes]{{background:#2e7d32;color:#fff}}
.clip[data-v=no] button[data-v=no]{{background:#c62828;color:#fff}}
.clip[data-v=unsure] button[data-v=unsure]{{background:#888;color:#fff}}
#bar{{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #eee}}
</style>
<h1>목소리 등록 확인</h1>
<div id="bar">들어 보고 그 사람 목소리만 나오면 <b>맞음</b>, 다른 사람이거나 섞였으면 <b>틀림</b>.
사람마다 <b>맞음 3개 이상</b>이면 충분해요. 주황 배경은 다른 후보와 덜 닮은 클립이에요. · <span id="count"></span></div>
{''.join(rows)}
<script>
const KEY = "jwtool-voice-review";
const state = JSON.parse(localStorage.getItem(KEY) || "{{}}");
function render() {{
  document.querySelectorAll(".clip").forEach(el => {{ if (state[el.dataset.id]) el.dataset.v = state[el.dataset.id]; }});
  const counts = {{}};
  for (const [id, v] of Object.entries(state)) if (v === "yes") counts[id.split("_")[0]] = (counts[id.split("_")[0]] || 0) + 1;
  document.getElementById("count").textContent = "맞음: " + {json.dumps(list(show.cast()))}.map(c => c + " " + (counts[c] || 0)).join(" · ");
}}
document.addEventListener("click", e => {{
  const v = e.target.dataset.v; if (!v) return;
  const id = e.target.closest(".clip").dataset.id;
  state[id] = v; localStorage.setItem(KEY, JSON.stringify(state)); render();
}});
window.reviewResult = () => state;
render();
</script></html>"""
    (show.voices() / "review.html").write_text(page, "utf-8")


def build(decisions, job, log=print, provisional=False):
    """decisions: {clip_id: 'yes'|'no'|'unsure'} -> centroids + leave-one-out accuracy.

    provisional=True marks an automatic pick (development only) until a person has listened.
    """
    clips = {c["id"]: c for c in load(show.voices() / "candidates.json")["clips"]}
    accepted = [clips[i] for i, v in decisions.items() if v == "yes" and i in clips]
    short = [
        c for c in show.cast() if sum(a["code"] == c for a in accepted) < MIN_ACCEPTED
    ]
    if short:
        raise ValueError(f"맞음이 {MIN_ACCEPTED}개 미만인 사람: {short}")
    audio = load_audio(Path(job) / "audio.flac")
    vectors = Embedder().embed(audio, [c["span_ms"] for c in accepted])
    codes = [c["code"] for c in accepted]

    def centroid(indices):
        v = vectors[indices].mean(axis=0)
        return v / (np.linalg.norm(v) or 1)

    centroids = np.stack(
        [
            centroid([i for i, c in enumerate(codes) if c == code])
            for code in show.cast()
        ]
    )
    hits, details = 0, []
    for i, code in enumerate(codes):
        held = np.stack(
            [
                centroid([j for j, c in enumerate(codes) if c == other and j != i])
                for other in show.cast()
            ]
        )
        scores = held @ vectors[i]
        guess = show.cast()[int(np.argmax(scores))]
        hits += guess == code
        details.append(
            {
                "id": accepted[i]["id"],
                "truth": code,
                "guess": guess,
                "scores": {c: round(float(s), 3) for c, s in zip(show.cast(), scores)},
            }
        )
    np.savez(
        show.voices() / "centroids.npz",
        codes=np.array(show.cast()),
        centroids=centroids,
        clip_vectors=vectors,
        clip_labels=np.array([show.cast().index(c) for c in codes]),
    )
    result = {
        "provisional": provisional,
        "source_job": str(job),
        "accepted": {
            c: [a["id"] for a in accepted if a["code"] == c] for c in show.cast()
        },
        "decisions": decisions,
        "leave_one_out_accuracy": round(hits / len(accepted), 4),
        "leave_one_out": details,
        "centroid_similarity": {
            f"{a}-{b}": round(float(centroids[i] @ centroids[j]), 3)
            for i, a in enumerate(show.cast())
            for j, b in enumerate(show.cast())
            if i < j
        },
    }
    dump(show.voices() / "enrolled.json", result)
    log(
        f"  등록 완료 · leave-one-out {hits}/{len(accepted)} ({hits / len(accepted):.0%})"
    )
    return result


AUTO_MIN_LINES = (
    3  # a member needs this many name-tagged lines to be enrolled automatically
)
AUTO_MAX_LINES = 40
AUTO_MIN_MS = 1000


def from_captions(job, attached, vectors, found, log=print):
    """First episode of a new show: enrol voices from lines whose on-screen name tag names the speaker.
    Measured on a test episode: 129 tagged lines gave the same accuracy as 32 clips a person had confirmed
    (reference 77.8 % vs 78.1 %). Members with too few tagged lines stay unenrolled (content decides for them).
    """
    cast = show.cast()
    order = {a["n"]: i for i, a in enumerate(attached)}
    by_n = {a["n"]: a for a in attached}
    picks = {code: [] for code in cast}
    for key, f in found.items():
        n = int(key)
        a = by_n.get(n)
        if f.get("how") != "tag" or f.get("code") not in picks or not a:
            continue
        span = a["speech_span_ms"]
        if (
            not span
            or span[1] - span[0] < AUTO_MIN_MS
            or {"song", "no_speech"} & set(a["flags"])
        ):
            continue
        picks[f["code"]].append(n)
    enrolled = {
        c: sorted(ns)[:AUTO_MAX_LINES]
        for c, ns in picks.items()
        if len(ns) >= AUTO_MIN_LINES
    }
    missing = [c for c in cast if c not in enrolled]
    if not enrolled:
        log(
            "  이름표 자막이 부족해 목소리를 자동 등록하지 못했어요 (이번 회차는 내용으로만 화자 판단)"
        )
        dump(
            show.voices() / "enrolled.json",
            {
                "provisional": True,
                "source": "captions",
                "source_job": str(job),
                "accepted": {},
                "missing": missing,
            },
        )
        return None
    rows = [(n, code) for code, ns in enrolled.items() for n in ns]
    clip_vectors = np.stack([vectors[order[n]] for n, _ in rows])
    clip_labels = np.array([cast.index(code) for _, code in rows])
    centroids = np.stack(
        [
            (
                (lambda v: v / (np.linalg.norm(v) or 1))(
                    clip_vectors[clip_labels == k].mean(axis=0)
                )
                if np.any(clip_labels == k)
                else np.zeros(clip_vectors.shape[1])
            )
            for k in range(len(cast))
        ]
    )
    show.voices().mkdir(parents=True, exist_ok=True)
    np.savez(
        show.voices() / "centroids.npz",
        codes=np.array(cast),
        centroids=centroids,
        clip_vectors=clip_vectors,
        clip_labels=clip_labels,
    )
    result = {
        "provisional": True,
        "source": "captions",
        "source_job": str(job),
        "accepted": {
            c: [f"{Path(job).name}:{n}" for n in ns] for c, ns in enrolled.items()
        },
        "missing": missing,
    }
    dump(show.voices() / "enrolled.json", result)
    log(
        "  화면 이름표로 목소리 자동 등록: "
        + ", ".join(f"{c} {len(ns)}줄" for c, ns in enrolled.items())
        + (f" · 이름표 부족(내용으로 판단): {', '.join(missing)}" if missing else "")
    )
    return result


def load_centroids():
    data = np.load(show.voices() / "centroids.npz")
    return [str(c) for c in data["codes"]], data["centroids"]
