import numpy as np

from ct.media import captions
from ct.review import review_list


def line(text, y=0.1, conf=0.9):
    return {"text": text, "conf": conf, "box": [0.2, y, 0.6, 0.1]}


def test_name_tags_are_read_even_when_ocr_mangles_them():
    assert captions.identify("토토킹") == "TOTO"  # one jamo wrong
    assert captions.identify("김민준") == "MJ"
    assert captions.identify("직원") == "STAFF"
    assert captions.identify("배고프다") is None
    found = captions.parse(
        [line("토토킹 / 이거 일단 먼저 할까요?")], "이거 일단 먼저 할까요?"
    )
    assert found["code"] == "TOTO" and found["match"] > 0.8
    glued = captions.parse([line("김민준ㅈ…제가... 저...")], "제가, 저")
    assert glued["code"] == "MJ"


def test_tag_left_from_another_line_does_not_count():
    found = captions.parse(
        [line("이서연 / 우와 대박이다")], "그럼 내일 몇 시에 출발해?"
    )
    assert found and found["match"] < captions.MIN_MATCH  # read() drops it


def test_colour_map_is_learned_from_tags_and_needs_distinct_colours():
    rng = np.random.default_rng(0)

    def hist(bin_):
        h = np.zeros(captions.HUE_BINS)
        h[bin_] = 1
        h += rng.random(captions.HUE_BINS) * 0.05
        return h / np.linalg.norm(h)

    bins = {"SUNNY": 10, "MJ": 5, "SY": 2, "TOTO": 1}
    hists, tagged = {}, {}
    n = 0
    for code, b in bins.items():
        for _ in range(6):
            n += 1
            hists[n], tagged[n] = hist(b), code
    means = captions.learn_colors(hists, tagged)
    assert set(means) == set(bins)
    assert captions.color_label(hist(5), means)[0] == "MJ"
    assert captions.color_label(None, means) is None
    shared = captions.learn_colors(
        {**hists, **{100 + i: hist(10) for i in range(6)}},
        {**tagged, **{100 + i: "MJ" for i in range(6)}},
    )
    assert (
        "MJ" not in shared or "SUNNY" not in shared
    )  # two people with one colour are not trusted


def row(n, speaker, guess, level, flags=()):
    return {
        "n": n,
        "speaker": speaker,
        "voice_guess": guess,
        "voice_level": level,
        "flags": list(flags),
        "es": "Hola",
        "ko": "안녕",
        "en": "Hi",
    }


def test_apply_tag_decides_colour_defers_to_sure_voice():
    final = [
        row(1, "SUNNY", "SUNNY", "low"),
        row(2, "SUNNY", "SUNNY", "auto"),
        row(3, "SY", "SY", "auto"),
        row(4, "TOTO", "TOTO", "mid"),
        row(5, "MJ", "MJ", "low"),
    ]
    found = {
        "1": {"code": "TOTO", "how": "tag", "name": "토토킹"},
        "2": {"code": "SY", "how": "color"},
        "3": {"code": "SY", "how": "color"},
        "4": {"code": "STAFF", "how": "tag", "name": "직원"},
        "5": {"code": "SY", "how": "color"},
    }
    assert captions.apply(final, found) == 2
    assert final[0]["speaker"] == "TOTO" and "caption_set_tag" in final[0]["flags"]
    assert final[1]["speaker"] == "SUNNY" and "caption_disagrees" in final[1]["flags"]
    assert "caption_ok" in final[2]["flags"]
    assert "caption_role" in final[3]["flags"]
    assert final[4]["speaker"] == "SY" and "caption_set_color" in final[4]["flags"]


def test_caption_confirmed_lines_skip_the_voice_check():
    tpl = [{"n": i, "start": "00:00:01,000", "end": "00:00:02,000"} for i in (1, 2)]
    final = [
        row(1, "SUNNY", "SUNNY", "low", ["caption_ok"]),
        row(2, "SUNNY", "SUNNY", "low"),
    ]
    listed = {i["n"]: i for i in review_list.build(final, tpl, [])}
    assert 1 not in listed and listed[2]["priority"] == 2


def test_a_tag_that_fits_two_people_is_not_trusted(monkeypatch):
    from ct.shows import show

    fake = type(
        "S",
        (),
        {
            "aliases": {"SUNNY": ("써니", "한별이"), "S.Y": ("이서연", "별이")},
            "roles": {},
        },
    )()
    monkeypatch.setattr(show, "current", lambda: fake)
    assert captions.identify("별이") == "S.Y"  # exact wins over a close match
    assert captions.identify("한별이") == "SUNNY"
    assert (
        captions.identify("핸별이") is None
    )  # misread 한별이, but closer to 별이: too close to call
