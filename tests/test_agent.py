import json
import zipfile

import numpy as np
import pytest
from openpyxl import Workbook

from ct.shows import agent, show
from ct.speakers import enroll, speaker
from ct.translation import rules


@pytest.fixture
def new_show(tmp_path, monkeypatch, temp_show):
    monkeypatch.setattr(agent, "SHOWS", show.SHOWS)
    return "new-one"


def fake_draft(**over):
    d = {
        "kind": "drama",
        "title_ko": "사내 맞선",
        "title_es": "Propuesta laboral",
        "summary_ko": "요약",
        "program_es": "un drama coreano de romance en una oficina",
        "cast": [
            {
                "code": "T.M",
                "name_ko": "강태무",
                "aliases": ["태무", "사장님"],
                "es": "Tae-mu",
                "description_ko": "사장",
                "main": True,
                "sources": ["S1"],
                "confidence": "alta",
            },
            {
                "code": "H.R",
                "name_ko": "신하리",
                "aliases": ["하리"],
                "es": "Ha-ri",
                "description_ko": "직원",
                "main": True,
                "sources": ["S1"],
                "confidence": "alta",
            },
        ],
        "relations_es": "Tae-mu es jefe de Ha-ri.",
        "relations_ko": "태무가 하리의 상사",
        "non_cast_es": "su papel numerado",
        "guide_code": "",
        "tone_ko": "로맨틱 코미디",
        "style_md": "## Programa y elenco\n- Drama de oficina.",
        "spellings": [{"ko": "강태무", "es": "Kang Tae-mu"}],
        "asr_terms": ["태무", "하리"],
        "caption_roles": [],
        "questions_ko": ["하리의 나이는?"],
    }
    d.update(over)
    return d


def test_materials_are_read_and_failures_explained(new_show, tmp_path):
    _, materials, _ = agent.folders(new_show)
    materials.mkdir(parents=True)
    (materials / "links.txt").write_text("https://example.test/a\n", "utf-8")
    (materials / "notes.txt").write_text("하리는 28살이에요.", "utf-8")
    book = Workbook()
    book.active.append(["회차", "배역", "배우"])
    book.active.append([1, "신하리", "김세정"])
    book.save(materials / "voice_model.xlsx")
    with zipfile.ZipFile(materials / "memo.docx", "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:p><w:t>태무는 사장</w:t></w:p></w:document>",
        )
    (materials / "poster.png").write_bytes(b"\x89PNG")

    class Refuse:
        def get(self, *a, **k):
            return type("R", (), {"status_code": 403, "content": b""})()

    got = {s["name"]: s for s in agent.read_materials(new_show, session=Refuse())}
    assert (
        not got["https://example.test/a"]["ok"]
        and "403" in got["https://example.test/a"]["error"]
    )
    assert "28살" in got["붙여 넣은 글"]["text"]
    assert "신하리\t김세정" in got["voice_model.xlsx"]["text"]
    assert "태무는 사장" in got["memo.docx"]["text"]
    assert not got["poster.png"]["ok"]


def _worker(prompt):
    for name, (_, body) in agent.WORKERS.items():
        if body in prompt:
            return name
    return None


