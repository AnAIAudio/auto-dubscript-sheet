import pytest
from openpyxl import Workbook

from ct.core.util import ffmpeg, media_duration_ms
from ct.media import audio
from ct.pipeline import inputs
from ct.transcription import asr_groq
from ct.transcription.timecode import format_ms, is_comma_text, parse

# ---------- 테스트 공통 함수 ----------


def make_template(path, rows, header=inputs.HEADER, sheet="SRT"):
    book = Workbook()
    ws = book.active
    ws.title = sheet
    ws.append(list(header))
    for row in rows:
        ws.append(list(row))
    book.save(path)
    return path


def make_srt(path, times):
    blocks = [
        f"{i}\n{format_ms(a)} --> {format_ms(b)}\nline {i}\n"
        for i, (a, b) in enumerate(times, 1)
    ]
    path.write_text("\n".join(blocks), "utf-8")
    return path


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "ep.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:d=40",
        "-f",
        "lavfi",
        "-i",
        "sine=f=440:d=40",
        "-shortest",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        path,
    )
    return path


TIMES = [(1000, 3000), (5000, 7500), (10000, 12000), (20000, 23000), (33000, 36000)]


def rows_for(times):
    return [
        (i, None, format_ms(a), format_ms(b), f"text {i}")
        for i, (a, b) in enumerate(times, 1)
    ]


# ---------- 타임코드 ----------


def test_timecode_roundtrip():
    assert parse("00:00:17,260") == 17260
    assert format_ms(4094157) == "01:08:14,157"
    assert is_comma_text("00:00:17,260") and not is_comma_text("00:00:17.260")
    with pytest.raises(ValueError):
        parse("17.26")


# ---------- 1단계 ----------


def test_template_ok(tmp_path):
    lines = inputs.read_template(make_template(tmp_path / "t.xlsx", rows_for(TIMES)))
    assert [line["n"] for line in lines] == [1, 2, 3, 4, 5] and lines[1][
        "start_ms"
    ] == 5000


@pytest.mark.parametrize(
    "bad, message",
    [
        (
            lambda r: r.__setitem__(2, (9, None, "00:00:10,000", "00:00:12,000", "x")),
            "번호",
        ),
        (lambda r: r.__setitem__(1, (2, None, 5.0, "00:00:07,500", "x")), "형식"),
    ],
)
def test_template_rejects_bad_rows(tmp_path, bad, message):
    rows = rows_for(TIMES)
    bad(rows)
    with pytest.raises(inputs.InputError, match=message):
        inputs.read_template(make_template(tmp_path / "t.xlsx", rows))


def test_template_rejects_wrong_sheet_or_header(tmp_path):
    with pytest.raises(inputs.InputError, match="시트"):
        inputs.read_template(
            make_template(tmp_path / "a.xlsx", rows_for(TIMES), sheet="Sheet1")
        )
    with pytest.raises(inputs.InputError, match="헤더"):
        inputs.read_template(
            make_template(
                tmp_path / "b.xlsx",
                rows_for(TIMES),
                header=("No", "Who", "In", "Out", "Text"),
            )
        )


def test_check_passes_matching_episode(tmp_path, video):
    template = make_template(tmp_path / "t.xlsx", rows_for(TIMES))
    _, report = inputs.check(template, video, make_srt(tmp_path / "en.srt", TIMES))
    assert report["timecode_match_ratio"] == 1.0 and report["rows"] == 5


def test_check_stops_mismatched_episode(tmp_path, video):
    """9회 사례. 다른 회차의 시트라서 이 회차 SRT에는 시트의 타임코드가 없다."""
    template = make_template(tmp_path / "t.xlsx", rows_for(TIMES))
    other = [(a + 400, b + 900) for a, b in TIMES]
    with pytest.raises(inputs.InputError, match="회차 불일치"):
        inputs.check(template, video, make_srt(tmp_path / "en.srt", other))


def test_check_stops_template_longer_than_video(tmp_path, video):
    template = make_template(tmp_path / "t.xlsx", rows_for(TIMES + [(70000, 72000)]))
    with pytest.raises(inputs.InputError, match="영상 길이"):
        inputs.check(template, video)


