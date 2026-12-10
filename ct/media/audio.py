"""Step 2 · one 16 kHz mono FLAC per episode, then overlapping chunks small enough for Groq."""

import re
import subprocess
from pathlib import Path

from ct.core.util import dump, ffmpeg, ffmpeg_exe, load, media_duration_ms, sha256

RATE = 16000
CHUNK_S = 600  # 10 minutes of "own" audio per chunk
PAD_S = 3  # extra context on each side, removed again when merging
MAX_BYTES = 24 * 1024 * 1024  # Groq free tier: 25 MB per file
SAMPLE_S = 20  # per sample point when choosing among several audio tracks
SAMPLE_AT = (0.25, 0.5, 0.75)  # where in the episode the samples are taken
KEEP_FIRST = 0.8  # track 0 stays unless another track has clearly more speech (track 0 < 80% of the best)


def audio_tracks(video):
    """Number of audio streams in the file (broadcast masters may carry dialogue / music / effects separately)."""
    result = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(video)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    return len(re.findall(r"Stream #\d+:\d+.*?: Audio:", result.stderr))


def has_video(video):
    """False for an audio-only file (e.g. a compressed master with sound tracks only): nothing to read on screen."""
    result = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(video)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    return bool(
        re.search(r"Stream #\d+:\d+.*?: Video:(?!.*attached pic)", result.stderr)
    )


def _speech_words(response):
    """Words Groq heard in segments it believes are speech (music/effects tracks give few or invented ones)."""
    count = 0
    for seg in response.get("segments") or []:
        if (seg.get("no_speech_prob") or 0) >= 0.6:
            continue
        count += len(re.findall(r"[가-힣A-Za-z0-9]+", seg.get("text", "")))
    return count


def groq_scorer(log=print):
    """Default scorer: one Groq call per track sample. Returns None when there is no Groq key."""
    from ct.services import keys
    from ct.transcription import asr_groq

    key = keys.get("groq")
    if not key:
        return None
    limiter = asr_groq.Limiter(log=log)

    def score(path, seconds):
        billed = limiter.wait_for(seconds)
        response = asr_groq.request(path, key, log=log)
        limiter.record(billed)
        return _speech_words(response)

    return score


def pick_track(video, folder, log=print, scorer=None):
    """Which audio track holds the dialogue. One track → 0 with no calls. Several → a short sample of each
    (three 20-second pieces) is transcribed and the track with the most spoken words wins; track 0 is kept unless
    another has clearly more. Remembered per video in track_pick.json."""
    tracks = audio_tracks(video)
    if tracks <= 1:
        return 0, {"tracks": tracks}
    folder = Path(folder)
    cache_path = folder / "track_pick.json"
    video_hash = sha256(video)
    cached = load(cache_path)
    if cached and cached.get("video_sha256") == video_hash:
        return cached["track"], cached
    scorer = scorer or groq_scorer(log)
    if scorer is None:
        log(f"  소리 트랙 {tracks}개 · Groq 키가 없어 0번을 씁니다")
        return 0, {"tracks": tracks}
    duration = media_duration_ms(video) / 1000
    samples = folder / "track_samples"
    samples.mkdir(parents=True, exist_ok=True)
    scores = []
    try:
        for i in range(tracks):
            path = samples / f"track_{i}.flac"
            parts = [
                f"[0:a:{i}]atrim=start={duration * at:.3f}:duration={SAMPLE_S},asetpts=PTS-STARTPTS[p{k}]"
                for k, at in enumerate(SAMPLE_AT)
            ]
            joined = "".join(f"[p{k}]" for k in range(len(SAMPLE_AT)))
            ffmpeg(
                "-i",
                video,
                "-filter_complex",
                ";".join(parts) + f";{joined}concat=n={len(SAMPLE_AT)}:v=0:a=1[out]",
                "-map",
                "[out]",
                "-ac",
                1,
                "-ar",
                RATE,
                "-c:a",
                "flac",
                "-sample_fmt",
                "s16",
                path,
            )
            scores.append(scorer(path, SAMPLE_S * len(SAMPLE_AT)))
    except (
        Exception
    ) as error:  # a failed check must not stop the episode: fall back to the old behaviour
        log(
            f"  소리 트랙 {tracks}개 · 대사 트랙 확인 실패({type(error).__name__}: {str(error)[:80]}) → 0번을 씁니다"
        )
        return 0, {"tracks": tracks, "error": str(error)[:200]}
    best = max(range(tracks), key=lambda i: scores[i])
    track = 0 if scores[0] >= KEEP_FIRST * scores[best] else best
    pick = {
        "video_sha256": video_hash,
        "tracks": tracks,
        "words": scores,
        "track": track,
    }
    dump(cache_path, pick)
    log(
        f"  소리 트랙 {tracks}개 · 샘플 대사 단어 수 "
        + " / ".join(f"{i}번 {w}" for i, w in enumerate(scores))
        + f" → {track}번 사용"
    )
    if scores[track] == 0:
        log("  ⚠ 어느 트랙에서도 대사가 거의 안 들려요. 영상 소리를 확인하세요.")
    return track, pick


