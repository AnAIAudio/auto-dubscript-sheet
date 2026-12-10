from ct.core.util import dump
from ct.speakers import truth


def rows(n=200):
    out = []
    for i in range(1, n + 1):
        voice = ("SUNNY", "MJ", "TOTO", "SY")[i % 4]
        final = (
            voice if i % 10 else ("SY" if voice != "SY" else "SUNNY")
        )  # every 10th row: Claude changed it
        out.append(
            {
                "n": i,
                "speaker": final,
                "voice_guess": voice,
                "voice_level": "auto",
                "ko": "",
                "en": "",
            }
        )
    return out


def test_sample_excludes_enrolment_rows_and_mixes_sets():
    items = truth.sample(rows(600), enrolled_rows={1, 2, 3})
    ns = [i["n"] for i in items]
    assert len(items) == 30 and len(set(ns)) == 30 and not {1, 2, 3} & set(ns)
    changed = [i for i in items if i["set"] == "changed"]
    assert len(changed) == 10 and all(i["n"] % 10 == 0 for i in changed)


def test_score_counts_voice_and_final(tmp_path, monkeypatch, temp_show):
    job = tmp_path / "EP99"
    data = rows(10)
    data[2]["speaker"] = "MESERO 1"  # row 3: final says non-cast
    dump(job / "translated.json", {"rows": data})
    dump(
        temp_show.voices / "truth" / "EP99" / "sample.json",
        {
            "items": [
                {"n": 1, "set": "random"},
                {"n": 2, "set": "random"},
                {"n": 3, "set": "random"},
                {"n": 10, "set": "changed"},
            ]
        },
    )
    labels = {"1": "MJ", "2": "SUNNY", "3": "OTHER", "10": "TOTO"}
    result = truth.score(job, labels)
    r = result["random"]
    assert r["judged"] == 3 and r["final_accuracy"] == round(
        2 / 3, 3
    )  # rows 1 and 3 right, row 2 wrong
    assert r["voice_accuracy_cast_rows"] == 0.5  # row 1 right, row 2 wrong
    c = result["changed"]["rows"][0]
    assert (
        (c["voice"], c["final"], c["truth"]) == ("TOTO", "SY", "TOTO")
        and c["voice_ok"]
        and not c["final_ok"]
    )
