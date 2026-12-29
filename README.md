# DubNote · 더빙 시트 자동 제작 툴

한국어 영상을 넣으면 **화자 + 번역 대사**가 채워진 더빙 시트(엑셀)를 만들어요.
번역 언어는 멕시코 스페인어(`es-MX`)가 기본이고, 브라질 포르투갈어(`pt-BR`)도 같은 흐름으로 돌아가요.
설계·제작: 김재원 (AnAI), 2026-11 ~ 2026-12.

이 저장소에는 **작품 데이터가 없어요.** 새 작품은 툴 안의 에이전트로 만들고, 시험용 영상(예능·드라마)을 넣어 보면서 보완하면 돼요.

---

## 1. Docker 설치와 실행

Windows와 macOS는 Docker Desktop의 Linux 컨테이너 모드, Linux는 Docker Engine과 Compose v2 이상을 사용합니다. 실행 이미지는 Linux AMD64입니다. Python 3.11, CPU용 PyTorch, Claude Code CLI, 한국어·영어 Tesseract, PANNs 모델을 이미지에 포함합니다.

### AWS 인증 설정

DB 접속 정보와 AI 서비스 키는 도쿄 리전(`ap-northeast-1`)의 기존 AnAI DB 시크릿에서 읽습니다. 기본값인 개발 환경은 `dev/rds/anai-dev`, `RUN_ENV=production`은 `production/rds/anai-wave`를 사용합니다.

| 필드 | 용도 |
|---|---|
| `host`, `username`, `password` | 필수. PostgreSQL 호스트, 계정, 비밀번호 |
| `GROQ_API_KEY` | 필수. Groq 받아쓰기 키 |
| `ANTHROPIC_API_KEY` | 권장. 회사 명의 Anthropic API 키. 있으면 Claude CLI가 이 키로 호출하고 API 요금으로 과금됩니다. |
| `CLAUDE_CODE_OAUTH_TOKEN` | `ANTHROPIC_API_KEY`가 없을 때만 쓰는 구독 토큰. CLI의 `claude setup-token`으로 발급합니다. 둘 중 하나는 필수입니다. |
| `gemini_key` 또는 `GEMINI_API_KEY` | 선택. Gemini 화자 교차 확인용 키. 두 값이 모두 있으면 `GEMINI_API_KEY`를 사용합니다. |

시크릿 이름이나 리전을 변경하려면 프로젝트 루트의 `.env`에 `DUBSCRIPT_DB_SECRET_ID`, `DUBSCRIPT_DB_SECRET_REGION`을 설정합니다. AI 서비스 키를 DB 접속 정보와 분리하려면 `DUBSCRIPT_AI_SECRET_ID`에 전용 시크릿 이름을 지정합니다. 지정하지 않으면 DB 시크릿에서 함께 읽고, 리전은 두 시크릿이 같은 `DUBSCRIPT_DB_SECRET_REGION`을 씁니다.

앱은 AWS SDK로 현재 시크릿을 읽습니다. 실행 주체에 해당 ARN의 `secretsmanager:GetSecretValue`를 부여하세요. 고객 관리형 KMS 키로 암호화한 경우에는 그 키의 `kms:Decrypt`도 필요합니다. 값은 프로세스 메모리에 5분간 캐시합니다. 토큰을 교체하면 이후 요청에서 새 값을 가져옵니다.

로컬 Compose는 현재 터미널의 AWS 임시 자격 증명을 컨테이너에 전달합니다. 예를 들어 AWS CLI v2의 SSO 프로필 `dubscript`를 사용하는 경우 먼저 `aws sso login --profile dubscript`를 실행하고 **같은 터미널**에서 다음 명령을 실행합니다.

PowerShell:

```powershell
$session = aws configure export-credentials --profile dubscript --format process | ConvertFrom-Json
$env:AWS_ACCESS_KEY_ID = $session.AccessKeyId
$env:AWS_SECRET_ACCESS_KEY = $session.SecretAccessKey
$env:AWS_SESSION_TOKEN = $session.SessionToken
```

Bash:

```bash
eval "$(aws configure export-credentials --profile dubscript --format env)"
```

로컬 세션이 만료되면 위 절차로 갱신한 뒤 `docker compose up -d --force-recreate`를 실행합니다.

### PostgreSQL과 S3 설정

| 환경 | 기존 DB 시크릿 이름 | 비공개 S3 버킷 기본 이름 |
|---|---|---|
| 개발 (기본) | `dev/rds/anai-dev` | `anai-dubnote-assets-dev` |
| 운영 (`RUN_ENV=production`) | `production/rds/anai-wave` | `anai-dubnote-assets-prod` |

DB 이름은 `anai`, 포트는 `5432`입니다. 컨테이너에서 DB 호스트에 접속할 수 있어야 하며 RDS CA로 서버 인증서를 검증합니다.

S3 버킷도 기본 리전은 `ap-northeast-1`입니다. 미리 생성한 버킷의 퍼블릭 액세스 차단을 활성화하고, 다른 이름이나 리전을 사용할 때는 `DUBSCRIPT_S3_BUCKET`, `DUBSCRIPT_S3_REGION`을 설정합니다. 실행 역할에 버킷의 `shows/*`, `jobs/*` 객체에 대한 `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload`를 부여하세요. 고객 관리형 KMS 키를 사용하면 S3 객체에 대한 `kms:GenerateDataKey`, `kms:Decrypt` 권한도 필요합니다.

앱은 시작할 때 `anai` DB에 `dubnote` 스키마와 전용 테이블을 준비합니다. DB 계정에는 최초 스키마·테이블 생성 및 이후 읽기·쓰기 권한이 필요합니다. 작품·회차·작업 대기열·검수 변경 이력·로그인 세션은 PostgreSQL에 저장하며, 사용자별 S3 객체 키도 같은 DB에 기록합니다. 원본·결과 시트·검수 ZIP·음성 및 파이프라인 복구 파일은 S3에 저장합니다. 다운로드는 서버가 세션 소유자를 조회한 뒤 발급한 5분짜리 URL을 사용합니다.

기존 사용자별 볼륨을 이관할 때는 작업 종료 후 앱을 멈추고 볼륨을 백업한 다음 아래 명령을 실행하세요. 기존 DB 행은 건너뛰므로 중단 후 다시 실행할 수 있습니다. 소유자를 알 수 없는 구형 공용 폴더는 별도 배정이 필요합니다. SQLite에서 로그인했던 사용자는 전환 후 다시 로그인합니다.

```bash
docker compose stop app
docker compose build app
docker compose run --rm app python -m ct.services.migrate_storage
docker compose up -d app
```

### 시작과 확인

DubNote는 다른 AnAI 서비스와 같은 Microsoft 로그인 API를 사용합니다. 배포 환경에서는 `.env`의 `DUBSCRIPT_PUBLIC_ORIGIN`에 브라우저에서 접속할 HTTPS 주소를 지정하세요. 기본값은 `http://localhost:8790`입니다. 인증에 사용할 AnAI API의 Microsoft Entra 앱 등록에 **Web** 리디렉션 URI `<DUBSCRIPT_PUBLIC_ORIGIN>/microsoft`를 추가하세요. 개발용 AnAI API를 연결하려면 `ANAI_SERVICE_API_URL`을 해당 API 주소로 지정하세요. 기본값은 운영 AnAI API입니다.

AnAI 공통 서비스 API는 어느 Microsoft 계정으로 로그인해도 사용자를 만들기 때문에, DubNote는 `auth-check`가 돌려주는 `user_email`의 도메인을 한 번 더 확인합니다. 기본값은 `an-ai.ai`이고, `.env`의 `DUBSCRIPT_ALLOWED_EMAIL_DOMAINS`에 쉼표로 구분해 바꿀 수 있습니다. 허용 도메인이 아닌 계정은 세션을 만들지 않고 로그인 화면에서 회사 계정 안내를 보여 줍니다.

```bash
docker compose up -d --build
docker compose exec app python -m ct.services.setup
```