def extract(video, folder, log=print, scorer=None):
    """Whole-episode audio on the video's timeline: sample 0 == 00:00:00,000 of the template.
    With several audio tracks the dialogue track is chosen first (pick_track)."""
    folder = Path(folder)
    out = folder / "audio.flac"
    meta_path = folder / "audio.json"
    video_hash = sha256(video)
    meta = load(meta_path)
    # an episode already extracted keeps its track (no re-transcription of finished work)
    if (
        meta
        and meta.get("video_sha256") == video_hash
        and out.is_file()
        and sha256(out) == meta["audio_sha256"]
    ):
        return out, meta
    folder.mkdir(parents=True, exist_ok=True)
    track, pick = pick_track(video, folder, log=log, scorer=scorer)
    temporary = folder / ".audio.tmp.flac"
    # async+first_pts=0 pads/trims so the first sample sits at container time 0.
    ffmpeg(
        "-i",
        video,
        "-map",
        f"0:a:{track}",
        "-vn",
        "-af",
        "aresample=async=1:first_pts=0",
        "-ac",
        1,
        "-ar",
        RATE,
        "-c:a",
        "flac",
        "-sample_fmt",
        "s16",
        temporary,
    )
    temporary.replace(out)
    meta = {
        "video": str(video),
        "video_sha256": video_hash,
        "video_duration_ms": media_duration_ms(video),
        "audio_sha256": sha256(out),
        "audio_duration_ms": media_duration_ms(out),
        "rate": RATE,
        "track": track,
        "tracks": pick.get("tracks", 1),
    }
    dump(meta_path, meta)
    return out, meta


def plan(duration_ms, chunk_s=CHUNK_S, pad_s=PAD_S):
    """Chunks own [core_start, core_end); each file also carries pad_s of neighbouring audio."""
    chunks, core_start = [], 0
    while core_start < duration_ms:
        core_end = min(duration_ms, core_start + chunk_s * 1000)
        start = max(0, core_start - pad_s * 1000)
        end = min(duration_ms, core_end + pad_s * 1000)
        chunks.append(
            {
                "index": len(chunks),
                "start_ms": start,
                "end_ms": end,
                "core_start_ms": core_start,
                "core_end_ms": core_end,
            }
        )
        core_start = core_end
    return chunks


def split(audio, folder, duration_ms, chunk_s=CHUNK_S, pad_s=PAD_S):
    folder = Path(folder) / "chunks"
    folder.mkdir(parents=True, exist_ok=True)
    chunks = plan(duration_ms, chunk_s, pad_s)
    signature = {"audio_sha256": sha256(audio), "chunk_s": chunk_s, "pad_s": pad_s}
    previous = load(folder.parent / "chunks.json", {})
    if (
        previous.get("signature") != signature
    ):  # different audio or settings: never reuse old pieces
        for stale in folder.glob("chunk_*.flac"):
            stale.unlink()
    for chunk in chunks:
        path = folder / f"chunk_{chunk['index']:03d}.flac"
        if not path.is_file():
            temporary = path.with_suffix(".tmp.flac")
            # atrim on the decoded stream is sample-exact (no keyframe seeking on audio).
            ffmpeg(
                "-i",
                audio,
                "-af",
                f"atrim=start={chunk['start_ms'] / 1000:.3f}:end={chunk['end_ms'] / 1000:.3f},"
                "asetpts=PTS-STARTPTS",
                "-c:a",
                "flac",
                "-sample_fmt",
                "s16",
                temporary,
            )
            temporary.replace(path)
        size = path.stat().st_size
        if size > MAX_BYTES:
            raise ValueError(
                f"{path.name}이 {size / 2**20:.1f}MB라 Groq 제한(25MB)을 넘어요. CHUNK_S를 줄이세요."
            )
        chunk.update(file=str(path), bytes=size, sha256=sha256(path))
    dump(folder.parent / "chunks.json", {"signature": signature, "chunks": chunks})
    return chunks
