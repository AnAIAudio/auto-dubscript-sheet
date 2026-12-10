import numpy as np
import pytest

from ct.core.util import dump, load
from ct.review import learning, style_learning
from ct.shows import show

CAST = ("SUNNY", "MJ", "TOTO", "SY")


def make_world(tmp_path, monkeypatch, wrong_label_n=None, lines=200, seed=4):
    """Synthetic voices: 4 clear speakers, an episode with `lines` rows, a review of every 2nd row,
    and every 4th row marked as a sample."""
    rng = np.random.default_rng(seed)
    voices = show.voices()
    voices.mkdir(parents=True)
    centres = rng.normal(size=(4, 192))
    centres /= np.linalg.norm(centres, axis=1, keepdims=True)
    clip_l = np.repeat(np.arange(4), 3)
    clip_v = centres[clip_l] + rng.normal(scale=0.05, size=(12, 192))
    np.savez(
        voices / "centroids.npz",
        codes=np.array(CAST),
        centroids=centres,
        clip_vectors=clip_v,
        clip_labels=clip_l,
    )
    job = show.current().job(7)
    truth = rng.integers(0, 4, size=lines)
    vectors = centres[truth] + rng.normal(scale=0.12, size=(lines, 192))
    np.savez(job.mkdir(parents=True) or job / "vectors_x.npz", rows=vectors)
    attached = [
        {"n": i + 1, "flags": [], "speech_span_ms": [0, 1500 if i % 10 else 600]}
        for i in range(lines)
    ]
    dump(job / "attached.json", attached)
    dump(job / "template_rows.json", [{"n": i + 1} for i in range(lines)])
    dump(
        job / "final.json",
        {
            "rows": [
                {
                    "n": i + 1,
                    "speaker": CAST[t],
                    "es": "Hola",
                    "ko": "안녕",
                    "flags": [],
                }
                for i, t in enumerate(truth)
            ]
        },
    )
    corrections = {
        str(i + 1): {
            "speaker": None,
            "es": None,
            "action": "confirm",
            "sample": i % 4 == 0,
        }
        for i in range(0, lines, 2)
    }
    if wrong_label_n:
        right = truth[wrong_label_n - 1]
        corrections[str(wrong_label_n)] = {
            "speaker": CAST[(right + 1) % 4],
            "es": None,
            "action": "change",
            "sample": True,
        }
    dump(job / "corrections.json", corrections)
    return job, truth


def test_filter_trusts_samples_and_skips_only_bad_sound(
    tmp_path, monkeypatch, temp_show
):
    job, truth = make_world(tmp_path, monkeypatch, wrong_label_n=3)
    ep = learning.episode_data(job)
    assert ep["samples"] == {i + 1 for i in range(0, 200, 4)} | {3}
    assert len(ep["labels"]) == 100  # exam: every reviewed line
    accepted, skipped = learning.filter_samples(ep, "EP07")
    assert any(
        s["n"] == 1 and "1초 미만" in s["reason"] for s in skipped
    )  # row 1 has 0.6 s of speech
    assert {a["n"] for a in accepted} | {s["n"] for s in skipped} == ep["samples"]
    wrong = next(a for a in accepted if a["n"] == 3)  # the reviewer is trusted…
    assert wrong["tool_confused"]  # …but the screen shows it


def test_run_saves_samples_is_idempotent_and_can_be_forced(
    tmp_path, monkeypatch, temp_show
):
    job, _ = make_world(tmp_path, monkeypatch)
    report = learning.run(job)
    assert report["status"] == "saved" and report["new_samples"] == len(
        report["accepted"]
    )
    assert report["accuracy_after"] >= report["accuracy_before"]
    saved = np.load(show.voices() / "learned.npz")
    assert set(saved["sources"]) == {a["source"] for a in report["accepted"]}
    again = learning.run(job)  # re-applying is idempotent
    assert again["new_samples"] == report["new_samples"]
    assert (
        len(np.load(show.voices() / "learned.npz")["sources"]) == report["new_samples"]
    )
    assert again["accuracy_before"] == report["accuracy_before"]
    assert load(show.voices() / "truth_bank.json")["EP07"]
    monkeypatch.setattr(
        learning, "compare", lambda *a: (0.9, 0.5, [], [])
    )  # pretend the test got worse
    assert learning.run(job)["status"] == "not_saved"
    forced = learning.run(job, force=True)
    assert forced["status"] == "saved" and forced["forced"]


def test_no_samples_leaves_bank_alone(tmp_path, monkeypatch, temp_show):
    job, _ = make_world(tmp_path, monkeypatch)
    learning.run(job)
    before = len(np.load(show.voices() / "learned.npz")["sources"])
    c = load(job / "corrections.json")
    dump(job / "corrections.json", {k: {**v, "sample": False} for k, v in c.items()})
    assert learning.run(job)["status"] == "nothing_new"
    assert len(np.load(show.voices() / "learned.npz")["sources"]) == before


def test_tune_finds_margin_that_keeps_auto_lines_accurate():
    pairs = [(0.9 - i * 0.01, True) for i in range(60)] + [
        (0.2 - i * 0.001, i % 2 == 0) for i in range(40)
    ]
    result = learning.tune(pairs)
    assert result and 0.15 <= result["auto_margin"] <= 0.35
    assert learning.tune(pairs[:10]) is None  # too few lines: keep defaults


def test_style_suggestions_need_three_edits_and_apply_appends(
    tmp_path, monkeypatch, temp_show
):
    style = show.current().style_path
    job = tmp_path / "EP07"
    dump(
        job / "final.json",
        {"rows": [{"n": i, "es": "Wow", "ko": "와"} for i in range(1, 5)]},
    )
    dump(job / "corrections.json", {"1": {"es": "Órale"}, "2": {"es": "Órale"}})
    assert style_learning.suggest(job, ask=None)["status"] == "few_edits"
    dump(job / "corrections.json", {str(i): {"es": "Órale"} for i in range(1, 4)})

    def fake(prompt, schema):
        return (
            {
                "suggestions": [
                    {
                        "id": "orale",
                        "rule": "Usa 'Órale' en vez de 'Wow'.",
                        "why": "와 → Órale 반복",
                        "examples": [1, 2, 3],
                    }
                ]
            },
            {},
        )

    result = style_learning.suggest(job, ask=fake)
    assert result["suggestions"][0]["id"] == "orale"
    style_learning.apply_suggestion(job, "orale")
    assert "Usa 'Órale' en vez de 'Wow'. (EP07" in style.read_text("utf-8")
    with pytest.raises(ValueError):
        style_learning.apply_suggestion(job, "orale")
