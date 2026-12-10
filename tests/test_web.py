from ct.ui import routes as web


def test_episode_number_from_file_names():
    assert web.episode_from(["003_예시 예능(해외용)_3회_master-013_480p.mp4"]) == 3
    assert web.episode_from(["SHOW EN EP10.xlsx"]) == 10
    assert web.episode_from(["Sample Show_002_ESP.srt"]) == 2
    assert web.episode_from(["video.mp4"]) is None


def test_files_are_sorted_by_kind_and_srt_language(tmp_path):
    (tmp_path / "ep.mp4").write_bytes(b"x")
    (tmp_path / "t.xlsx").write_bytes(b"x")
    (tmp_path / "a.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nWhat is this? You are here.\n", "utf-8"
    )
    (tmp_path / "b.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n¿Qué es esto? Está muy padre.\n", "utf-8"
    )
    found = web.classify(tmp_path)
    assert (
        found["video"].name,
        found["template"].name,
        found["en_srt"].name,
        found["es_srt"].name,
    ) == ("ep.mp4", "t.xlsx", "a.srt", "b.srt")


def test_kind_of_name():
    assert [web.kind_of_name(n) for n in ("a.MP4", "t.xlsx", "e.srt", "x.txt")] == [
        "video",
        "template",
        "srt",
        "other",
    ]


def test_new_upload_replaces_only_the_same_slot(tmp_path):
    en = "1\n00:00:01,000 --> 00:00:02,000\nWhat is this? You are here.\n"
    es = "1\n00:00:01,000 --> 00:00:02,000\n¿Qué es esto? Está muy padre.\n"
    for name, body in (
        ("v.mp4", "x"),
        ("old.xlsx", "x"),
        ("en_old.srt", en),
        ("es.srt", es),
    ):
        (tmp_path / name).write_text(body, "utf-8")
    for name, body in (("new.xlsx", "x"), ("en_new.srt", en)):
        (tmp_path / name).write_text(body, "utf-8")
    web.replace_older(tmp_path, [tmp_path / "new.xlsx", tmp_path / "en_new.srt"])
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "en_new.srt",
        "es.srt",
        "new.xlsx",
        "v.mp4",
    ]


def test_spanish_sheet_is_a_draft_not_the_template(tmp_path):
    from openpyxl import Workbook

    for name, text in (
        ("SHOW en EP10.xlsx", "What is this? You are here."),
        ("SHOW ES EP10.xlsx", "¿Qué es esto? Está muy padre."),
    ):
        book = Workbook()
        book.active.append(["번호", "화자", "시작시간", "종료시간", "텍스트1"])
        book.active.append([1, None, "00:00:01,000", "00:00:02,000", text])
        book.save(tmp_path / name)
    (tmp_path / "v.mp4").write_bytes(b"x")
    found = web.classify(tmp_path)
    assert (
        found["template"].name == "SHOW en EP10.xlsx"
        and found["es_sheet"].name == "SHOW ES EP10.xlsx"
    )
    srt = web.sheet_to_srt(found["es_sheet"], tmp_path / "es.srt").read_text("utf-8")
    assert "00:00:01,000 --> 00:00:02,000" in srt and "Está muy padre" in srt


def test_steps_switched_off_on_the_page_reach_the_next_run(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ct.core.util import dump, load

    folder = tmp_path / "EP01"
    folder.mkdir()
    dump(folder / "web_state.json", {"status": "done"})
    monkeypatch.setattr(web, "job_dir", lambda slug, ep: folder)
    assert web.set_options(
        "x", 1, {"no_fit": True, "no_emotion": True, "other": True}
    ) == {"no_tcritic": False, "no_fit": True, "no_emotion": True}
    assert "other" not in load(folder / "web_state.json")
    files = {
        "video": tmp_path / "v.mp4",
        "template": None,
        "en_srt": None,
        "es_srt": None,
        "es_sheet": None,
        "ko_script": None,
    }
    monkeypatch.setattr(web, "classify", lambda f: files)
    seen = []
    monkeypatch.setattr(
        web.subprocess,
        "run",
        lambda args, **k: seen.append(args) or SimpleNamespace(returncode=0),
    )
    web._run("x", 1)
    assert (
        "--no-fit" in seen[0]
        and "--no-emotion" in seen[0]
        and "--no-tcritic" not in seen[0]
    )


def test_design_notes_page_has_every_item_complete_with_current_values():
    d = web.design()
    items = [i for g in d["groups"] for i in g["items"]]
    assert len({i["id"] for i in items}) == len(items) > 20
    assert all(
        i["title"] and i["what"] and i["how"] and i["why"] and i["where"] for i in items
    )
    by = {i["id"]: i for i in items}
    assert "45%" in by["fit"]["value"] and by["emotion"]["switch_label"] == "감정 태그"
