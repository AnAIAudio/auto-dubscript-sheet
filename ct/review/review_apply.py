"""검토 화면에서 입력한 수정 사항을 저장하고 납품 파일을 다시 만든 뒤 검토 결과를 학습한다.

corrections.json 형식은 {n: {"speaker": str|None, "es": str|None, "action":
"confirm"|"change", "sample": bool, "at": ts}}이다. sample은 검토자가 화자를 확신해 음성 견본으로 사용하는
행이다.
수정 사항을 최종 행에 반영하고 규칙을 검사한 후 납품 시트와 확인 목록을 다시 만든다.
learning.run에서 견본을 선별하고 학습 전후를 비교해 성능이 떨어지지 않으면 저장하고 임계값을 조정한다.
style_learning에서는 Claude가 대사 수정으로부터 말투 규칙을 제안하고 사람이 적용한다.
review_stats.json에는 도구가 선택한 화자를 유지한 비율을 기록해 실작업 정확도를 확인한다.
"""

import time
from pathlib import Path

from ct.core.util import ROOT, dump, ffmpeg, load
from ct.review import codex_review, learning, review_list, style_learning
from ct.translation import rules, translate
from ct.workbooks import export


def state(job):
    job = Path(job)
    final = load(job / "final.json")
    if not final:
        return None
    return {
        "final": final,
        "template_rows": load(job / "template_rows.json"),
        "issues": load(job / "rules_report.json", {}).get("issues", []),
        "corrections": {
            int(k): v for k, v in load(job / "corrections.json", {}).items()
        },
    }


def current_rows(st):
    rows = []
    for row in st["final"]["rows"]:
        c = st["corrections"].get(row["n"])
        if c:
            row = {
                **row,
                "speaker": (
                    c.get("speaker") if c.get("speaker") is not None else row["speaker"]
                ),
                "es": c.get("es") if c.get("es") is not None else row["es"],
            }
        rows.append(row)
    return rows


def items(job, priority=3):
    st = state(job)
    gemini = {int(k): v for k, v in (st["final"].get("gemini") or {}).items()}
    listed = review_list.build(
        st["final"]["rows"],
        st["template_rows"],
        st["issues"],
        gemini,
        codex_review.suggestions(job),
        done=set(st["corrections"]),
    )
    out = []
    for item in listed:
        if item["priority"] > priority:
            continue
        c = st["corrections"].get(item["n"])
        out.append(
            {
                **item,
                "done": bool(c),
                "new_speaker": (c or {}).get("speaker"),
                "new_es": (c or {}).get("es"),
                "sample": bool((c or {}).get("sample")),
            }
        )
    return out


def save_correction(job, n, speaker=None, es=None, action="change", sample=False):
    path = Path(job) / "corrections.json"
    data = load(path, {})
    data[str(n)] = {
        "speaker": speaker,
        "es": es,
        "action": action,
        "sample": bool(sample),
        "at": time.time(),
    }
    dump(path, data)
    return data[str(n)]


def clip(job, n, pad_ms=600):
    job = Path(job)
    row = next(r for r in load(job / "template_rows.json") if r["n"] == n)
    path = job / "clips" / f"{n:04d}.wav"
    if not path.is_file():
        path.parent.mkdir(exist_ok=True)
        start, end = max(0, row["start_ms"] - pad_ms), row["end_ms"] + pad_ms
        ffmpeg(
            "-i",
            job / "audio.flac",
            "-af",
            f"atrim=start={start / 1000:.3f}:end={end / 1000:.3f},asetpts=PTS-STARTPTS",
            "-c:a",
            "pcm_s16le",
            path,
        )
    return path