브라우저에서 **http://localhost:8790** 또는 설정한 사이트 주소를 열고 Microsoft 계정으로 로그인합니다. 사이드바에서 로그인한 계정을 확인하고 로그아웃할 수 있습니다. 세션은 8시간 동안 유효합니다. `/healthz`는 로그인 없이 확인할 수 있습니다. 로그인 후 왼쪽 아래에서 Groq와 Claude의 준비 상태를 확인하세요. Gemini는 선택 사항입니다.

- 로그 확인은 `docker compose logs -f app`, 종료는 `docker compose down`입니다.
- Compose의 `data` 볼륨에는 파이프라인 작업 사본, 모델 캐시와 Gemini 사용량 장부를 보관합니다. Groq 사용량 장부는 서버가 여러 대여도 한도를 함께 지키도록 DB(`dubnote.groq_usage`)에 저장합니다. 작업 사본이 없으면 서버는 DB의 객체 키를 이용해 S3에서 복구합니다. 진행 중인 단계는 마지막으로 저장한 입력·결과를 기준으로 다시 실행합니다.
- CLI에서 사용자 작업을 직접 처리할 때는 `DUBSCRIPT_JOB_OWNER=<사용자 UUID>`로 작업 경로를 지정합니다. 웹 워커를 통해 실행한 처리 결과는 자동으로 DB와 S3에 반영됩니다.

### 사내 서버 배포 체크리스트

로컬 실행(`localhost`)과 달리 여러 사람이 접속하는 서버에는 아래가 필요해요. 모두 이 저장소 밖에서 준비하는 항목이에요.

| 항목 | 내용 |
|---|---|
| 접속 주소 | HTTPS 주소를 `DUBSCRIPT_PUBLIC_ORIGIN`에 지정합니다. `localhost`가 아닌데 HTTPS가 아니면 앱이 시작되지 않습니다. `compose.yaml`은 `127.0.0.1:8790`에만 열려 있으므로 TLS를 끝내는 리버스 프록시나 로드밸런서가 그 포트로 전달해야 합니다. |
| 로그인 | Microsoft Entra 앱 등록에 **Web** 리디렉션 URI `<DUBSCRIPT_PUBLIC_ORIGIN>/microsoft`를 추가합니다. 회사 도메인 외 계정은 `DUBSCRIPT_ALLOWED_EMAIL_DOMAINS`로 막습니다. |
| AWS 권한 | 임시 자격 증명 환경변수 대신 실행 주체(IAM 역할)에 Secrets Manager 조회, S3 `shows/*`·`jobs/*` 읽기·쓰기 권한을 줍니다. 컨테이너에서 RDS 호스트에 접속할 수 있어야 합니다. |
| 시크릿 | Groq 키와 Claude 키(`ANTHROPIC_API_KEY`)를 넣습니다. DB 접속 정보와 분리하려면 전용 시크릿을 만들고 `DUBSCRIPT_AI_SECRET_ID`로 지정합니다. |
| S3 버킷 | 개발 `anai-dubnote-assets-dev`, 운영 `anai-dubnote-assets-prod`(또는 `DUBSCRIPT_S3_BUCKET`)를 미리 만들고 퍼블릭 액세스를 차단합니다. |
| 저장 볼륨 | `data` 볼륨은 유지합니다. 작업 사본이 없어져도 S3에서 복구하지만, 진행 중이던 단계는 마지막 저장 지점부터 다시 실행합니다. |
| 처리 용량 | 작업 워커는 DB 잠금으로 전체에서 하나만 돌아서, 서버를 여러 대 띄워도 회차는 한 번에 하나씩 처리합니다. 처리량을 늘리려면 워커 구조를 바꿔야 합니다. |
| 상태 확인 | `/healthz`는 로그인 없이 응답합니다. 로드밸런서 상태 검사에 사용하세요. |

### 개발 검증

PostgreSQL 스키마와 파일로 분리한 쿼리는 SQLFluff로 포맷합니다. 프로젝트 루트에서 `uv run --locked sqlfluff format ct/services`를 실행하면 `.sql` 파일을 정리하고, `uv run --locked sqlfluff lint ct/services`로 결과를 검사할 수 있습니다.