def test_draft_researches_the_web_then_drafts_and_caches(new_show):
    _, materials, _ = agent.folders(new_show)
    materials.mkdir(parents=True)
    (materials / "notes.txt").write_text("강태무는 사장, 신하리는 직원.", "utf-8")
    calls = []

    def ask(prompt, schema, model, tools=(), **kw):
        worker = _worker(prompt)
        calls.append(worker or ("check" if "사실 확인 담당" in prompt else "draft"))
        if worker:  # 2단계: 주제별 조사 작업 세 개
            assert "강태무는 사장" in prompt and set(tools) == {"WebSearch", "WebFetch"}
            if worker == "people":
                return {
                    "findings": [
                        {
                            "topic": "나이",
                            "fact_ko": "신하리 28세",
                            "url": "https://www.news.test/x",
                            "source_kind": "기사",
                            "confidence": "보통",
                        },
                        {
                            "topic": "x",
                            "fact_ko": "근거 없음",
                            "url": "",
                            "source_kind": "기타",
                            "confidence": "낮음",
                        },
                    ],
                    "searched": ["사내 맞선 등장인물"],
                }, {}
            if worker == "names":
                return {
                    "findings": [
                        {
                            "topic": "표기",
                            "fact_ko": "Kang Tae-moo",
                            "url": "https://netflix.test/t",
                            "source_kind": "방송사·OTT",
                            "confidence": "높음",
                        },
                        {
                            "topic": "표기",
                            "fact_ko": "Shin Ha-ri",
                            "url": "https://wiki.test/h",
                            "source_kind": "위키",
                            "confidence": "보통",
                        },
                    ],
                    "searched": [],
                }, {}
            return {
                "findings": [
                    {
                        "topic": "형식",
                        "fact_ko": "오피스 로맨스",
                        "url": "https://wiki.test/f",
                        "source_kind": "위키",
                        "confidence": "높음",
                    }
                ],
                "searched": [],
            }, {}
        if (
            "사실 확인 담당" in prompt
        ):  # 2-2단계: 공식 출처를 제외하고 인물·이름 정보만 검증한다.
            assert (
                "W1." in prompt
                and "W3." in prompt
                and "Kang Tae-moo (원래" not in prompt
            )
            return {
                "checks": [
                    {
                        "id": "W1",
                        "status": "확인",
                        "url": "https://m.other.test/y",
                        "note_ko": "",
                    },
                    {
                        "id": "W3",
                        "status": "확인",
                        "url": "https://wiki.test/other",
                        "note_ko": "",
                    },
                ]
            }, {}
        assert (
            "### S1" in prompt
            and "W1. [나이] 신하리 28세" in prompt
            and "근거 없음" not in prompt
        )
        assert (
            "교차 확인: 다른 사이트에서도 확인" in prompt
            and "교차 확인: 출처 1곳뿐" in prompt
        )
        return fake_draft(), {}

    first = agent.draft(new_show, "사내 맞선", "드라마", ask=ask, log=lambda m: None)
    again = agent.draft(new_show, "사내 맞선", "드라마", ask=ask, log=lambda m: None)
    assert sorted(calls) == [
        "check",
        "draft",
        "format",
        "names",
        "people",
    ]  # 각각 한 번 실행한 뒤에는 캐시를 쓴다.
    web = {w["id"]: w for w in first["web"]}
    assert web["W1"]["check"]["status"] == "확인"
    assert web["W2"]["check"]["status"] == "공식"
    assert (
        web["W3"]["check"]["status"] == "못 찾음"
    )  # 같은 사이트를 두 번 인용해도 독립된 두 번째 출처가 아니다.
    assert (
        web["W4"]["check"]["status"] == "안 함"
    )  # 프로그램 형식에 관한 사실은 교차 검증 대상에서 제외한다.
    assert (
        first["check"]["checked"] == 2 and first["workers"]["people"]["findings"] == 1
    )
    assert again["draft"]["cast"][0]["code"] == "T.M"


def test_one_researcher_failing_keeps_the_others_and_retries_later(new_show):
    state = {"fail": True, "people": 0}

    def ask(prompt, schema, model, tools=(), **kw):
        worker = _worker(prompt)
        if worker == "people":
            state["people"] += 1
            if state["fail"]:
                raise RuntimeError("hit your limit")
        if worker:
            return {
                "findings": [
                    {
                        "topic": worker,
                        "fact_ko": worker,
                        "url": f"https://{worker}.test/",
                        "source_kind": "기사",
                        "confidence": "보통",
                    }
                ],
                "searched": [],
            }, {}
        return {"checks": []}, {}

    first = agent.research(
        new_show, "사내 맞선", "드라마", [], ask=ask, log=lambda m: None
    )
    assert (
        "error" in first["workers"]["people"]
        and len(first["findings"]) == 2
        and first["key"] is None
    )
    state["fail"] = False
    second = agent.research(
        new_show, "사내 맞선", "드라마", [], ask=ask, log=lambda m: None
    )
    assert len(second["findings"]) == 3 and second["key"] and state["people"] == 2


def test_conflicts_and_domains():
    assert (
        agent.domain("https://www.news.test/a")
        == agent.domain("https://m.news.test/b")
        == "news.test"
    )
    found = {
        "findings": [
            {
                "topic": "나이",
                "fact_ko": "28세",
                "url": "https://a.test",
                "source_kind": "기사",
                "confidence": "보통",
                "check": {
                    "status": "다름",
                    "url": "https://b.test",
                    "note_ko": "29세라고 함",
                },
            }
        ]
    }
    text = agent.research_material(found)
    assert "다르게 말함: 29세라고 함 (https://b.test)" in text


def test_research_tools_are_limited():
    from ct.services import claude_cli

    with pytest.raises(ValueError):
        claude_cli.ask("x", {}, tools=("Bash",))


def test_codes_are_checked_before_approval():
    bad = fake_draft(
        cast=[
            {**fake_draft()["cast"][0], "code": "강태무"},
            {**fake_draft()["cast"][1], "code": "MESERO 1"},
        ]
    )
    problems = agent.check_draft(bad)
    assert any("로마자" in p for p in problems) and any("역할명" in p for p in problems)
    long = fake_draft(cast=[{**fake_draft()["cast"][0], "code": "KANG TAE-MU"}])
    assert any("길어요" in p for p in agent.check_draft(long))
    dupes = fake_draft(cast=[fake_draft()["cast"][0], fake_draft()["cast"][0]])
    assert any("같은 화자 코드" in p for p in agent.check_draft(dupes))
    with pytest.raises(ValueError):
        agent.approve("x", bad)