# ---------- 2단계 ----------


def test_audio_extract_and_split(tmp_path, video):
    flac, meta = audio.extract(video, tmp_path)
    assert abs(meta["audio_duration_ms"] - 40000) < 100
    chunks = audio.split(flac, tmp_path, meta["audio_duration_ms"], chunk_s=15, pad_s=1)
    assert len(chunks) == 3
    assert (
        chunks[0]["core_start_ms"] == 0
        and chunks[-1]["core_end_ms"] == meta["audio_duration_ms"]
    )
    assert all(
        a["core_end_ms"] == b["core_start_ms"] for a, b in zip(chunks, chunks[1:])
    )
    middle = chunks[1]
    assert (
        abs(media_duration_ms(middle["file"]) - (middle["end_ms"] - middle["start_ms"]))
        < 60
    )
    again = audio.split(flac, tmp_path, meta["audio_duration_ms"], chunk_s=15, pad_s=1)
    assert [c["sha256"] for c in again] == [c["sha256"] for c in chunks]


# ---------- 3단계(네트워크 미사용) ----------


def test_merge_keeps_each_segment_once():
    chunks = audio.plan(
        20000, chunk_s=10, pad_s=2
    )  # 조각 [0,12000)의 담당 구간은 0~10000, 조각 [8000,20000)의 담당 구간은 10000~20000이다.
    # 9.0~11.5초 문장은 두 조각 모두에 들어가지만 중간 시점이 10.25초이므로 두 번째 조각이 담당한다.
    first = {
        "segments": [
            {"start": 2.0, "end": 3.0, "text": "처음"},
            {"start": 9.0, "end": 11.5, "text": "경계 문장"},
        ],
        "words": [],
    }
    second = {
        "segments": [
            {"start": 1.0, "end": 3.5, "text": "경계 문장"},
            {"start": 5.0, "end": 6.0, "text": "다음"},
        ],
        "words": [
            {"word": "경계", "start": 1.0, "end": 1.8},
            {"word": "문장", "start": 2.0, "end": 3.5},
        ],
    }
    merged = asr_groq.merge(chunks, [first, second])
    assert [(s["text"], s["start_ms"], s["chunk"]) for s in merged] == [
        ("처음", 2000, 0),
        ("경계 문장", 9000, 1),
        ("다음", 13000, 1),
    ]
    assert [w["start_ms"] for w in merged[1]["words"]] == [9000, 10000]


def test_boundary_twin_cut_differently_is_dropped():
    """회차 50분 지점에서 4번 조각은 2998.5~2999.9초, 5번 조각은 2998.7~3001.6초에 같은 ‘예시 예능.’을 남긴 경우."""
    chunks = audio.plan(20000, chunk_s=10, pad_s=2)
    first = {
        "segments": [{"start": 8.5, "end": 9.9, "text": "예시 예능."}],
        "words": [],
    }
    second = {
        "segments": [
            {
                "start": 0.7,
                "end": 3.6,
                "text": "예시 예능.",
            },  # 8.7~11.6초 대사는 두 번째 조각이 담당한다.
            {"start": 4.0, "end": 5.0, "text": "치얼스."},
        ],
        "words": [],
    }
    merged = asr_groq.merge(chunks, [first, second])
    assert [(s["text"], s["chunk"]) for s in merged] == [
        ("예시 예능.", 0),
        ("치얼스.", 1),
    ]


def test_real_repetition_is_kept():
    chunks = audio.plan(20000, chunk_s=10, pad_s=2)
    first = {
        "segments": [{"start": 7.0, "end": 8.0, "text": "날씨가 미쳤다."}],
        "words": [],
    }
    second = {
        "segments": [{"start": 3.0, "end": 4.0, "text": "날씨가 미쳤다."}],
        "words": [],
    }  # 11~12초 구간과 겹치지 않는다.
    assert len(asr_groq.merge(chunks, [first, second])) == 2


