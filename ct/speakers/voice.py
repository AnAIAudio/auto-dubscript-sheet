"""CPU에서 ECAPA 화자 임베딩을 구한다(speechbrain/spkrec-ecapa-voxceleb).
기존 Colab 작업 코드 episode_worker.ecapa_speakers를 바탕으로 CUDA 의존성을 제거했다.
"""

import os

import numpy as np

from ct.core.util import ROOT

RATE = 16000
MODEL = "speechbrain/spkrec-ecapa-voxceleb"
MODEL_DIR = ROOT / "models" / "ecapa"
MIN_CLIP_MS = 1000  # 이보다 짧은 발화는 중심을 기준으로 구간을 넓힌다.
MAX_CLIP_MS = 8000  # 긴 발화는 가운데 8초만 사용한다.
BATCH = 32


def load_audio(path):
    import soundfile

    data, rate = soundfile.read(str(path), dtype="float32", always_2d=False)
    if rate != RATE:
        raise ValueError(f"{path}: {rate} Hz, 16000 Hz 오디오가 필요해요.")
    return data


def window(span, total_samples):
    """임베딩에 사용할 구간을 구한다. 최소 1초, 최대 가운데 8초다."""
    start, end = span
    length = end - start
    if length < MIN_CLIP_MS:
        middle = (start + end) // 2
        start, end = middle - MIN_CLIP_MS // 2, middle + MIN_CLIP_MS // 2
    elif length > MAX_CLIP_MS:
        middle = (start + end) // 2
        start, end = middle - MAX_CLIP_MS // 2, middle + MAX_CLIP_MS // 2
    a = max(0, start * RATE // 1000)
    b = min(total_samples, end * RATE // 1000)
    return a, max(b, a + 1)


class Embedder:
    def __init__(self):
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        import torch
        import torchaudio

        if not hasattr(torchaudio, "list_audio_backends"):
            torchaudio.list_audio_backends = lambda: ["soundfile"]
        from speechbrain.inference.speaker import EncoderClassifier

        self.torch = torch
        self.model = EncoderClassifier.from_hparams(
            source=MODEL, savedir=str(MODEL_DIR), run_opts={"device": "cpu"}
        )

    def embed(self, audio, spans, progress=None):
        """오디오 시간축의 각 구간(밀리초)에서 L2 정규화한 192차원 벡터 하나를 구한다."""
        torch = self.torch
        ranges = [window(span, len(audio)) for span in spans]
        order = sorted(range(len(ranges)), key=lambda i: ranges[i][1] - ranges[i][0])
        vectors = np.zeros((len(spans), 192), dtype=np.float32)
        for offset in range(0, len(order), BATCH):
            batch = order[offset : offset + BATCH]
            clips = [audio[ranges[i][0] : ranges[i][1]] for i in batch]
            longest = max(len(c) for c in clips)
            block = np.zeros((len(clips), longest), dtype=np.float32)
            for row, clip in enumerate(clips):
                block[row, : len(clip)] = clip
            lengths = torch.tensor([len(c) / longest for c in clips])
            with torch.inference_mode():
                encoded = self.model.encode_batch(torch.from_numpy(block), lengths)
            values = torch.nn.functional.normalize(
                encoded.reshape(len(clips), -1), dim=1
            ).numpy()
            vectors[batch] = values
            if progress and (offset // BATCH) % 10 == 0:
                progress(min(offset + BATCH, len(order)), len(order))
        return vectors