```bash
docker build --platform linux/amd64 --target test -t dubscript-tests .
docker run --rm dubscript-tests black --check ct tests
docker run --rm dubscript-tests ruff check --no-cache ct tests
docker run --rm dubscript-tests sqlfluff lint ct/services
docker run --rm dubscript-tests
```

---

## 2. 전체 흐름

```
작품 카드 (에이전트가 조사 → 사람이 승인)
        │
영상 ─▶ [1] 입력 검사 ─▶ [2] 오디오 ─▶ [3] 받아쓰기 ─▶ [4] 줄에 대사 붙이기
                                                         │
        [5] 화면 자막·소리 단서 (병렬) ─▶ [6] 목소리로 화자 ─▶ [7] 번역 + 화자 최종 판단
                                                         │
        [8] 비평·검증 (화자 / 번역 / 길이 / 감정) ─▶ [9] 규칙 검사 ─▶ [10] 엑셀 ─▶ [11] 확인 목록
```

회차는 한 번에 하나씩 처리해요. 실행 중인 회차(서버가 재시작돼 이어서 하는 회차)를 먼저 끝내고, 그다음에는 가장 오래전에 처리를 시작한 사용자의 회차를 고르고(한 번도 처리하지 않은 사용자가 가장 먼저예요), 같은 사용자 안에서는 등록한 순서대로 처리해요. 회차를 많이 올린 사용자가 다른 사용자의 회차를 계속 뒤로 미루지 않아요.

웹에서 등록한 회차는 `jobs/<사용자 UUID>/<작품>/EPxx/`에 저장해요. 같은 회차를 다시 업로드하면 기존 파일을 보존하고 충돌을 알려요. 기존 입력으로 재실행하려면 회차 화면의 ‘다시 돌리기’를 사용하세요.

---

## 3. 단계별 원리

### 작품 카드 (`shows/<사용자 UUID>/<작품>/`)
| 파일 | 역할 |
|---|---|
| `profile.json` | 화자 코드, 한국어 이름과 부르는 말(호칭), 번역 표기, 관계(존댓말 기준), 출연자 아닌 사람의 역할 코드, 받아쓰기 힌트 단어, 언어 |
| `style.md` | 작품 말투 지침. 공통 규칙 `rules/common_style.md` 뒤에 붙어 번역에 들어가요 |
| `checks.json` | 작품 금지어·이름 오표기. 공통 `rules/common_checks.json`에 더해져요 |
| `voices/` | 출연자 목소리 은행. 작품끼리 절대 섞이지 않아요 |

- **에이전트** (`ct/shows/agent.py`): 제목과 자료를 넣으면 3명이 나눠 인터넷을 조사해요(인물·관계 / 공식 표기 / 형식·용어). 핵심 사실은 다른 출처로 한 번 더 확인하고 카드 초안을 만들어요. 근거가 없는 건 지어내지 않고 질문으로 남겨요.
- **사람이 승인하기 전에는** 그 작품의 회차를 처리하지 않아요.
- **화자 코드 규칙:** 예능은 사람, 드라마는 배역 기준이에요. 5자 이하 활동명은 그대로 쓰고, 아니면 이름 이니셜(`M.J`)을 써요. 겹치면 성 이니셜을 더해요. 대사 안에서는 코드 대신 이름을 풀어 써요.

### [1] 입력 검사 (`ct/pipeline/inputs.py`, `ct/ui/job_files.py`)
- 영상, 템플릿 xlsx, SRT, 번역 초벌을 한꺼번에 넣어도 **종류와 언어를 내용으로 구분**해요.
- 영어 자막·템플릿과 영상이 **같은 회차인지** 대사로 확인해요.
- 템플릿이 없으면 줄을 직접 만들어요. 이건 검토용이고 납품용이 아니에요.
  - 영어 SRT나 번역 초벌 SRT가 있으면 **그 자막 줄대로** 나눠요(고객 시간과 1:1). 영상이 끝난 뒤에 시작하는 자막(광고 등)은 빼요.
  - 자막이 없으면 음성의 쉬는 구간으로 나눠요.