def apply(job, episode):
    job = Path(job)
    st = state(job)
    rows = current_rows(st)
    issues, rsum = rules.check(rows, st["template_rows"])
    if rsum["errors"]:
        # 파이프라인과 동일하게 Claude로 한 번 자동 수정한다(예: 새 규칙 적용 뒤 남은 튀르키예어 단어).
        # 수정본은 final.json에, 사람이 편집한 대사는 corrections.json에 보존하고 이전 대사와 함께 우선순위 1로 표시한다.
        try:
            rows, fixed = translate.fix(job, rows, issues, log=lambda m: None)
        except RuntimeError:
            fixed = 0
        if fixed:
            by_n = {r["n"]: r for r in st["final"]["rows"]}
            corrections = load(job / "corrections.json", {})
            for row in rows:
                if "auto_fixed" in row["flags"] and row["es"] != by_n[row["n"]]["es"]:
                    own = corrections.get(str(row["n"]))
                    if own and own.get("es") is not None:
                        own["es"] = row["es"]
                    else:
                        by_n[row["n"]].update(
                            es=row["es"],
                            es_before_fix=row.get("es_before_fix", ""),
                            flags=sorted(set(by_n[row["n"]]["flags"]) | {"auto_fixed"}),
                        )
            dump(job / "final.json", st["final"])
            dump(job / "corrections.json", corrections)
            st = state(job)
            rows = current_rows(st)
            issues, rsum = rules.check(rows, st["template_rows"])
    dump(
        job / "rules_report.json", {"summary": rsum, "issues": issues}
    )  # 검토 화면에서도 이 결과를 읽는다.
    result = {"rules": rsum, "corrections": len(st["corrections"])}
    if rsum["errors"]:
        result["error"] = (
            f"규칙 오류 {rsum['errors']}건: "
            + "; ".join(
                f"{i['n']}행 {i['message']}" for i in issues if i["level"] == "error"
            )[:400]
        )
        return result
    template = Path(st["final"]["template"])
    if not template.is_absolute():  # 이전 실행에서는 도구 폴더 기준의 상대 경로를 저장했다.
        template = ROOT / template
    if (
        not template.is_file()
    ):  # 호스트에서 복사한 회차에는 예전 절대 경로가 남아 있다.
        if st["final"].get("generated_template"):
            template = Path(job) / "template_generated.xlsx"
        else:
            template = Path(job) / "inputs" / template.name
    target, info = export.export(job, template, st["template_rows"], rows, episode)
    if st["final"].get("generated_template"):
        target = target.rename(
            target.with_name(target.stem + "_템플릿없음_검토용.xlsx")
        )
    gemini = {int(k): v for k, v in (st["final"].get("gemini") or {}).items()}
    codex = codex_review.suggestions(job)
    listed = review_list.build(
        rows, st["template_rows"], issues, gemini, codex, done=set(st["corrections"])
    )
    done = set(st["corrections"])
    listed = [i for i in listed if i["n"] not in done]
    review_list.write(
        job / "out" / f"EP{episode:02d}_확인목록.xlsx",
        listed,
        [f"EP{episode:02d} · 검토 반영 {len(done)}행 · 남은 확인 {len(listed)}행"],
    )
    original = {r["n"]: r for r in st["final"]["rows"]}
    reviewed = [
        (n, c)
        for n, c in st["corrections"].items()
        if c.get("speaker") is not None or c["action"] == "confirm"
    ]
    kept = sum(
        1
        for n, c in reviewed
        if (c.get("speaker") or original[n]["speaker"]) == original[n]["speaker"]
    )
    stats = {
        "reviewed_speaker_rows": len(reviewed),
        "tool_speaker_kept": kept,
        "tool_speaker_accuracy_on_reviewed": (
            round(kept / len(reviewed), 3) if reviewed else None
        ),
        "text_changed": sum(
            1 for _, c in st["corrections"].items() if c.get("es") is not None
        ),
    }
    dump(job / "review_stats.json", stats)
    learning_report = learning.run(
        job, force=load(job / "learning_force.json", {}).get("force", False)
    )
    try:
        style = style_learning.suggest(job)
    except (
        RuntimeError
    ) as error:  # Claude 사용 한도에 도달하거나 CLI가 없어도 나머지 수정 사항은 반영한다.
        style = {"status": "error", "error": str(error)[:300], "suggestions": []}
    result.update(
        file=target.name,
        stats=stats,
        remaining=len(listed),
        learning=learning_report,
        style=style,
        learned=learning_report.get("new_samples", 0),
    )
    dump(job / "final_reviewed.json", {"rows": rows})
    return result
