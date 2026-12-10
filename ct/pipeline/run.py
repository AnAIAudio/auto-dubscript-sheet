"""Run the pipeline for one episode. Each step caches its output under jobs/EPxx/, so reruns resume.

docker compose exec app python -m ct.pipeline.run --show <작품> --ep 2 --video 영상.mp4 --template 템플릿.xlsx --en-srt 영어자막.srt
docker compose exec app python -m ct.pipeline.run --ep 2 ... --until asr         # stop after a step (inputs | audio | asr | attach | speaker | translate)
docker compose exec app python -m ct.pipeline.run --ep 2 ... --gemini            # also cross-check uncertain speakers with Gemini (slow)
"""

import argparse
import fcntl
import hashlib
import json
import re
import sys
import threading
import time
from pathlib import Path

from ct.core.container_runtime import prepare_data
from ct.core.util import dump, load
from ct.media import audio, captions, sound_cues
from ct.pipeline import inputs
from ct.review import review_list
from ct.shows import show
from ct.speakers import crosscheck_gemini, enroll, speaker, speaker_critic
from ct.transcription import (
    asr_groq,
    attach,
    english_ref,
    rows_from_audio,
    script_ko,
    timing,
)
from ct.translation import briefing, emotion, fit, rules, translate, translation_critic
from ct.workbooks import export

STEPS = ("inputs", "audio", "asr", "attach", "speaker", "translate", "all")


