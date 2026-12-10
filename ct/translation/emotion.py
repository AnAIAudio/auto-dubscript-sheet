"""Step 8-4 · emotion tags for the voice (ElevenLabs audio tags), after the translation critic, before the rules.

The delivered line becomes "[happy][shout]¡He ganado esta medalla!": tags in English, in brackets, in front of the
Spanish. Any words work (ElevenLabs reads free tags), so there is no fixed list; the step only checks the shape.
Why a separate step: speaker and Spanish are final here, tags can be redone without translating again, finished
episodes can get tags alone, and it can be switched off per episode (--no-emotion).

Claude sees batches of lines with speaker, Korean, Spanish, the neighbours and the sound cues of step 5-2, and
returns tags ONLY for lines whose feeling is clear. Text alone misleads (a cast member who loses a penalty game and
says "아 슬프다" laughing is joking, not sad), so the scene and the sound hints decide together; when they still
disagree the line goes to the check list (emotion_check). No tag is better than a wrong tag.

row["emotion"] = ["happy", "shout"]; row["es"] stays the plain Spanish (rules, critics and reviews use it).
jobs/<show>/EPxx/emotion/ (cached), emotion_report.json.
"""

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.media import sound_cues
from ct.services import claude_cli
from ct.shows import show
from ct.translation import rules

PROMPT_VERSION = 1
MODEL = "sonnet"
BATCH = 100
PARALLEL = 3
MAX_TAGS = 3
TAG = re.compile(r"^[a-z][a-z' -]{0,23}$")
LAUGH_WORDS = (
    "laugh",
    "chuckl",
    "giggl",
    "playful",
    "teasing",
    "joking",
    "amused",
    "sarcastic",
    "bittersweet",
    "wry",
)
SAD_WORDS = ("sad", "cry", "crying", "sob", "depressed", "grief", "upset", "devastated")
SHOUT_WORDS = ("shout", "yell", "scream", "excited", "angry", "cheer")

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tags"],
    "properties": {
        "tags": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["n", "t"],
                "properties": {
                    "n": {"type": "integer"},
                    "t": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": MAX_TAGS,
                    },
                },
            },
        }
    },
}

PROMPT = """You add voice-acting emotion tags for a Latin American Spanish AI dub (ElevenLabs audio tags) of {program}.
Each line below has: n, s (speaker code), ko (original Korean), es (Spanish line to be voiced), and sometimes
cue (sound measured in the original audio for that line, in Korean: 큰소리=louder than usual, 웃음기=laughter-like
sound, 속삭임=whisper, 한숨=sigh, 신음=groan, 울음=crying, 고함=yell; numbers are weak probabilities).

Return tags ONLY for lines whose emotion or delivery is clearly not neutral. Most lines are neutral: omit them.
- Tags: 1 to 3 short English words, lowercase, no brackets, emotion first then delivery.
  Examples: happy, excited, proud, playful, teasing, sarcastic, bittersweet, embarrassed, nervous, surprised,
  frustrated, annoyed, angry, sad, tired, serious, confident, relieved, shocked; delivery: shout, laughs,
  laughing, whispers, sighs, groans, crying. Any precise English word is allowed.
- Judge the REAL delivery from the scene, not the dictionary meaning of the words. This is entertainment TV:
  exaggerated complaints over small things are jokes. Someone who loses a penalty game and says "아 슬프다" while
  laughing is playful/bittersweet + laughs, NOT sad. Use the neighbouring lines and who is talking to whom.
- Sound cues support or correct the reading: a 웃음기 cue on sad words means a joke; 큰소리 supports shout/excited,
  but a host announcing loudly is not shouting. Cues are weak; never tag from a cue alone against a calm scene.
- "¡...!" in Spanish alone is not a shout. Orders yelled in training, cheering, panic: shout.
- When unsure, give no tag. A wrong tag is worse than none.
{episode}
## Lines
{lines}
"""


def _ask_cached(folder, prompt, ask):
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    path = Path(folder) / f"{key}.json"
    cached = load(path)
    if cached:
        return cached["answer"], False
    answer, _ = ask(prompt, SCHEMA, model=MODEL)
    dump(path, {"answer": answer})
    return answer, True


def clean(tags):
    out = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t).strip().strip("[]").strip().lower())
        if TAG.match(t) and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def prefix(row):
    """Text put in front of the Spanish in the delivered sheet: "[happy][shout]"."""
    return "".join(f"[{t}]" for t in row.get("emotion") or [])


def _voiced(row):
    return (
        bool(row["es"].strip())
        and row["speaker"] != ""
        and row["es"] != rules.compiled()["rules"]["song_text"]
    )


def _conflict(tags, cue):
    """Sound and tags pull different ways: worth a listen."""
    words = " ".join(tags)
    if (
        cue.get("laugh", 0) >= 0.25
        and any(w in words for w in SAD_WORDS)
        and not any(w in words for w in LAUGH_WORDS)
    ):
        return "웃음기가 있는데 슬픔 태그"
    if cue.get("loud", 0) >= 3 and not any(w in words for w in SHOUT_WORDS):
        return "아주 큰 소리인데 고함·흥분 태그 없음"
    return ""