def test_flags():
    assert "maybe_english" in asr_groq.flags_for({}, "Welcome to Istanbul")
    assert "hallucination_phrase" in asr_groq.flags_for({}, "시청해 주셔서 감사합니다")
    assert asr_groq.flags_for({"avg_logprob": -0.2}, "안녕하세요 형") == []


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class MemoryLedger:
    def __init__(self):
        self.rows = []

    def entries(self, after):
        return [row for row in self.rows if row["t"] > after]

    def add(self, entry, keep_after):
        self.rows = [row for row in self.rows if row["t"] > keep_after] + [entry]


def test_database_ledger_is_shared_between_limiters_and_pruned(storage):
    clock = FakeClock()
    quiet = dict(clock=clock, sleep=clock.sleep, log=lambda *_: None)
    first = asr_groq.Limiter(**quiet)
    first.record(first.wait_for(30))
    started = clock.now
    other = asr_groq.DatabaseLedger()  # 다른 서버나 워커가 같은 DB를 읽는다.
    assert other.entries(started - asr_groq.WINDOW_S) == [{"t": started, "s": 30}]
    clock.now += asr_groq.WINDOW_S + 1
    second = asr_groq.Limiter(**quiet)
    second.record(10)
    assert other.entries(0) == [{"t": clock.now, "s": 10}]


def test_limiter_minute_and_day():
    clock = FakeClock()
    limiter = asr_groq.Limiter(
        MemoryLedger(), clock=clock, sleep=clock.sleep, log=lambda *_: None
    )
    for _ in range(asr_groq.LIMITS["rpm"]):
        limiter.record(limiter.wait_for(5))
    assert clock.slept == []
    limiter.record(
        limiter.wait_for(5)
    )  # 같은 분 안에 보내는 19번째 요청은 대기해야 한다.
    assert clock.slept and clock.slept[0] > 50
    assert limiter.wait_for(1) == asr_groq.MIN_BILLED_S


def test_limiter_daily_budget_raises():
    clock = FakeClock()
    limiter = asr_groq.Limiter(
        MemoryLedger(), clock=clock, sleep=clock.sleep, log=lambda *_: None
    )
    for _ in range(4):  # 6,900초씩 네 번의 요청을 하루에 분산하면 시간당 한도 이내다.
        limiter.record(limiter.wait_for(6900))
        clock.now += 3700
    with pytest.raises(asr_groq.QuotaExhausted):
        limiter.wait_for(1000)


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers, self.text = (
            status,
            body,
            headers or {},
            str(body),
        )

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, **kwargs):
        self.calls.append(dict(kwargs["data"]))
        return self.responses.pop(0)


def test_request_retries_429_then_succeeds(tmp_path):
    clip = tmp_path / "c.flac"
    clip.write_bytes(b"x")
    session = FakeSession(
        [
            FakeResponse(429, headers={"retry-after": "7"}),
            FakeResponse(200, {"segments": []}),
        ]
    )
    slept = []
    assert asr_groq.request(
        clip, "k", session=session, sleep=slept.append, log=lambda *_: None
    ) == {"segments": []}
    assert (
        slept == [8.0]
        and session.calls[0]["language"] == "ko"
        and session.calls[0]["model"] == "whisper-large-v3"
    )


def test_run_uses_cache_on_second_pass(tmp_path, video):
    flac, meta = audio.extract(video, tmp_path)
    chunks = audio.split(flac, tmp_path, meta["audio_duration_ms"], chunk_s=15, pad_s=1)
    body = {"segments": [{"start": 2.0, "end": 4.0, "text": "안녕"}], "words": []}
    clock = FakeClock()
    limiter = asr_groq.Limiter(
        MemoryLedger(), clock=clock, sleep=clock.sleep, log=lambda *_: None
    )
    session = FakeSession([FakeResponse(200, body) for _ in chunks])
    first = asr_groq.run(
        chunks, tmp_path, key="k", limiter=limiter, session=session, log=lambda *_: None
    )
    second = asr_groq.run(
        chunks,
        tmp_path,
        key="k",
        limiter=limiter,
        session=FakeSession([]),
        log=lambda *_: None,
    )
    assert first["api_calls"] == 3 and second["api_calls"] == 0
    assert first["segments"] == second["segments"] and len(first["segments"]) == 3
