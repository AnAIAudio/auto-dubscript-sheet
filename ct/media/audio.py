"""2단계. 회차별로 16 kHz 모노 FLAC를 만든 뒤, Groq에 보낼 수 있도록 앞뒤가 겹치는 조각으로 나눈다."""

import re
import subprocess
from pathlib import Path

from ct.core.util import dump, ffmpeg, ffmpeg_exe, load, media_duration_ms, sha256

RATE = 16000
CHUNK_S = 600  # 각 조각이 담당하는 오디오 길이는 10분이다.
PAD_S = 3  # 병합할 때 제거할 앞뒤 문맥 구간
MAX_BYTES = 24 * 1024 * 1024  # Groq 무료 요금제의 파일당 한도는 25 MB이다.
SAMPLE_S = 20  # 여러 오디오 트랙을 비교할 때 한 지점에서 추출할 길이
SAMPLE_AT = (0.25, 0.5, 0.75)  # 회차 내에서 표본을 추출할 위치
KEEP_FIRST = 0.8  # 0번 트랙의 단어 수가 최고 점수의 80% 미만일 때만 트랙을 바꾼다.


def audio_tracks(video):
    """파일의 오디오 스트림 수를 구한다. 방송 마스터에는 대사·음악·효과음 트랙이 따로 있을 수 있다."""
    result = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(video)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    return len(re.findall(r"Stream #\d+:\d+.*?: Audio:", result.stderr))


def has_video(video):
    """음성 트랙만 있는 파일은 화면에서 자막을 읽을 수 없으므로 False를 반환한다."""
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
    """Groq가 음성으로 판정한 구간에서 인식한 단어 수. 음악·효과음 트랙에서는 단어가 적거나 잘못 인식될 수 있다."""
    count = 0
    for seg in response.get("segments") or []:
        if (seg.get("no_speech_prob") or 0) >= 0.6:
            continue
        count += len(re.findall(r"[가-힣A-Za-z0-9]+", seg.get("text", "")))
    return count


def groq_scorer(log=print):
    """트랙 표본마다 Groq를 한 번 호출해 점수를 구한다. 키가 없으면 None을 반환한다."""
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
    """대사 트랙을 고른다. 단일 트랙이면 API 호출 없이 0을 반환한다.
    여러 트랙이면 트랙별로 20초 표본 세 개를 전사해 단어 수를 비교한다. 다른 트랙이 뚜렷이 앞설 때만 0번 트랙을 바꾸며, 선택 결과는 영상별
    track_pick.json에 저장한다.
    """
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
    ) as error:  # 검사에 실패해도 기존 방식으로 회차 처리를 계속한다.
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
    """영상 시간축에 맞춰 회차 전체 오디오를 추출한다. 첫 샘플은 템플릿의 00:00:00,000에 해당한다.
    트랙이 여러 개면 pick_track으로 대사 트랙부터 고른다.
    """
    folder = Path(folder)
    out = folder / "audio.flac"
    meta_path = folder / "audio.json"
    video_hash = sha256(video)
    meta = load(meta_path)
    # 이미 추출한 회차는 기존 트랙을 유지해 전사를 반복하지 않는다.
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
    # async와 first_pts=0으로 앞부분을 채우거나 잘라 첫 샘플을 영상의 0초에 맞춘다.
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
    """각 조각은 [core_start, core_end) 구간을 담당하며, 파일에는 앞뒤로 pad_s초씩 더 담는다."""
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
    ):  # 오디오나 설정이 달라지면 이전 조각을 재사용하지 않는다.
        for stale in folder.glob("chunk_*.flac"):
            stale.unlink()
    for chunk in chunks:
        path = folder / f"chunk_{chunk['index']:03d}.flac"
        if not path.is_file():
            temporary = path.with_suffix(".tmp.flac")
            # 디코딩 후 atrim을 적용해 키프레임 탐색 없이 샘플 단위로 자른다.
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