def run(job, final, cues=None, briefing_text="", ask=claude_cli.ask, log=print):
    job = Path(job)
    folder = job / "emotion"
    folder.mkdir(parents=True, exist_ok=True)
    cues = cues or {}
    began = time.monotonic()
    voiced = [r for r in final if _voiced(r)]
    program = show.current().text("program", "a Korean TV show")
    episode = (
        f"\nAbout this episode (for the scene):\n{briefing_text[:1500]}\n"
        if briefing_text
        else ""
    )

    def line(r):
        item = {"n": r["n"], "s": r["speaker"], "ko": r["ko"], "es": r["es"]}
        h = sound_cues.hint(cues.get(r["n"], {}))
        if h:
            item["cue"] = h
        return item

    batches = [voiced[i : i + BATCH] for i in range(0, len(voiced), BATCH)]
    prompts = [
        PROMPT.replace("{program}", program)
        .replace("{episode}", episode)
        .replace(
            "{lines}", "\n".join(json.dumps(line(r), ensure_ascii=False) for r in b)
        )
        for b in batches
    ]
    tags, called = {}, 0
    with ThreadPoolExecutor(PARALLEL) as pool:
        for (answer, new), batch in zip(
            pool.map(lambda p: _ask_cached(folder, p, ask), prompts), batches
        ):
            called += new
            allowed = {r["n"] for r in batch}
            for item in answer.get("tags", []):
                got = clean(item.get("t"))
                if item.get("n") in allowed and got:
                    tags[item["n"]] = got
    checks = 0
    for r in final:
        r["emotion"] = tags.get(r["n"], [])
        r["flags"] = sorted(set(r["flags"]) - {"emotion_check"})
        r.pop("emotion_check", None)
        why = _conflict(r["emotion"], cues.get(r["n"], {})) if _voiced(r) else ""
        if why:
            r["emotion_check"] = why
            r["flags"] = sorted(set(r["flags"]) | {"emotion_check"})
            checks += 1
    counts = {}
    for t in tags.values():
        for w in t:
            counts[w] = counts.get(w, 0) + 1
    report = {
        "lines": len(voiced),
        "tagged": len(tags),
        "batches": len(batches),
        "called": called,
        "checks": checks,
        "top_tags": sorted(counts.items(), key=lambda kv: -kv[1])[:25],
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    dump(job / "emotion_report.json", report)
    log(
        f"  대사 {len(voiced)}줄 중 태그 {len(tags)}줄 · 묶음 {len(batches)}개 (새로 호출 {called}) · 확인 {checks}줄 · "
        f"많이 쓴 태그 {report['top_tags'][:6]}"
    )
    return final, report


def tag_finished(job, episode, log=print):
    """Emotion tags for an episode that is already done (and maybe reviewed), without translating again:
    sound cues → tags on the reviewed lines → tags saved into final.json → delivery sheet and check list rewritten.
    """
    from ct.review import review_apply, review_list
    from ct.workbooks import export

    job = Path(job)
    st = review_apply.state(job)
    attached = load(job / "attached.json")
    log("[5-2] 소리 단서")
    cues = sound_cues.compute(job, attached, job / "audio.flac", log=log)
    log(f"  {sound_cues.summary(cues)}")
    notes = (
        (job / "episode_notes.md").read_text("utf-8")
        if (job / "episode_notes.md").is_file()
        else ""
    )
    log("[8-4] 감정 태그")
    rows = review_apply.current_rows(
        st
    )  # the person's corrections count (speaker matters for the tag)
    rows, report = run(job, rows, cues, notes, log=log)
    tagged = {r["n"]: r for r in rows}
    for row in st["final"][
        "rows"
    ]:  # kept in final.json so later review exports keep the tags
        row["emotion"] = tagged[row["n"]]["emotion"]
        row["flags"] = tagged[row["n"]]["flags"]
        if tagged[row["n"]].get("emotion_check"):
            row["emotion_check"] = tagged[row["n"]]["emotion_check"]
        else:
            row.pop("emotion_check", None)
    dump(job / "final.json", st["final"])
    template = Path(st["final"]["template"])
    target, info = export.export(job, template, st["template_rows"], rows, episode)
    if st["final"].get("generated_template"):
        target = target.replace(
            target.with_name(target.stem + "_템플릿없음_검토용.xlsx")
        )
    done = set(st["corrections"])
    listed = [
        i
        for i in review_list.build(rows, st["template_rows"], st["issues"], done=done)
        if i["n"] not in done
    ]
    review_list.write(
        job / "out" / f"EP{episode:02d}_확인목록.xlsx",
        listed,
        [
            f"EP{episode:02d} · 검토 반영 {len(done)}행 · 남은 확인 {len(listed)}행 · 감정 태그 {report['tagged']}줄"
        ],
    )
    dump(job / "final_reviewed.json", {"rows": rows})
    log(f"  {target.name} · 확인 목록 {len(listed)}행")
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="끝난 회차에 감정 태그만 추가 (번역은 다시 안 함)"
    )
    parser.add_argument("--show", required=True)
    parser.add_argument("--ep", type=int, required=True)
    a = parser.parse_args()
    show.use(a.show, process=True)
    tag_finished(show.JOBS / a.show / f"EP{a.ep:02d}", a.ep)
