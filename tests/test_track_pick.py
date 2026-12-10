import pytest

from ct.core.util import ffmpeg, load
from ct.media import audio


@pytest.fixture(scope="module")
def four_tracks(tmp_path_factory):
    """Audio-only file with 4 tracks of different tones (440/220/880/660 Hz), like a split broadcast master."""
    path = tmp_path_factory.mktemp("media") / "master.mp4"
    args = []
    for f in (440, 220, 880, 660):
        args += ["-f", "lavfi", "-i", f"sine=f={f}:d=40"]
    maps = [x for i in range(4) for x in ("-map", f"{i}:a")]
    ffmpeg(*args, *maps, "-c:a", "aac", path)
    return path


@pytest.fixture(scope="module")
def one_track(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "mix.mp4"
    ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=40", "-c:a", "aac", path)
    return path


def fake(words_by_track, calls):
    def score(path, seconds):
        i = int(path.stem.split("_")[1])
        calls.append(i)
        return words_by_track[i]

    return score


def test_counts_tracks(four_tracks, one_track):
    assert audio.audio_tracks(four_tracks) == 4
    assert audio.audio_tracks(one_track) == 1


def test_single_track_makes_no_calls(tmp_path, one_track):
    calls = []
    track, _ = audio.pick_track(
        one_track, tmp_path, log=lambda *a: None, scorer=fake({}, calls)
    )
    assert track == 0 and calls == []


def test_picks_dialogue_track_and_remembers(tmp_path, four_tracks):
    calls = []
    scorer = fake({0: 1, 1: 0, 2: 3, 3: 60}, calls)
    flac, meta = audio.extract(
        four_tracks, tmp_path, log=lambda *a: None, scorer=scorer
    )
    assert meta["track"] == 3 and meta["tracks"] == 4
    assert load(tmp_path / "track_pick.json")["words"] == [1, 0, 3, 60]
    assert sorted(calls) == [0, 1, 2, 3]
    # the same video again: cached, no new calls
    track, _ = audio.pick_track(
        four_tracks, tmp_path, log=lambda *a: None, scorer=scorer
    )
    assert track == 3 and len(calls) == 4


def test_track0_kept_when_close(tmp_path, four_tracks):
    track, _ = audio.pick_track(
        four_tracks,
        tmp_path,
        log=lambda *a: None,
        scorer=fake({0: 60, 1: 1, 2: 3, 3: 63}, []),
    )
    assert track == 0


def test_failure_falls_back_to_track0(tmp_path, four_tracks):
    def broken(path, seconds):
        raise RuntimeError("Groq down")

    logs = []
    track, pick = audio.pick_track(
        four_tracks, tmp_path, log=logs.append, scorer=broken
    )
    assert track == 0 and "error" in pick and "0번" in logs[-1]
    assert not (tmp_path / "track_pick.json").exists()  # retried next time


def test_finished_episode_keeps_its_audio(tmp_path, four_tracks):
    calls = []
    audio.extract(
        four_tracks,
        tmp_path,
        log=lambda *a: None,
        scorer=fake({0: 60, 1: 0, 2: 0, 3: 0}, calls),
    )
    (tmp_path / "track_pick.json").unlink()
    _, meta = audio.extract(
        four_tracks,
        tmp_path,
        log=lambda *a: None,
        scorer=fake({0: 0, 1: 0, 2: 0, 3: 90}, calls),
    )
    assert (
        meta["track"] == 0 and len(calls) == 4
    )  # existing audio.flac reused, no new check


def test_has_video(four_tracks, tmp_path):
    assert not audio.has_video(four_tracks)
    path = tmp_path / "v.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:d=2",
        "-f",
        "lavfi",
        "-i",
        "sine=f=440:d=2",
        "-shortest",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        path,
    )
    assert audio.has_video(path)