### [2] 오디오 (`ct/media/audio.py`)
- 소리 트랙이 여러 개면 **대사가 든 트랙을 자동으로 골라요.**
- 16kHz 모노로 바꾸고 **겹치는 조각**으로 나눠요. 조각 경계에서 말이 잘리지 않게 하려는 거예요.

### [3] 받아쓰기 · 타임코드 (`ct/transcription/asr_groq.py`, `ct/transcription/timing.py`)
- Groq Whisper(large-v3)로 한국어를 **단어 시각까지** 받아써요. 무료 한도는 DB의 Groq 사용량 장부(`dubnote.groq_usage`)로 지켜요. 키 하나를 모든 사용자가 나눠 쓰므로 사용자와 무관하게 한 곳에 쌓고, 24시간이 지난 줄은 새 줄을 넣을 때 지워요.
- 템플릿 시간이 실제 말소리와 밀려 있으면 **구간별로 어긋남을 찾아 보정**해요.

### [4] 줄에 대사 붙이기 (`ct/transcription/srt.py`, `ct/transcription/script_ko.py`)
- 받아쓴 단어를 템플릿 각 줄에 **정확히 한 번씩** 배정해요. 중복이나 누락이 없어요.
- 시간 없는 한글 대본이 있으면 대본의 말과 화자를 음성에 맞춰 줄에 얹어요.

### [5] 화면 자막 · 소리 단서 (번역과 동시에 진행)
- **화면 자막** (`ct/media/captions.py`): 줄마다 장면을 잘라 Tesseract으로 글자를 읽어요. 이름표("이름 ⟋ 대사")와 출연자별 자막 색으로 화자를 확인해요. 자막 글이 그 줄의 말과 맞을 때만 인정해요.
- **소리 단서** (`ct/media/sound_cues.py`): 음량 변화와 PANNs 소리 분류(웃음·한숨·외침)를 줄마다 붙여요. 감정 태그 단계에서 써요.

### [6] 목소리로 화자 (`ct/speakers/voice.py`, `ct/speakers/speaker.py`, `ct/speakers/enroll.py`)
- 줄마다 **ECAPA 목소리 지문**을 만들어 목소리 은행과 비교해요(kNN 투표).
- 차이가 크면 "자동", 애매하면 "중간·약함"으로 확신도를 매겨요.
- 첫 회차라 목소리가 없으면 **화면 이름표 줄로 목소리를 자동 등록**해요.
- 사람이 검토에서 확신한 줄은 **견본**으로 은행에 더해서, 회차가 쌓일수록 정확해져요.

### [7] 번역 + 화자 최종 판단 (`ct/translation/translate.py`, `ct/translation/briefing.py`, `ct/translation/lang.py`)
- **회차 브리핑:** 번역 전에 그 회차의 장소, 미션, 게스트, 용어를 인터넷에서 찾아 번역 메모로 넣어요.
- Claude가 작품 카드, 말투 지침, 관계(tú/usted), 목소리 확신도, 자막 단서를 함께 보고 **더빙용 대사와 최종 화자**를 정해요.
- 묶음으로 나눠 병렬 처리하고, 묶음마다 캐시해요. 다시 돌리면 바뀐 묶음만 다시 해요.
- 언어는 `ct/translation/lang.py`의 표 하나로 바뀌어요. 프롬프트와 규칙이 그 언어로 바뀌어요.

