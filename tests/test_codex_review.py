from openpyxl import Workbook, load_workbook

from ct.core.util import dump
from ct.review import codex_review, review_apply


def make_job(tmp_path):
    job = tmp_path / "EP10"
    job.mkdir()
    rows = [
        {
            "n": 1,
            "speaker": "SUNNY",
            "es": "¿Hay un problema?",
            "ko": "여기 아주 깨끗하다",
            "en": "",
            "flags": [],
            "voice_guess": "SUNNY",
            "voice_level": "auto",
        },
        {
            "n": 2,
            "speaker": "TOTO",
            "es": "¡Hello!",
            "ko": "헬로",
            "en": "",
            "flags": ["caption_set_tag"],
            "voice_guess": "TOTO",
            "voice_level": "low",
        },
        {
            "n": 3,
            "speaker": "SY",
            "es": "Vamos, hermano.",
            "ko": "가자 형",
            "en": "",
            "flags": [],
            "voice_guess": "MJ",
            "voice_level": "low",
        },
    ]
    tpl = [
        {
            "n": n,
            "start": f"00:00:0{n},000",
            "end": f"00:00:0{n},900",
            "start_ms": n * 1000,
            "end_ms": n * 1000 + 900,
        }
        for n in (1, 2, 3)
    ]
    dump(job / "final.json", {"rows": rows, "template": str(tmp_path / "t.xlsx")})
    dump(job / "template_rows.json", tpl)
    dump(job / "rows_signature.json", {"sig": "abc"})
    return job


def answer(path, lines):
    book = Workbook()
    ws = book.active
    ws.title = "검수결과"
    ws.append(codex_review.RESULT_HEADER)
    for line in lines:
        ws.append(line)
    book.save(path)


def test_package_has_every_line_and_locks_caption_speakers(tmp_path, monkeypatch):
    monkeypatch.setattr(codex_review, "OUT_ROOT", tmp_path / "out")
    job = make_job(tmp_path)
    folder = codex_review.export(job, 10)
    assert {p.name for p in folder.iterdir()} == {
        "검수용_EP10.xlsx",
        "검수결과.xlsx",
        "작품정보.md",
        "CODEX_검수지침.md",
    }
    ws = load_workbook(folder / "검수용_EP10.xlsx")["검수"]
    table = [[c.value for c in r] for r in ws.iter_rows()]
    assert [r[0] for r in table[1:]] == [1, 2, 3]
    assert (
        table[2][7] == "자막 이름표"
        and table[2][8] == "Y"
        and table[3][7] == "내용으로 판단"
        and not table[3][8]
    )
    assert "MJ" in (folder / "작품정보.md").read_text(
        "utf-8"
    ) and "절대 하지 말 것" in (folder / "CODEX_검수지침.md").read_text("utf-8")
    answer(
        folder / "검수결과.xlsx",
        [[1, "번역", "x", "Aquí está muy limpio.", "반대 뜻", "높음"]],
    )
    codex_review.export(
        job, 10
    )  # 검수 자료를 다시 만들어도 Codex가 작성한 답안은 보존한다.
    assert load_workbook(folder / "검수결과.xlsx").active.max_row == 2


def test_import_checks_each_proposal_and_lists_them_first(tmp_path):
    job = make_job(tmp_path)
    path = tmp_path / "검수결과.xlsx"
    answer(
        path,
        [
            [
                1,
                "번역",
                "¿Hay un problema?",
                "Aquí está muy limpio.",
                "원문은 깨끗하다",
                "높음",
            ],  # 채택 대상
            [2, "외국어", "¡Hello!", "¡Hola!", "외국어 그대로", "높음"],  # 채택 대상
            [
                3,
                "화자",
                "SY",
                "MJ",
                "형이라 부름",
                "보통",
            ],  # 화자 변경은 요청하지 않는다.
            [
                3,
                "이름",
                "",
                "Vamos, Seo-yeon.",
                "",
                "높음",
            ],  # 이름 변경도 요청하지 않는다.
            [9, "번역", "", "Hola", "", "높음"],  # 존재하지 않는 행
            [
                1,
                "번역",
                "¿Hay un problema?",
                "¿Hay un problema?",
                "",
                "높음",
            ],  # 수정 전후가 같은 제안
        ],
    )
    result = codex_review.import_results(job, path)
    assert result["accepted"] == 2 and len(result["rejected"]) == 4
    whys = " | ".join(r["why"] for r in result["rejected"])
    assert all(
        w in whys
        for w in (
            "받지 않는 종류 '화자'",
            "받지 않는 종류 '이름'",
            "시트에 없는 번호",
            "지금 대사와 같음",
        )
    )
    items = {i["n"]: i for i in review_apply.items(job, 3)}
    assert (
        items[1]["priority"] == 1
        and items[1]["codex"][0]["es"] == "Aquí está muy limpio."
    )
    assert items[2]["codex"][0]["es"] == "¡Hola!"
    dump(
        job / "rows_signature.json", {"sig": "changed"}
    )  # 회차를 다시 실행하면 이전 제안은 더 이상 적용할 수 없다.
    assert codex_review.suggestions(job) == {}


def test_bad_header_is_explained(tmp_path):
    job = make_job(tmp_path)
    path = tmp_path / "x.csv"
    path.write_text("row,fix\n1,Hola\n", "utf-8")
    try:
        codex_review.import_results(job, path)
    except ValueError as error:
        assert "머리글" in str(error)
    else:
        raise AssertionError("no error")