def test_approval_writes_a_working_show(new_show):
    agent.approve(new_show, fake_draft())
    token = show.use(new_show)
    try:
        current = show.current()
        assert current.cast == ("T.M", "H.R")
        assert current.aliases["T.M"][0] == "강태무"
        assert (
            "Drama de oficina" in current.style()
            and "Reglas comunes" in current.style()
        )
        assert rules.valid_speaker("H.R", "Hola") and rules.valid_speaker(
            "ENFERMERA 1", "Hola"
        )
        assert not rules.valid_speaker(
            "SUNNY", "Hola"
        )  # 다른 작품의 출연자 코드는 이 작품에서 사용할 수 없다.
        assert current.guide_code == "GUÍA"
    finally:
        show._current.reset(token)


def test_auto_enrolment_from_name_tags(temp_show):
    rng = np.random.default_rng(1)
    centres = rng.normal(size=(4, 192))
    attached = [
        {"n": n, "speech_span_ms": [0, 1500], "flags": []} for n in range(1, 41)
    ]
    truth = [show.cast()[(n - 1) % 4] for n in range(1, 41)]
    vectors = speaker._norm(
        np.stack([centres[show.cast().index(c)] for c in truth])
        + rng.normal(scale=0.1, size=(40, 192))
    )
    found = {
        str(n): {"code": truth[n - 1], "how": "tag"} for n in range(1, 13)
    }  # 한 사람당 이름표 세 개
    found["13"] = {"code": "STAFF", "how": "tag"}
    found["14"] = {
        "code": truth[13],
        "how": "color",
    }  # 자막 색만으로는 음성을 등록하지 않는다.
    result = enroll.from_captions(
        "jobs/x/EP01", attached, vectors, found, log=lambda m: None
    )
    assert (
        result
        and not result["missing"]
        and all(len(v) == 3 for v in result["accepted"].values())
    )
    v, labels, _ = speaker.enrolled_vectors()
    assert len(labels) == 12
    _, votes = speaker.classify(vectors, v, labels)
    assert (
        np.mean([show.cast()[g] == t for g, t in zip(votes.argmax(axis=1), truth)])
        > 0.9
    )


def test_partly_enrolled_and_unenrolled_shows_still_run(
    temp_show, tmp_path, monkeypatch
):
    rng = np.random.default_rng(2)
    vectors = speaker._norm(rng.normal(size=(20, 192)))
    labels = np.array(
        [0, 0, 0, 1, 1, 1]
    )  # 세 번째와 네 번째 출연자는 아직 등록한 음성이 없다.
    _, votes = speaker.classify(vectors, vectors[:6], labels)
    assert (
        votes.shape == (20, 4)
        and not np.isnan(votes).any()
        and (votes[:, 2:] == 0).all()
    )
    job = tmp_path / "EP01"
    job.mkdir()
    monkeypatch.setattr(speaker, "row_vectors", lambda *a, **k: vectors)
    attached = [
        {"n": n, "flags": ["song"] if n == 1 else [], "speech_span_ms": None}
        for n in range(1, 21)
    ]
    rows, summary = speaker.identify(job, attached)
    assert (
        summary["no_voices"]
        and rows[0]["flags"] == ["song"]
        and {r["level"] for r in rows} == {"low"}
    )
    assert json.loads((job / "speakers.json").read_text("utf-8"))["summary"][
        "no_voices"
    ]


def test_worker_threads_see_the_process_show(temp_show):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as pool:
        assert (
            pool.submit(lambda: show._process["slug"]).result() != "test-show"
        )  # 요청 범위로 설정해 작업 스레드에서는 보이지 않는다.
    show.use("test-show", process=True)  # ct.pipeline.run이 작품을 설정하는 방식
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(lambda: show.current().slug).result() == "test-show"


def test_role_codes_without_number_are_flagged():
    d = fake_draft(
        non_cast_es="Por su papel en MAYÚSCULAS: MESERO 1, GUÍA; el equipo como PD."
    )
    problems = agent.check_draft(d)
    assert problems == ["출연자 외 화자 'PD': 역할 코드에는 번호를 붙여 주세요 (PD 1)."]


def test_aliases_too_close_between_people_are_flagged():
    cast = fake_draft()["cast"]
    d = fake_draft(
        cast=[{**cast[0], "aliases": ["한별이"]}, {**cast[1], "aliases": ["별이"]}]
    )
    assert any("너무 비슷" in p for p in agent.check_draft(d))