def main(argv=None):
    prepare_data()

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--show", required=True, help="작품 (shows/<이름>)")
    parser.add_argument("--ep", type=int, required=True, help="회차 번호 (예: 2)")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument(
        "--template",
        type=Path,
        help="번호·시간 기준 xlsx (시트 SRT). 없으면 음성으로 행을 만듦 (납품용 아님)",
    )
    parser.add_argument(
        "--en-srt", type=Path, help="회차 일치 검사에 쓰는 영어 SRT (권장)"
    )
    parser.add_argument(
        "--es-srt", type=Path, help="스페인어 초벌 SRT (번역 참고용, 선택)"
    )
    parser.add_argument(
        "--ko-script",
        type=Path,
        help="한글 대본 (.docx/.txt, 화자 포함·시간 없음): 한국어와 화자를 대본에서 가져옴",
    )
    parser.add_argument("--until", choices=STEPS, default=STEPS[-1])
    parser.add_argument(
        "--snap",
        action="store_true",
        help="줄마다 시작·끝을 Whisper 단어 시각에 맞춤 (기본 꺼짐, 흔들림 있음)",
    )
    parser.add_argument(
        "--no-briefing", action="store_true", help="회차 브리핑(인터넷 조사) 건너뛰기"
    )
    parser.add_argument(
        "--critic",
        action="store_true",
        help="화자 비평(대화 흐름으로 의심 줄 표시, 화자는 안 바꿈)",
    )
    parser.add_argument(
        "--no-emotion",
        action="store_true",
        help="감정 태그(소리 단서 + 문맥으로 [happy][shout]) 건너뛰기",
    )
    parser.add_argument(
        "--no-tcritic",
        action="store_true",
        help="번역 비평(뜻 오류 찾기→검증→고침) 건너뛰기",
    )
    parser.add_argument(
        "--no-fit",
        action="store_true",
        help="길이 맞춤(긴 줄 줄이기 → 뜻 검증) 건너뛰기",
    )
    parser.add_argument(
        "--gemini",
        action="store_true",
        help="애매한 행을 Gemini로 교차검증 (느림: 회차당 약 1.5시간)",
    )
    args = parser.parse_args(argv)

    show.use(args.show, process=True)
    job = show.current().job(args.ep)
    job.mkdir(parents=True, exist_ok=True)
    # one run per episode at a time: a run left over from a server restart must not race a new one
    lock = open(job / ".run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(
            f"이 회차는 이미 다른 실행이 처리 중이에요 ({job.name}). 끝날 때까지 기다려 주세요."
        )
        return 3
    timings, started = {}, time.monotonic()

    def step(name):
        timings[name] = round(time.monotonic() - clock[0], 1)
        clock[0] = time.monotonic()
        print(f"✓ {name} ({timings[name]}초)")

    clock = [time.monotonic()]

    def check_inputs():
        try:
            lines, report = inputs.check(args.template, args.video, args.en_srt)
        except inputs.InputError as error:
            dump(job / "inputs_report.json", {"ok": False, "error": str(error)})
            print(f"✗ 중단: {error}")
            return None
        dump(job / "template_rows.json", lines)
        dump(
            job / "inputs_report.json",
            {"ok": True, "generated_template": generated, **report},
        )
        print(
            f"  템플릿 {report['rows']}행, 영상 {report['video_duration_ms'] / 60000:.1f}분"
            + (
                f", SRT 시간 일치 {report['timecode_match_ratio']:.1%}"
                if "timecode_match_ratio" in report
                else ""
            )
        )
        for warning in report["warnings"]:
            print(f"  ! {warning}")
        return lines

    generated = args.template is None
    print(f"[1] 입력 검사 · {show.current().title} EP{args.ep:02d}")
    if generated:
        print(
            "  템플릿 없음 → 3단계 뒤 음성으로 번호·시간 행을 만들어요 (납품용 아님, 검토·시연용)"
        )
        lines = None
    else:
        lines = check_inputs()
        if lines is None:
            return 2
    step("inputs")
    if args.until == "inputs":
        return 0

    # [1-1] episode briefing (web research) runs beside audio/transcription; translation waits for it
    briefing_result = {}

    def run_briefing():
        try:
            briefing_result["value"] = briefing.brief(job, args.ep, log=lambda m: None)
        except Exception as error:  # limit or network: the episode goes on without it
            briefing_result["error"] = f"{type(error).__name__}: {str(error)[:200]}"

    briefing_thread = None
    if not args.no_briefing:
        briefing_thread = threading.Thread(target=run_briefing, daemon=True)
        briefing_thread.start()
        print(
            "[1-1] 회차 브리핑 시작 (이 회차의 장소·미션·게스트를 인터넷에서 조사, 받아쓰기와 동시에)"
        )

    print("[2] 오디오 추출·분할")
    flac, meta = audio.extract(args.video, job)
    chunks = audio.split(flac, job, meta["audio_duration_ms"])
    print(f"  {len(chunks)}조각, 최대 {max(c['bytes'] for c in chunks) / 2**20:.1f}MB")
    step("audio")
    if args.until == "audio":
        return 0

    print("[3] Groq 한국어 받아쓰기")
    try:
        result = asr_groq.run(
            chunks, job, prompt=show.current().text("asr_prompt") or None
        )
    except asr_groq.QuotaExhausted as error:
        print(f"✗ {error}")
        return 3
    print(
        f"  구간 {result['segment_count']}개, API 호출 {result['api_calls']}회, 표시 {result['flag_counts']}"
    )
    step("asr")
    if args.until == "asr":
        return 0

    if generated and args.ko_script and args.es_srt:
        args.template = rows_from_audio.template_from_srt(
            job / "template_generated.xlsx",
            args.es_srt,
            until_ms=meta["audio_duration_ms"],
        )
        print(
            f"[3-1] 스페인어 초벌 SRT 줄로 행 만들기 → {args.template.name} (영상이 끝난 뒤 자막은 뺌)"
        )
        lines = check_inputs()
        if lines is None:
            return 2
    elif (
        generated and args.en_srt
    ):  # English SRT cues carry the client's timing: rows match it 1:1
        args.template = rows_from_audio.template_from_srt(
            job / "template_generated.xlsx",
            args.en_srt,
            until_ms=meta["audio_duration_ms"],
        )
        print(
            f"[3-1] 영어 SRT 줄로 행 만들기 → {args.template.name} (영상이 끝난 뒤 자막은 뺌)"
        )
        lines = check_inputs()
        if lines is None:
            return 2
    elif generated:
        args.template = rows_from_audio.write_template(
            job / "template_generated.xlsx", result
        )
        print(f"[3-1] 음성으로 행 만들기 → {args.template.name}")
        lines = check_inputs()
        if lines is None:
            return 2

    if not generated:
        print("[3-2] 타임코드 보정 (실제 말소리 기준)")
        lines, timing_report = timing.correct(lines, result, snap=args.snap)
        dump(job / "timing_report.json", timing_report)
        dump(job / "template_rows.json", lines)
        moved = [s["offset_ms"] for s in timing_report["sections"]]
        print(
            f"  5분 구간별 밀림(ms) {moved}"
            + (
                " → 보정함"
                if timing_report["big_shift"]
                else " → 0.5초 미만, 템플릿 시간 유지"
            )
            + (
                f" · 확인 필요 {timing_report['near_jump_rows']}줄"
                if timing_report["near_jump_rows"]
                else ""
            )
        )
        step("timing")

    # Review corrections are keyed by line number: if the lines changed since they were made,
    # set them aside instead of applying them to the wrong lines.
    signature = hashlib.sha256(
        json.dumps([(r["n"], r["start_ms"], r["end_ms"]) for r in lines]).encode()
    ).hexdigest()
    previous = load(job / "rows_signature.json", {}).get("sig")
    if (
        (job / "corrections.json").is_file()
        and previous is not None
        and previous != signature
    ):
        stale = job / f"corrections_old_{int(time.time())}.json"
        (job / "corrections.json").rename(stale)
        print(
            f"  ! 행이 바뀌어서 이전 검토 기록을 {stale.name}로 옮겨 두었어요 (적용 안 함)"
        )
    dump(job / "rows_signature.json", {"sig": signature})
    if not generated:  # a real template now: drop review-only files made without one
        for old in (job / "out").glob("*_템플릿없음_검토용.xlsx"):
            old.unlink()

    print("[4] 템플릿 행에 대사 붙이기")
    attached, attach_report = attach.attach(lines, result)
    dump(job / "attached.json", attached)
    dump(job / "attach_report.json", attach_report)
    print(
        f"  시간 차이 {attach_report['global_offset_ms']}ms"
        + (" ⚠ 0.5초 초과 구간 있음" if attach_report["offset_warning"] else "")
        + f", 한국어 붙은 행 {attach_report['rows_with_korean']}/{attach_report['rows']}, "
        f"표시 {attach_report['flag_counts']}"
    )
    script_speakers, script_guesses = {}, {}
    if args.ko_script:
        print("[4-1] 한글 대본 맞추기 (대본 줄을 음성에 맞춰 행마다 한국어·화자)")
        script_speakers, script_guesses, script_report = script_ko.apply(
            job, attached, result, args.ko_script
        )
        dump(job / "attached.json", attached)
        dump(job / "script_report.json", script_report)
    step("attach")
    if args.until == "attach":
        return 0

    # [5] captions run beside the voice and translation steps (local CPU work while Claude translates)
    caption_result = {}

    def read_captions():
        if not audio.has_video(args.video):
            caption_result["error"] = (
                "화면이 없는 파일(소리만)이라 화면 자막을 읽을 수 없어요"
            )
            return
        try:
            caption_result["rows"] = captions.read(
                job, attached, args.video, log=lambda m: None
            )
        except (
            Exception
        ) as error:  # captions only help; never stop the episode for them
            caption_result["error"] = f"{type(error).__name__}: {error}"

    caption_thread = threading.Thread(target=read_captions, daemon=True)
    caption_thread.start()
    print("[5] 화면 자막 읽기 시작 (이름표·자막 색, 번역과 동시에 진행)")

    sound_result, sound_thread = {}, None
    if not args.no_emotion:
        # load torchaudio here first: the sound thread and the voice step importing it at the same moment
        # break each other ("partially initialized module 'torchaudio.functional'")
        import torchaudio.functional  # noqa: F401

        def read_sound():
            try:
                sound_result["cues"] = sound_cues.compute(
                    job, attached, flac, log=lambda m: None
                )
            except (
                Exception
            ) as error:  # cues only help the emotion tags; never stop the episode for them
                sound_result["error"] = f"{type(error).__name__}: {error}"

        sound_thread = threading.Thread(target=read_sound, daemon=True)
        sound_thread.start()
        print(
            "[5-2] 소리 단서 읽기 시작 (음량·웃음·한숨 등, 감정 태그용, 번역과 동시에 진행)"
        )

    if (
        not (show.voices() / "centroids.npz").is_file()
        and not (show.voices() / "learned.npz").is_file()
    ):
        print("[5-1] 첫 회차: 화면 이름표 자막으로 목소리 자동 등록")
        vectors = speaker.row_vectors(
            job, attached
        )  # voice data while the captions are read beside it
        caption_thread.join()
        enroll.from_captions(job, attached, vectors, caption_result.get("rows", {}))
        step("enroll")

    print("[6] 목소리로 화자 판별")
    speakers, summary = speaker.identify(job, attached)
    if (
        script_speakers
    ):  # the script names the speaker: kept unless the content clearly says otherwise
        for s in speakers:
            if s["n"] in script_speakers:
                s.update(
                    voice_guess=script_speakers[s["n"]],
                    level="auto",
                    votes={},
                    flags=sorted(set(s["flags"]) | {"script"}),
                )
            elif (
                s["n"] in script_guesses
            ):  # script line placed by order only: a strong hint, not settled
                s.update(voice_guess=script_guesses[s["n"]], level="mid", votes={})
        summary = {**summary, "no_voices": False}
        print(
            f"  대본 화자 {len(script_speakers)}행 · 목소리 판단 {len(speakers) - len(script_speakers)}행"
        )
    if summary.get("no_voices"):
        print(
            "  등록된 목소리가 없어 이번 회차는 내용으로만 화자를 정해요. 검토에서 견본을 고르면 다음부터 목소리를 써요."
        )
    print(
        f"  자동 {summary['levels']['auto']} · 보통 {summary['levels']['mid']} · 낮음 {summary['levels']['low']}"
        + (" (임시 등록 목소리 사용)" if summary["enrolled_provisional"] else "")
    )
    step("speaker")
    if args.until == "speaker":
        return 0

    notes = ""
    if briefing_thread:
        print("[6-2] 회차 브리핑 반영")
        briefing_thread.join()
        found = briefing_result.get("value")
        if found:
            b = found["briefing"]
            notes = briefing.prompt_block(found)
            print(f"  {b['summary_ko'][:120]}")
            print(
                f"  출처 {len(b['sources'])}개 · 다른 화자 {[p['code_hint'] for p in b['people']]} · 메모 {len(b['notes_es'])}줄"
            )
        else:
            print(
                "  ! 브리핑 없음: "
                + briefing_result.get(
                    "error", "이 회차 정보를 인터넷에서 찾지 못했어요"
                )
                + " (작품 정보만으로 진행)"
            )
        step("briefing")

    episode_notes = (
        job / "episode_notes.md"
    )  # checked facts about this episode (who is who), written by a person or Claude
    if episode_notes.is_file():
        notes = (notes + "\n\n" if notes else "") + episode_notes.read_text(
            "utf-8"
        ).strip()
        print(f"  회차 메모 반영 ({episode_notes.name})")

    english = None
    if show.current().profile.get(
        "english_reference"
    ):  # shows hosted in English: English audio + burned-in subtitles
        print("[6-3] 영어 원문 참고 (영어 받아쓰기 + 화면 영어 자막)")
        english = english_ref.build(
            job,
            args.video,
            attached,
            chunks,
            prompt=show.current().text("asr_prompt_en") or None,
        )
        print(
            f"  영어 받아쓰기 {sum(bool(v['en_audio']) for v in english.values())}줄 · 화면 자막 {sum(bool(v['en_sub']) for v in english.values())}줄"
        )

    print("[7] 번역 + 화자 최종 판단 (Claude)")
    try:
        final, tsum = translate.translate(
            job,
            attached,
            speakers,
            en_srt=args.en_srt,
            es_srt=args.es_srt,
            episode_notes=notes,
            english=english,
        )
    except RuntimeError as error:
        limit = re.search(r"hit your .*?limit.*?resets ([^)]*\))", str(error))
        print(
            "✗ Claude 사용량 한도에 걸렸어요. "
            + (f"{limit[1]}에 풀려요. " if limit else "")
            + "끝난 번역 묶음은 저장돼 있으니, 그 뒤 '다시 돌리기'를 누르면 이어서 해요."
            if limit
            else f"✗ 번역 실패: {error}"
        )
        return 6
    print(
        f"  {tsum['rows']}행 · 묶음 {tsum['batches']}개 (새로 호출 {tsum['called']}) · 화자 {tsum['speakers']}"
    )
    if tsum["problems"]:
        print(f"  ! 문제 {len(tsum['problems'])}건: {tsum['problems'][:3]}")
    step("translate")
    if args.until == "translate":
        return 0

    gemini_answers = None
    if args.gemini:
        print(f"[8] Gemini 교차검증 ({crosscheck_gemini.MODEL}, 애매한 행만)")
        try:
            result = crosscheck_gemini.run(job, attached, speakers, final)
            gemini_answers = {int(n): a for n, a in result["answers"].items()}
            print(
                f"  장면 {result['scenes']}개, 새 호출 {result['calls']}회, 답 {len(gemini_answers)}행"
            )
        except (crosscheck_gemini.GeminiQuota, RuntimeError) as error:
            print(f"  ! Gemini 건너뜀: {error}")
        step("gemini")
    else:
        print("[8] Gemini 교차검증: 꺼짐 (--gemini 로 켜기)")

    print("[8-1] 화면 자막으로 화자 확인")
    caption_thread.join()
    if "rows" in caption_result:
        found = caption_result["rows"]
        changed = captions.apply(final, found)
        print(
            f"  자막으로 확인 {len(found)}줄 ({captions.summary(found)}) · 화자 바꿈 {changed}줄"
        )
    else:
        print(f"  ! 자막 읽기 건너뜀: {caption_result.get('error', '알 수 없음')}")
    step("captions")

    if args.critic:
        print("[8-2] 화자 비평 (대화 흐름으로 의심 줄 찾기 → 검증 → 확인 목록 1순위)")
        try:
            final, critic_report = speaker_critic.run(job, final, notes)
            print(
                f"  의심 {critic_report['found']}줄 → 검증 통과 {len(critic_report['doubts'])}줄 (화자는 안 바꿈)"
            )
        except RuntimeError as error:
            print(f"  ! 화자 비평 건너뜀: {str(error)[:200]}")
        step("critic")

    if not args.no_tcritic:
        print(
            "[8-3] 번역 비평 (뜻·숫자·부정·주어·이름·존댓말 오류 → 검증 → 고침, 고친 줄은 1순위 확인)"
        )
        try:
            final, tcritic_report = translation_critic.run(job, final, lines, notes)
        except RuntimeError as error:
            print(f"  ! 번역 비평 건너뜀: {str(error)[:200]}")
        step("tcritic")

    if not args.no_fit:
        print("[8-5] 길이 맞춤 (시간보다 긴 줄 줄이기 → 뜻 검증 → 글자 수 확인)")
        try:
            final, _ = fit.run(job, final, lines)
        except RuntimeError as error:
            print(f"  ! 길이 맞춤 건너뜀: {str(error)[:200]}")
        step("fit")

    if sound_thread:
        print("[8-4] 감정 태그 (문맥 + 소리 단서 → 대사 앞 [happy][shout])")
        sound_thread.join()
        cues = sound_result.get("cues") or {}
        if "error" in sound_result:
            print(f"  ! 소리 단서 없이 진행: {sound_result['error'][:160]}")
        else:
            print(f"  소리 단서 {sound_cues.summary(cues)}")
        try:
            final, _ = emotion.run(job, final, cues, notes)
        except RuntimeError as error:
            print(f"  ! 감정 태그 건너뜀: {str(error)[:200]}")
        step("emotion")

    print("[9] 규칙 검수")
    issues, rsum = rules.check(final, lines)
    if rsum["errors"]:
        final, _ = translate.fix(job, final, issues)
        issues, rsum = rules.check(final, lines)
    dump(job / "rules_report.json", {"summary": rsum, "issues": issues})
    dump(
        job / "final.json",
        {
            "rows": final,
            "gemini": gemini_answers or {},
            "generated_template": generated,
            "template": str(Path(args.template).resolve()),
            "speakers": tsum["speakers"],
        },
    )
    print(f"  오류 {rsum['errors']} · 확인 {rsum['review']} · {rsum['by_code']}")
    step("rules")

    print("[10] 최종 엑셀")
    if rsum["errors"]:
        print(
            f"✗ 규칙 오류 {rsum['errors']}건이 남아 납품 파일을 만들지 않았어요. rules_report.json을 보세요."
        )
        return 5
    target, exported = export.export(job, args.template, lines, final, args.ep)
    if generated:  # not the client timing: make that impossible to miss
        target = target.rename(
            target.with_name(target.stem + "_템플릿없음_검토용.xlsx")
        )
    print(
        f"  {target.name} · 쓴 칸 {exported['cells_written']} (시간 보정 {exported['times_changed']}칸) · 보존 검사 통과({exported['writer']})"
    )
    step("export")

    print("[11] 확인 목록")
    items = review_list.build(final, lines, issues, gemini_answers)
    counts = {p: sum(i["priority"] == p for i in items) for p in (1, 2, 3)}
    list_path = job / "out" / f"EP{args.ep:02d}_확인목록.xlsx"
    total = time.monotonic() - started
    review_list.write(
        list_path,
        items,
        [
            f"EP{args.ep:02d} · 템플릿 {len(lines)}행 · 처리 {total / 60:.1f}분",
            f"확인 목록 {len(items)}행 = 우선순위1 {counts[1]} · 2 {counts[2]} · 3 {counts[3]}",
            "우선순위1: 규칙·Gemini 불일치·자동 판정 뒤집음·역할명·노래 행 / 2: 목소리 약함·받아쓰기 없음 / 3: 목소리 보통·대사 김",
            f"화자: {tsum['speakers']}",
            f"Gemini 교차검증: {'켜짐' if args.gemini else '꺼짐'}",
            *(
                [
                    "⚠ 템플릿 없이 음성으로 만든 번호·시간 → 고객 템플릿과 다름. 납품 전 템플릿으로 다시 실행"
                ]
                if generated
                else []
            ),
            "정답지(시험 회차, 30행) 기준: 목소리 '자동' 행 11/11 정답 → 목록에서 제외",
        ],
    )
    print(
        f"  {list_path.name} · {len(items)}행 (1순위 {counts[1]} · 2순위 {counts[2]} · 3순위 {counts[3]})"
    )
    step("review")

    dump(
        job / "timings.json", {**timings, "total": round(time.monotonic() - started, 1)}
    )
    print(f"완료 · 총 {time.monotonic() - started:.0f}초 · 결과 {job / 'out'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