### [8] 비평 · 검증 (모두 "찾기 → 다른 호출로 검증" 2단 구조)
| 단계 | 하는 일 | 기본 |
|---|---|---|
| 화자 대조 (`captions`) | 화면 자막과 다른 화자를 1순위 확인으로 올려요 | 켜짐 |
| 화자 비평 (`speaker_critic.py`) | 대화 흐름(호칭, 질문과 대답)상 말이 안 되는 화자를 찾아요 | 꺼짐 (`--critic`) |
| 번역 비평 (`translation_critic.py`) | 뜻, 숫자, 부정, 주어, 이름, 존댓말 오류만 찾고, 검증을 통과한 것만 고쳐요 | 켜짐 |
| 길이 맞춤 (`fit.py`) | 시간보다 긴 줄을 규칙 한도까지만 줄여요. 45% 넘게 잘라야 하는 줄은 사람에게 넘기고, 줄인 줄은 뜻을 다시 검증해요 | 켜짐 |
| 감정 태그 (`emotion.py`) | 문맥과 소리 단서로 대사 앞에 `[happy][shout]` 같은 태그를 붙여요. 확실한 줄에만 붙여요 | 켜짐 |
| Gemini 교차 확인 (`crosscheck_gemini.py`) | 애매한 줄을 장면 오디오로 한 번 더 판단해요 | 꺼짐 (`--gemini`) |

회차 화면에서 회차별로 끄고 켤 수 있어요.

### [9] 규칙 검사 (`ct/translation/rules.py`, AI 없이 코드로)
- 금지어, 남은 외국어, 이름 오표기, 화자 값 형식, 빈칸, 초당 글자 수를 검사해요.
- **괄호 자막 줄**: 영어가 괄호뿐인 줄(`(Day 1)`)은 화면 글씨라 화자를 비우고 괄호 번역만 써요. 괄호와 대사가 섞인 줄은 `(괄호 번역), 대사` 순서로 쓰고 화자는 말한 사람이에요.
- 초당 글자 수는 **말하는 부분만** 세요(괄호 자막은 읽지 않으니 빼요). 길이 맞춤도 말 부분만 줄여요.
- 규칙은 `rules/`(공통, 언어별)와 작품 `checks.json`을 합쳐서 써요.

### [10] 엑셀 (`ct/workbooks/export.py`, `ct/workbooks/xlsx_guard.py`)
- **고객 템플릿 복사본**에 화자와 대사만 채워요. 번호, 시간, 양식은 건드리지 않아요.
- 저장한 뒤 다시 읽어서 원본과 비교해요(재검사).

### [11] 확인 목록 (`ct/review/review_list.py`, `ct/review/review_apply.py`)
- 사람이 들어볼 줄만 위험한 순서로 골라 줘요. **1순위는 최대 20줄**, 2순위는 화자 약함, 3순위는 길이·중간 확신이에요.
- 웹 화면에서 원음을 들으며 고치고 **반영**하면, 그 결과로 목소리 은행(`learning.py`)과 말투 규칙 제안(`style_learning.py`)이 업데이트돼요.
- **Codex 최종 검수 (선택):** 다른 AI에게 검수 꾸러미를 주고 고칠 제안만 받아요. 시트는 직접 고치지 않아요.

---

## 4. 설계 원칙
- **틀린 답보다 빈칸·확인 요청이 낫다.** 애매하면 자동으로 정하지 않고 확인 목록으로 보내요.
- **AI가 고친 건 다른 호출로 검증하고, 사람이 볼 수 있게 표시해요.** 원래 문장도 같이 남겨요.
- **한도·인증 오류는 건너뛰지 않고 멈춰요.** Claude 사용 한도나 API 키 거부는 같은 요청을 다시 보내도 실패하므로, 번역과 비평·길이 맞춤·감정 태그 어느 단계에서든 회차를 중단하고(종료 코드 6) 이유를 로그에 남겨요. 끝난 단계의 결과는 캐시에 남아 있어 '다시 돌리기'로 이어서 해요. 그 밖의 호출 실패는 선택 단계에 한해 건너뛰고 계속해요.
- **모델은 ID로 고정해요.** `sonnet`, `opus` 별칭은 Claude CLI 버전에 따라 가리키는 모델이 바뀌므로 `ct/services/models.py`에서 `claude-sonnet-5-5`처럼 단계별로 적어요. 모델을 바꿀 때는 같은 샘플 회차로 전후를 비교한 뒤 이 파일만 고쳐요.
- **납품 양식은 절대 바꾸지 않아요.** 채운 뒤 다시 읽어서 확인해요.
- **작품끼리 섞이지 않아요.** 카드, 규칙, 목소리가 작품마다 따로 있어요.
- **사용량 절약:** 캐시, 묶음 처리, 필요한 줄만 보내기를 써요. Claude는 회사 API 키(없으면 구독 토큰)로 써요.
- 기술과 결정 이유는 툴 화면의 **⚙ 설계 노트**(`ct/ui/design_notes.json`)에 하나씩 정리돼 있어요.

