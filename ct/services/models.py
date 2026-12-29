"""Claude 호출에 쓰는 모델 ID를 단계별로 한곳에서 고정한다.

`sonnet`, `opus` 같은 별칭은 Claude CLI 버전에 따라 가리키는 모델이 바뀐다. 2026-12-17 기준으로 이미지에 고정한 CLI(2.1.337)는
`sonnet`을 claude-sonnet-5-5, `opus`를 claude-opus-5-5로 풀어 쓰지만 최신 CLI(2.1.358)는 5-6으로 풀어 쓴다. CLI를 올리거나
저가 모델·생각 강도를 시험할 때 번역 결과가 조용히 달라지지 않도록 ID를 직접 적는다. 모델을 바꿀 때는 같은 샘플 회차로 전후를 비교한 뒤
이 파일만 고친다.
"""

SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"

TRANSLATE = SONNET
SPEAKER_CRITIC = SONNET
TRANSLATION_CRITIC = SONNET
FIT = SONNET
EMOTION = SONNET
BRIEFING = SONNET
SHOW_RESEARCH = SONNET
SHOW_DRAFT = OPUS  # 작품당 한 번 실행하므로 속도보다 정확도를 우선한다.