---

---

## 5. 데이터와 보안
- 영상·자료는 Docker Compose의 `data` 볼륨에 저장합니다. Groq는 받아쓰기용 오디오, Claude는 대사·조사 자료, 선택한 경우 Gemini는 장면 오디오를 받습니다.
- Groq·Gemini 키와 Claude API 키(또는 구독 토큰)는 AWS Secrets Manager에서 런타임에 읽습니다.
- `shows/`, `jobs/`, 영상, 시트는 **저장소에 올리지 않아요** (`.gitignore`). 회사 영상은 공개 도구에 올리지 마세요.
- 대사 전체를 OpenAI/Codex로 보내려면 회사 승인이 필요해요.

### Claude 사용량 기록

Claude를 호출할 때마다 입력·캐시 쓰기·캐시 읽기·출력 토큰, CLI가 계산한 금액, 소요 시간, 성공 여부를 `dubnote.claude_usage`에 한 줄로 저장해요. 회차 처리는 단계(`briefing`, `translate`, `critic`, `tcritic`, `fit`, `emotion`, `fix`)를, 작품 조사와 말투 제안은 `show_agent`, `style_learning`을 표시해요. 프롬프트와 대사 내용은 저장하지 않아요. 저장에 실패해도 회차 처리는 멈추지 않고 로그에 경고만 남겨요.

로그인한 사용자 본인의 사용량은 `GET /api/usage`로 볼 수 있어요. `show`, `ep` 쿼리로 작품과 회차를 좁히면 작품·회차·단계·모델별 호출 수, 토큰, 금액과 합계가 `{ items, total }`로 와요. 금액은 CLI가 계산한 값이라 API 키로 호출하면 API 정가 기준이에요.

---

## 6. 폴더 지도

| 위치 | 내용 |
|---|---|
| `ct/web.py` | 앱 진입점. Docker가 `python -m ct.web`으로 웹 서버를 시작합니다. |
| `ct/ui/` | 도메인별 웹 API(`routers/`), 화면 파일(`static/`), 설계 노트 |
| `ct/pipeline/` | 회차 입력 검사와 전체 작업 순서(`run.py`) |
| `ct/shows/` | 작품 카드, 출연자 정보와 작품별 설정 |
| `ct/media/` | 오디오 추출, 화면 자막 OCR, 음향 분석 |
| `ct/transcription/` | 받아쓰기, 자막·대본 읽기, 대사와 시간 맞추기 |
| `ct/speakers/` | 화자 등록·식별, 음성 견본과 판별 결과 검증 |
| `ct/translation/` | 번역, 언어별 규칙, 번역 검수, 대사 길이와 감정 태그 |
| `ct/review/` | 검토 목록, 수정 사항 반영, 검토 결과 학습 |
| `ct/workbooks/` | 납품 엑셀 작성과 서식 보존 검사 |
| `ct/services/` | 외부 서비스 인증, Claude CLI 호출, 연결 상태 확인 |
| `ct/core/` | Docker 실행 환경 확인, 공통 경로와 파일 처리 |
| `rules/` | 언어별 공통 말투·검사 규칙 |
| `tests/` | 가짜 작품 카드로 실행하는 테스트 → `docker run --rm dubscript-tests` |
| `pyproject.toml`, `uv.lock` | Python 버전과 의존성 설정, 설치할 패키지 버전 기록. 이미지를 빌드할 때 uv로 설치해요 |
| `Dockerfile`, `compose.yaml` | Linux 컨테이너 이미지와 로컬 실행 설정 |
| `/data` | 작품, 회차, 모델 캐시, Gemini 사용량 장부를 보존하는 볼륨 |
