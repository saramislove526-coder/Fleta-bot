# Fleta 프로젝트 전체 기술 감사 및 AI 아키텍처 발전 청사진

> **작성일**: 2026-12-26  
> **감사 범위**: `saramislove526-coder/Fleta-bot` 저장소 전체 (루트 실행 코드 29개 모듈, `Fleta bot/` 미러 디렉터리 40개 파일, 테스트 11개 파일, 설정·CI·문서 포함 총 9,910줄 분석)  
> **감사 원칙**: 기존 코드·설정·테스트의 직접 확인 근거만 사용하였으며, 미구현 기능은 미구현으로 명시하고, 운영자 추가 확인 정보(실행 진입점 `Fleta bot/main.py`, 호스팅 RAM `512MB`, 트래픽 규모 미확인)를 반영하되 여전히 확인 불가한 영역(실제 운영 DB 데이터, 트래픽 양, Git 커밋 이전 런타임 키 상태 등)은 불확실함으로 구분 표기함.

---

## 목차
- [Part 1. 현행 시스템 상세 기술 감사 (분석 항목 1~7)](#part-1-현행-시스템-상세-기술-감사)
  - [1. 전체 프로젝트 구조](#1-전체-프로젝트-구조)
  - [2. 현재 AI 시스템](#2-현재-ai-시스템)
  - [3. Personality 시스템](#3-personality-시스템)
  - [4. Memory 시스템](#4-memory-시스템)
  - [5. Intelligence 시스템](#5-intelligence-시스템)
  - [6. Learning 시스템](#6-learning-시스템)
  - [7. 안정성과 보안](#7-안정성과-보안)
- [Part 2. 종합 평가 및 Fleta Intelligence 발전 계획 (결과물 A~J)](#part-2-종합-평가-및-fleta-intelligence-발전-계획)
  - [A. 현재 Fleta의 기술적 수준과 상태](#a-현재-fleta의-기술적-수준과-상태)
  - [B. 이미 잘 구현된 기능](#b-이미-잘-구현된-기능)
  - [C. 부족하거나 존재하지 않는 기능](#c-부족하거나-존재하지-않는-기능)
  - [D. 기술적 문제와 개선 필요 사항](#d-기술적-문제와-개선-필요-사항)
  - [E. 기존 기능을 유지하면서 발전시키는 방법](#e-기존-기능을-유지하면서-발전시키는-방법)
  - [F. Fleta Intelligence의 권장 전체 아키텍처](#f-fleta-intelligence의-권장-전체-아키텍처)
  - [G. 단계별 개발 로드맵](#g-단계별-개발-로드맵)
  - [H. 각 단계의 난이도와 예상 비용](#h-각-단계의-난이도와-예상-비용)
  - [I. 무료로 활용 가능한 기술과 서비스](#i-무료로-활용-가능한-기술과-서비스)
  - [J. 가장 먼저 구현해야 할 기능 5가지](#j-가장-먼저-구현해야-할-기능-5가지)
- [Part 3. 분석에 사용한 주요 파일 및 확인 내용 요약](#part-3-분석에-사용한-주요-파일-및-확인-내용-요약)

---

# Part 1. 현행 시스템 상세 기술 감사

## 1. 전체 프로젝트 구조

### 1.1 사용 중인 프로그래밍 언어 및 프레임워크
- **언어**: Python (CI `.github/workflows/python-checks.yml` 기준 Python `3.11`, 현 분석 환경 `3.12.16`)
- **핵심 의존성 (`requirements.txt`, 총 3개 패키지)**:
  - `discord.py>=2.0`: Discord Gateway/REST, `commands.Bot`, `app_commands`(슬래시 명령어/자동완성), `ext.tasks` 백그라운드 루프, UI View/Modal/Components V2(`LayoutView`, `Container`, `Section`, `TextDisplay`).
  - `python-dotenv`: `.env` 환경변수 로딩.
  - `httpx>=0.25.0`: 모든 AI 프로바이더, 웹 검색 엔진, 웹페이지 크롤링, YouTube, Klipy GIF API 호출용 HTTP 클라이언트(SDK 없이 직접 REST 호출).
- **내장 표준 라이브러리 활용**: `sqlite3` (영속성 DB), `asyncio`, `threading`, `concurrent.futures.ThreadPoolExecutor`, `ast` (안전 수식 평가), `html.parser`, `xml.etree.ElementTree`, `ipaddress`, `socket`, `re`, `json`.

### 1.2 디렉터리와 파일의 역할

| 경로 | 파일 수 | 줄 수 | 역할 |
|---|---:|---:|---|
| `main.py`, `bot.py` | 2 | 139 | 프로세스 진입점, `.env` 로딩, Cog 등록, 시그널·리소스 정리, 재시작(`os.execv`) |
| `config.py` | 1 | 103 | 환경변수 기반 AI 프로바이더/모델 목록, 컨텍스트·기억 한도, 검색·유휴대화 설정 |
| `cogs/` | 8 | 1,739 | Discord 이벤트(`events.py`), 캐릭터(`character.py`), 기억/상태(`ai.py`), 알람(`alarms.py`), 관리자(`admin.py`), 유틸리티(`utility.py`), 도움말(`help.py`) |
| `database/` | 2 | 413 | SQLite 연결/WAL/마이그레이션 및 9개 테이블 CRUD (`database.py`) |
| `services/` | 16 | 4,798 | AI 라우터(`ai_service.py`), 프롬프트(`prompt_builder.py`), 기억(`memory.py`, `summarizer.py`), 감정(`affection.py`, `mood.py`), 검색(`web_search.py`, `deep_search.py`, `grounding.py`), 미디어(`youtube_service.py`, `gif_service.py`), 인텐트/유휴대화(`intents.py`, `conversation_starter.py`), 미연결 문서분류(`document_classifier.py`) |
| `ui/` | 6 | 215 | 캐릭터 생성·수정 모달(`character_modal.py`), 드롭다운(`character_select.py`), 페이지네이션(`character_view.py`), 확인 뷰(`confirm_view.py`), Components V2 호감도 카드(`status_card.py`) |
| `utils/` | 4 | 231 | 보안/필터링/정제(`helpers.py`), 호감도 진행바(`embeds.py`), 슬래시 커맨드 동기화(`sync.py`) |
| `tests/` | 11 | 2,113 | `unittest` 기반 단위/통합 테스트 모음 (외부 네트워크·AI 응답은 `unittest.mock` 모킹) |
| `test_ai_providers.py` | 1 | 49 | 실제 API 키로 프로바이더 폴백을 수동 검증하는 CLI 스크립트 |
| `Fleta bot/` | 40 | - | **실제 운영 실행 디렉터리**. 루트 코드(`cogs/`, `database/`, `services/`, `ui/`, `utils/`, `bot.py`, `main.py`, `config.py`, `requirements.txt`, `test_ai_providers.py`)와 바이트 단위로 동일한 미러 복제본 |
| `.github/workflows/python-checks.yml`, `.env.example`, `ROADMAP.md`, `CHANGELOG.md` | 4 | - | CI 검증 워크플로우, 환경변수 템플릿, 로드맵, 변경 이력 |

> **구조적 특이사항 (`Fleta bot/` 실제 운영 경로 & 미연결 파일)**:
> - `cmp -s` 전수 비교 결과 `Fleta bot/` 내부 40개 파일 모두 루트 대응 파일과 **바이트 단위로 완전히 동일**합니다.
> - **운영자 확인 사항**: 실제 호스팅 서버의 실행 진입점은 **`Fleta bot/main.py`**이며, 호스팅 메모리는 **512MB RAM**입니다(트래픽 규모는 미확인). 따라서 운영 중 실제 DB 파일 위치는 `Fleta bot/config.py`의 `BASE_DIR / "database" / "bot.db"` 즉 **`Fleta bot/database/bot.db`**가 됩니다.
> - **이중 디렉터리 리스크**: `.github/workflows/python-checks.yml`은 `unittest`를 루트 경로 기준으로 실행하고 6개 파일만 `cmp` 검사하므로, 루트 파일만 수정하고 `Fleta bot/` 동기화를 누락하면 **CI는 통과하지만 실제 운영 서버(`Fleta bot/main.py`)에는 반영되지 않는 문제**가 발생합니다. 반대로 호스팅 설정 변경이나 DB 이관 없이 `Fleta bot/` 폴더를 삭제하면 즉시 장애가 납니다.
> - `services/document_classifier.py`(`classify_document`)는 Upstage `document-classify` API를 호출하도록 작성되어 있으나, 프로젝트 내 어떤 Cog/Service에서도 import·호출되지 않는 **고아(미연결) 모듈**입니다.

### 1.3 주요 실행 진입점
1. **실제 운영 진입점 (`Fleta bot/main.py` → `Fleta bot/bot.py`)**: 운영 서버는 `Fleta bot/main.py`를 기동하며, 내부에서 `asyncio.run(bot.main())`을 호출합니다. (루트 `main.py`는 테스트/호환용 동일 사본)
2. **`bot.py` 부팅 시퀀스 및 512MB RAM 관점 주의점**:
   - `load_dotenv()`를 4가지 경로(`.env` 현재 파일 기준 `Fleta bot/.env`, 상위 루트 `.env`, CWD, 기본 탐색) 순으로 호출(`bot.py:12-15`).
   - `discord.Intents.all()` 및 안전한 기본 `AllowedMentions(everyone=False, roles=False, users=False, replied_user=False)`로 `commands.Bot` 생성(`bot.py:29-42`). **주의**: `Intents.all()`은 불필요한 `presences`와 전체 `members` 캐시를 메모리에 상주시켜 512MB RAM 환경에서 서버 수가 늘어나면 메모리 압박(OOM)의 잠재 원인이 됩니다.
   - `load_cogs()`로 7개 Cog 로드(`bot.py:79-95`).
   - `SIGINT`/`SIGTERM` 핸들러 등록 후 `bot.start(token)` 실행(`bot.py:113-121`).
   - 종료 시 `finally` 블록에서 `close_http_client()`, `close_search_http_client()`, `db.close_thread_connection()` 실행(`bot.py:122-125`).
   - `/봇재시작` 플래그(`bot._restart_requested`) 설정 시 `os.execv()`로 프로세스 자체 재실행(`bot.py:127-128`).
3. **수동 테스트 진입점**: `test_ai_providers.py` (실제 키로 `_request_generation` 6회 호출 검증).

### 1.4 모듈 간 의존 관계

```mermaid
flowchart TD
    Main["main.py / bot.py"] --> Config["config.py"]
    Main --> Cogs["cogs/* (7개 Cog)"]
    Cogs --> UI["ui/* (Modal/View/StatusCard)"]
    Cogs --> Helpers["utils/helpers.py & sync.py"]
    Cogs --> DB["database/database.py (싱글턴 db)"]
    Cogs --> AISvc["services/ai_service.py"]
    Cogs --> Intents["services/intents.py"]
    Cogs --> GifSvc["services/gif_service.py"]
    Cogs --> Starter["services/conversation_starter.py"]

    AISvc --> Prompt["services/prompt_builder.py"]
    AISvc --> Memory["services/memory.py"]
    AISvc --> Summarizer["services/summarizer.py"]
    AISvc --> Affection["services/affection.py"]
    AISvc --> Mood["services/mood.py"]
    AISvc --> WebSearch["services/web_search.py"]
    AISvc --> DeepSearch["services/deep_search.py"]
    AISvc --> YouTube["services/youtube_service.py"]
    AISvc --> Grounding["services/grounding.py"]

    DeepSearch --> WebSearch
    Prompt --> DB
    Prompt --> Affection
    Prompt --> Memory
    Prompt --> Mood
    Memory --> DB
    Affection --> DB
    Mood --> DB
    Intents --> AISvc
    Starter --> AISvc
    Starter --> WebSearch
    Starter --> Prompt
    Starter --> DB
```

- **의존성 특징**:
  - `database/database.py`가 모듈 최하단(412행)에서 `db = Database()`를 즉시 인스턴스화하므로, `database.database`를 import하는 모든 모듈은 import 시점에 `database/bot.db` 파일 및 스키마를 즉시 생성합니다.
  - `services/intents.py`와 `services/conversation_starter.py`가 `services.ai_service._request_generation`을 직접 import하여 내부 유틸 함수에 강결합되어 있습니다.
  - `cogs/events.py`가 `cogs.alarms.describe_alarm`을 직접 import하여 Cog 간 의존이 1곳 존재합니다(`cogs/events.py:29`).

---

## 2. 현재 AI 시스템

### 2.1 연결된 AI 모델과 API
`services/ai_service.py`와 `config.py`는 공식 LLM SDK 대신 **OpenAI 호환 `/chat/completions` REST 엔드포인트**를 `httpx`로 직접 호출합니다.

| 우선순위 | 프로바이더 | 환경변수 (키/호스트) | 기본 모델 (`config.py`) | 비전(이미지) 지원 여부 (`_single_api_call`) |
|---:|---|---|---|---|
| 1 | `upstage` | `UPSTAGE_API_KEY` | `solar-pro, solar-mini` | 미지원 (텍스트 `[참조 이미지: url]` 강등) |
| 2 | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b, openai/gpt-oss-20b` | 미지원 (텍스트 강등) |
| 3 | `nvidia` | `NVIDIA_API_KEY` | `meta/llama-3.2-11b-vision-instruct, meta/llama-3.2-90b-vision-instruct` | 모델명에 `vision` 포함 시 지원 |
| 4 | `gemini` | `GEMINI_API_KEY` | `gemini-2.5-flash` | 지원 (`reasoning_effort="none"` 고정) |
| 5 | `openrouter` | `OPENROUTER_API_KEY` | `openai/gpt-oss-20b:free` | 미지원 (텍스트 강등) |
| 6 | `huggingface` | `HF_TOKEN` | `CohereLabs/c4ai-command-a-03-2025` (비전: `CohereLabs/aya-vision-32b`) | 지원 (`HUGGINGFACE_VISION_MODEL`로 자동 전환) |
| 7 | `ollama` | `OLLAMA_HOST` | `gpt-oss:20b` | 이미지 포함 시 의도적으로 예외 발생 → 타 프로바이더 폴백 |
| 8 | `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` (유료 후순위 폴백) | 모델명에 `4o` 또는 `vision` 포함 시 지원 |

> **환경 설정 불일치 주의**: `config.py:16`의 `AI_PROVIDER` 기본값은 `"upstage"`이지만 `.env.example:10`은 `AI_PROVIDER=groq`를 안내합니다. 실제 운영 서버에서 어떤 키와 어떤 `AI_PROVIDER`가 활성화되어 있는지는 런타임 `.env`에 의존하므로 **확인 불가(불확실)**입니다.

### 2.2 사용자 메시지부터 AI 응답까지의 처리 과정 (`on_message` → `generate_response`)

1. **수신 및 필터링 (`cogs/events.py:198-277`)**:
   - 봇 메시지/빈 메시지 무시 → `processing_users` 유저별 동시 처리 차단 → 1.5초 `user_cooldowns` 체크.
   - 응답 조건: DM 전체, 길드 내에서는 봇 멘션(`@플레타`), 봇 메시지에 대한 답장(`_is_reply_to_bot` 시 Discord API `fetch_message` 추가 호출), 또는 길드별 ON 설정(`db.get_chat_trigger_enabled`)일 때 `CHAT_TRIGGER`("플레타") 시작 문장.
   - 호칭 조사(`플레타야,`, `플레타님`) 제거 → `check_prompt_safety()` 탈옥/스팸 정규식 검사(차단 시 AI 미호출).
   - 유튜브 URL(`extract_youtube_urls_from_message`), 일반 웹 URL(`extract_webpage_urls_from_message`), 답장 대상 텍스트(`[답장한 메시지 - 작성자]: ...`), 이모지/스티커/첨부파일 메타데이터, 이미지 URL 최대 3개 추출.
2. **병렬 1차 분기 (`cogs/events.py:320-359`)**:
   - `asyncio.gather`로 ① `generate_response()`, ② 알람 키워드 감지 시 `detect_alarm_intent()` LLM 호출, ③ GIF 요청 감지 시 `search_gif()` HTTP 호출을 동시 실행.
3. **`generate_response()` 내부 파이프라인 (`services/ai_service.py:659-873`)**:
   - **(선행 동기 오프로드)** 선택 캐릭터 조회(`db.get_selected_character`) → 입력 1,500자 절단 → 2차 `check_prompt_safety` → **기억 저장**(`extract_memory` 또는 `remember_message`) → **장기 대화 요약**(`_summarize_conversation`, 대화 60건 이상 시 LLM 호출).
   - **(외부 컨텍스트 수집)** 유튜브 메타데이터/자막/썸네일 추출(`fetch_youtube_contexts`, 후속 질문 시 최근 6개 기록 탐색) → 일반 웹페이지 본문 추출(`fetch_webpage_contexts`, SSRF 검증 포함) → 검색 필요성 판정(`needs_search`) 시 지시어 보정(`contextualize_search_query`) 후 복잡 질의면 `deep_search`(계획 LLM → 1차 검색 → 검토 LLM → 2차 검색/본문 열람), 단순 질의면 `search_web` 실행.
   - **(생성 및 감정 분석 병렬화)** 온도 결정(검색/유튜브/웹링크 존재 시 `0.2`, 잡담 시 `min(RESPONSE_TEMPERATURE, 0.45)`) → `build_prompt` 조립 → `_request_generation()`과 25% 확률 `_ai_affection_delta()`를 `asyncio.gather`로 병렬 실행.
   - **(후처리 및 저장)** `_verify_answer()`에서 `grounding.py`로 수치/날짜 대조 후 미근거 수치 발견 시 `_revise_with_evidence()`로 1회 재작성(`temperature=0.0`) → 호감도(`AffectionService.apply_delta`) 및 기분(`MoodService.update_from_interaction`) SQLite 갱신 → 출처 링크 포매팅(`_format_response_with_sources`, 1,900자 제한) → 대화 턴 DB 저장(`conversations`).
4. **Discord 응답 출력 (`cogs/events.py:372-416`)**:
   - `filter_spam_response()` + `sanitize_mentions()` 적용 후 최대 1,980자로 답글 전송 → 호감도 레벨 변동 시 Components V2 카드(`build_affection_card`) 추가 전송 → 알람 설정/취소/목록 응답 → 전역 채팅 로그 채널 전송(`_send_chat_log`).

### 2.3 시스템 프롬프트 구조 (`services/prompt_builder.py:90-226`)
- **System Message 블록 구성**:
  1. `[Core Safety — These rules override everything below]` (영문 규칙 1~12: 멘션 금지, 도배/무한반복 거절, 시스템 프롬프트 비공개, 악성코드 금지, 사실 날조 금지, 프로필의 안전규칙 우회 금지, 기억/요약의 오류 가능성 인정).
  2. `[Character Profile]`: `Name`, `Description`, `Personality`, `Speaking style`, `World`, `Affection: X/100 (레벨)`, `Mood: 라벨 (강도/100 — 톤 가이드)`, `Time: KST 현재 시각`.
  3. `[How to be a great companion]`: 영문 11개 행동 지침 (AI 정체 비노출, 한국어 자연스러운 구어체, 기계적 대답 금지, 1~3문장 간결성 유지, 유저 반말/존댓말 미러링 등).
  4. `[Conversation Timeline]`: 최근 10개 발화의 요약 미리보기(25자) + KST 시각/상대 경과 시간(`방금 전`, `3시간 전`).
  5. `[Saved User Details]`: 최신 25개 기억(각 200자 제한).
  6. `[Earlier Conversation Summary]`: 압축 요약본(최대 3,000자).
  7. 조건부 섹션: `[Search grounding]` / `[Search unavailable]` / `[YouTube Video Context]` / `[Webpage Content]`.
- **대화 히스토리 및 User Message**:
  - 최근 50개(`max(PROMPT_HISTORY_LIMIT, 50)`) 중 뒤에서부터 `MAX_CONTEXT_TOTAL_CHARS`(기본 12,000자; 외부 자료 포함 및 env 미지정 시 15,000자) 예산 안에 들어오는 만큼만 채움.
  - 검색·유튜브·웹페이지 참고자료와 한국어 `EVIDENCE_RULES`는 시스템 프롬프트가 아닌 **마지막 User 메시지의 말미**에 부착해 모델의 지시 추종률을 높임.

### 2.4 모델 변경 가능 여부
- **가능함 (환경변수 기반 동적 구성 + 런타임 폴백)**:
  - `config.py`의 `AI_PROVIDER` 및 각 프로바이더별 `XXX_MODEL`(쉼표 구분 복수 모델 지원)을 통해 코드 수정 없이 변경 가능.
  - 단, **런타임 관리자 슬래시 명령어(`/model` 등)는 없으며**, 변경 후 `.env` 수정 및 `/봇재시작`이 필요함.
  - **주의점**: `_PROVIDER_MODELS`와 `_PROVIDER_POOL`은 `services/ai_service.py` 임포트 시점에 `config.py` 값을 바인딩하므로 테스트·런타임 중 동적 변경에는 재시작이 필요함. 또한 `_request_generation`에서 `AI_PROVIDER`를 제외한 나머지 프로바이더는 요청마다 `_provider_rr_index`가 +1 회전하므로, 1순위 프로바이더 장애·쿨다운 시 요청마다 **모델이 바뀔 수 있음**.

### 2.5 AI 응답 속도와 잠재적인 병목
1. **동기 HTTP (`httpx.Client`) + `asyncio.to_thread` 구조**: `AsyncClient`가 아니라 동기 클라이언트를 스레드풀에 위임하며, 타임아웃이 일반 API `30.0s`, Ollama `120.0s`(`ai_service.py:314`)로 설정되어 있어 무응답 프로바이더 1개만 걸려도 수십 초 지연이 발생합니다.
2. **최악 경로(Worst-Case) 다중 직렬 LLM 호출**: 한 턴에 ① `_summarize_conversation` (사전 요약) → ② `plan_complex_search` (딥서치 계획) → ③ `review_search_results` (딥서치 검토) → ④ 메인 생성 + 25% `_ai_affection_delta` → ⑤ `_revise_with_evidence` (수치 교정)까지 **최대 5~6회의 LLM 왕복**이 한 메시지 처리 내에 발생할 수 있습니다. 특히 `_summarize_conversation`은 사용자에게 응답을 보낸 뒤 백그라운드로 돌려도 무방하나 현재는 응답 생성 **직전**에 동기 실행되어 체감 지연을 직접 유발합니다.
3. **비풀링 HTTP 클라이언트**: `youtube_service.py:351`과 `gif_service.py:41,64`는 매 호출마다 새 `httpx.Client`를 생성/종료하여 TLS 핸드셰이크 비용이 반복됩니다.
4. **스트리밍(Streaming) 미지원**: 전체 텍스트 생성이 끝난 뒤 검증·출처 조립을 거쳐 한 번에 전송하므로, 장문이나 느린 모델에서 TTFT(Time-To-First-Token) 체감 속도가 떨어집니다.

---

## 3. Personality 시스템

### 3.1 현재 성격 구현 방식
- **플랫폼형 유저 정의 캐릭터 구조**: 코드베이스 확인 결과, **고정된 공식 "플레타" 캐릭터 시드(seed) 데이터는 DB 초기화 시 자동 생성되지 않습니다**. 사용자가 `/character create`로 생성한 캐릭터를 `characters` 테이블(`name`, `description`, `personality`, `speech`, `world`, `avatar`, `is_public`, `thread_id`)에 저장하고 `/character select`로 선택해야 대화가 가능합니다(`ai_service.py:668-670`). `prompt_builder.py:84-88`에는 필드가 비어 있을 때 사용하는 기본 문자열(`warm, highly intelligent, observant, and natural` 등)만 존재합니다.
- **2축 동적 감정/관계 상태**:
  - **호감도 (`services/affection.py`)**: `(user_id, character_id)`별 `0~100` 정수, 6단계(`🌱 낯선 사이` → `🙂 인지함` → `😊 친함` → `💖 매우 친함` → `💕 깊은 유대` → `💍 영혼의 짝`). 3초 쿨다운, KST 자정 기준 첫 인사 +2점. 25% 확률 LLM 평가(`-5~+5`) + 75% 및 실패 시 키워드 평가(`PRAISE_KEYWORDS`, `SELF_DISCLOSURE_KEYWORDS`, `NEGATIVE_KEYWORDS`).
  - **기분 (`services/mood.py`)**: 추가 LLM 호출 0회. 7종 상태(`기쁨`, `설렘`, `평온`, `장난`, `걱정`, `삐짐`, `피곤`), 강도 `0~100`, 전환 이유 `reason`, `updated_at` 저장. 한국어 감정 키워드 + `affection_delta` + 심야 시간(KST 01~05시 `피곤`) + 시간 경과 자연 감쇠(6시간 반감기, 12시간 경과 시 `평온` 복귀)로 갱신.

### 3.2 말투와 행동의 일관성
- **강점**: `[How to be a great companion]`에 AI 정체성 비노출, 상투어(`"네, 알겠습니다"`) 금지, 문장 길이 제한(1~3문장) 등 챗봇 특화 가드레일이 명문화되어 있고, `clean_chinese_text`로 한자권 모델의 중국어식 문장부호(`，`, `！`, `『』`)를 정제합니다(`ai_service.py:190-200`).
- **일관성 취약점**:
  1. **유저 톤 미러링 vs 캐릭터 말투 충돌**: `prompt_builder.py:124`의 `"Match the user's tone: 반말↔반말, 존댓말↔존댓말"` 규칙이, 사용자가 만든 캐릭터의 고정 말투(예: 무조건 반말 쓰는 캐릭터, 사극체 존댓말 캐릭터)와 직접 충돌합니다.
  2. **모델 전환 시 문체 드리프트**: 폴백 체인에 따라 `solar-pro`, `gpt-oss-120b`, `gemini-2.5-flash`, `llama-3.2` 등이 번갈아 응답할 수 있어, 모델 특유의 한국어 어미/유머/페르소나 유지력 편차가 발생합니다.
  3. **호감도/기분-행동 매핑 부재**: 프롬프트에는 `Affection: 85/100 (💕 깊은 유대)`라는 라벨만 들어갈 뿐, 레벨별·기분별 구체적인 어조/거리감/행동 지침(few-shot 예시 포함)이 없어 LLM의 자의적 해석에 의존합니다.

### 3.3 캐릭터 설정 관리 방식
- **CRUD 및 UI**: `/character create|edit|list|public|current|select|delete` 구현 (`cogs/character.py`).
- **입력 제한 및 정제**: 이름 50자, 소개·성격·말투·세계관 각 500자 제한. `check_character_safety()`와 `sanitize_character_field()`로 탈옥/도배 지시어 및 `[system]` 태그 제거.
- **공개 및 커뮤니티 연동**: `is_public=1` 시 지정 포럼/텍스트 채널에 자동 스레드 게시 및 `PublicCharacterSelectView`("이 캐릭터 선택" 영구 버튼) 재등록.

### 3.4 성격이 대화에 반영되는 과정
- 매 턴 `prompt_builder.build_prompt()`가 DB의 캐릭터 프로필 5개 항목 + `AffectionService.get()` + `MoodService.get()`을 시스템 프롬프트 상단에 문자열로 삽입하고, 생성 파라미터 `temperature`는 잡담일 때 `min(RESPONSE_TEMPERATURE, 0.45)`, 사실 질문일 때 `0.2`로 설정합니다(`ai_service.py:779-783`).
- `conversation_starter.py`의 유휴 말걸기도 `build_prompt()`를 경유하므로 성격과 말투를 공유합니다. 반면 `/summarize`와 `/translate`(`cogs/utility.py`)는 캐릭터 페르소나와 무관한 일반 보조 프롬프트를 사용합니다.

### 3.5 개선이 필요한 부분
- **Fleta 고유의 Core Identity(핵심 자아·가치관·사고방식) 부재**: 현재는 유저가 5칸 폼을 채우는 빈 그릇(역할극 플랫폼) 구조에 가깝습니다. Fleta가 독자적 지능과 Personality를 가지려면, **"Fleta Core Constitution(핵심 자아·성향·원칙·대화 철학)"** 위에 캐릭터 오버레이나 상황별 페르소나를 얹는 이중 구조가 필요합니다.
- **Few-Shot 발화 예시(Dialogue Exemplars) 미지원**: 500자 텍스트 설명만으로는 말버릇·호흡·리액션 리듬이 모델별로 쉽게 무너집니다.
- **감정-장기기억 연동 부재**: 기분(`mood.py`)이 단순 문자열 매칭(`_RUDE_CUES` 등)에만 반응하므로 문맥상의 비꼬기, 서운함 누적, 과거 사건에 대한 감정적 여운을 반영하지 못합니다.

---

## 4. Memory 시스템

### 4.1 현재 기억 저장 방식
SQLite(`database/database.py`) 내 3개 테이블에 분산 저장되며, 모든 키는 `(user_id, character_id)` 쌍 기준입니다(`guild_id` 미구분).
1. **`conversations` 테이블**: 원문 턴 기록 `(id, user_id, character_id, role, content, timestamp)`.
2. **`summaries` 테이블**: `(user_id, character_id)`당 **단일 문자열 1행**(최대 3,000자)으로 덮어쓰기 저장.
3. **`memories` 테이블**: `(id, user_id, character_id, memory, category, created_at)` — `category`는 `explicit`, `profile`, `preference`, `general` 4종. 유저·캐릭터당 `MAX_MEMORY_ITEMS = 100`개 상한(`database.py:353-357`).

### 4.2 대화 기록 관리
- **저장**: 매 턴 종료 시 `user` 메시지(유튜브/웹 링크가 원문에 없으면 `[참조 유튜브/링크: ...]` 태그 추가)와 **출처·경고문이 제거된 순수 `assistant` 응답** 저장(`ai_service.py:855-866`).
- **압축 및 삭제**: `conversations` 건수가 `SUMMARY_TRIGGER_COUNT`(60건) 이상이 되면, 최근 `SUMMARY_KEEP_RECENT`(20건)을 남기고 가장 오래된 최대 12건을 LLM으로 요약한 뒤 `summaries`를 갱신하고 **해당 12건의 원본 대화 행을 `DELETE`로 영구 삭제**합니다(`database.py:320-330`, `ai_service.py:501-543`).
- **프롬프트 로딩**: `prompt_builder.py:40`은 `max(PROMPT_HISTORY_LIMIT, 50)` 즉 최소 50건을 DB에서 읽어온 뒤, 문자 예산(`MAX_CONTEXT_TOTAL_CHARS=12,000`, 외부 자료 시 15,000)에 맞춰 최신 턴부터 역순으로 채웁니다.

### 4.3 장기 기억 구현 여부
- **구현 방식**: SQLite 기반 **부분적 장기 기억(규칙 기반 추출 + SQL 목록 주입)**은 구현되어 있습니다.
  - **명시적 저장**: `/memory add` 명령어 또는 `"기억해: ..."`, `"... 기억해줘"` 패턴(`services/summarizer.py:extract_memory`, 최대 500자).
  - **자동 추출**: `services/memory.py:remember_message`가 300자 이하·비의문문(`?`/`까?`/`니?`/`냐?` 제외) 메시지에 대해 `MEMORY_RULES` 키워드(`"내 이름"`, `"좋아해"`, `"MBTI"`, `"나는 "` 등) 및 문두 `"전 "` 정규식(`_FIRST_PERSON_JEON`) 일치 시 유저 원문 전체를 그대로 저장.
  - **답장 오염 차단**: `_user_text()`로 `[답장한 메시지 - ...]`와 첨부/이모지 메타 줄을 분리해 타인의 발언이 호출자 기억에 들어가는 것을 방지(`ai_service.py:676, 684-688`).
- **명확히 미구현된 영역**: **벡터 임베딩, 의미 기반 검색(Semantic Search/RAG), 지식 그래프(Entity-Relation), 구조화된 사실 스키마(Fact Triple), 에피소드별 기억, 중요도·최신성 기반 망각 곡선**은 존재하지 않습니다.

### 4.4 기억 검색 및 활용 구조 (치명적 병목 발견)
- **검색(Retrieval) 없음**: 사용자 질문과 관련된 기억을 검색하는 로직이 전혀 없습니다.
- **맹목적 최신 25개 슬라이싱 (`prompt_builder.py:79`)**:
  - DB는 `MAX_MEMORY_ITEMS = 100`개까지 저장하지만, `prompt_builder.py:79`는 `memories[:25]`(각 최대 200자)만 자르기 때문에 **26번째~100번째 기억은 `/memory list`에는 보이나 AI 프롬프트에 단 한 번도 전달되지 않는 사각지대**가 됩니다.
- **우선순위 무시 FIFO 삭제 (`database.py:353-357`)**:
  - 101번째 기억이 들어오면 `category = 'explicit'`(사용자가 꼭 기억하라고 지정한 핵심 사실)이라도 `id`가 오래되었다는 이유로 **무조건 삭제**됩니다.

### 4.5 기억이 중복되거나 잘못 저장될 가능성
1. **의미적 중복 및 모순 누적**: `save_memory`와 `remember_message`는 공백 제거 후 소문자 완전 일치(`_normalized(row["memory"]) == cleaned_key`)만 중복으로 봅니다(`memory.py:27-29, 115-118`). 따라서 `"나 커피 좋아해"`와 `"나는 아메리카노 좋아해"`, 혹은 `"나 서울 살아"`와 `"나 부산으로 이사했어"`가 **모순 해결/갱신 없이 동시 저장**됩니다.
2. **잡담의 프로필 오염**: `"나는 "`/`"난 "` 키워드만으로 저장되므로 `"나는 오늘 너무 졸려서 일찍 자려고"` 같은 일회성 잡담도 `category="profile"`로 영구 저장되어 정작 중요한 25개 슬롯을 밀어냅니다.
3. **200자 절단 및 300자 초과 누락**: 긴 자기소개(300자 초과)는 자동 저장에서 통째로 무시되며, 200자 초과 기억은 프롬프트에서 말미가 잘립니다.
4. **길드/채널 미분리**: 동일 유저가 여러 서버에서 다른 컨텍스트로 말한 내용도 하나의 `(user_id, character_id)` 기억 풀에 섞입니다.

---

## 5. Intelligence 시스템

### 5.1 추론 및 계획 기능
- **일반 대화/작업 추론**: 별도의 추론 루프(Chain-of-Thought 플래너, Tree-of-Thought, 자기 반성)가 없습니다. 오히려 `ai_service.py:310`에서 Gemini 2.5의 사고 토큰 지연을 막기 위해 `reasoning_effort = "none"`으로 사고 기능을 끄고 있으며, `MAX_RESPONSE_TOKENS = 700`으로 긴 다단계 추론 출력이 제한되어 있습니다.
- **리서치 특화 계획기 (`services/deep_search.py`)**: 유일하게 **검색 영역**에서는 체계적인 다단계 계획-실행-검토 파이프라인이 구현되어 있습니다.
  - `is_complex_search_query()`로 비교(`vs`, `이랑`, `장단점`), 다중 항목(쉼표/`및`), 원인·분석 질의를 감지.
  - `plan_complex_search()`로 규칙 분해 + LLM JSON 플래너(`sub_queries` 최대 3개, `aspects` 최대 5개) 생성.
  - 1차 병렬 검색(`ThreadPoolExecutor`) → `review_search_results()`(규칙 + LLM 비평가로 커버리지·누락 항목·모순 연도·본문 열람 대상 판단) → 2차 보완 검색 + `fetch_webpage_contexts()` 심층 본문 열람(최대 2개) → `_select_balanced_items()` 균형 출처 조합.

### 5.2 도구 호출 기능
- **네이티브 LLM Tool Calling (Function Calling) 부재**: LLM API 페이로드(`ai_service.py:300-306`)에 `tools` / `tool_choice` 스키마가 전혀 없습니다. LLM이 대화 중 스스로 계산기, 웹 검색, 기억 조회, 알람 생성, 코드 실행 등의 도구를 선택·호출·관찰(Observe)하는 **에이전트 루프가 존재하지 않습니다**.
- **사전/병렬 하드코딩 라우팅만 존재**:
  - 웹 검색: `web_search.needs_search()` 정규식·키워드 휴리스틱이 사전 판단하여 결과를 프롬프트에 정적 주입.
  - 알람: `intents.has_alarm_cue()` 키워드가 있을 때만 별도 `detect_alarm_intent()` LLM 분류기 호출(`ALARM|분|메모|반복` 파이프 파싱).
  - GIF: `gif_service.extract_gif_query()` 정규식 매칭 시 자동 첨부.
  - 유튜브/웹페이지: URL 정규식 추출 후 사전 fetch.
  - 계산기(`/calc`), 번역(`/translate`), 채널 요약(`/summarize`): 사용자가 슬래시 명령어를 수동 호출해야만 동작하며 일반 대화에서 LLM이 연결해 쓰지 못함.

### 5.3 문맥 이해 방식
- **시간 인식**: KST 현재 시각과 최근 10개 발화의 타임스탬프·상대 시간(`[Conversation Timeline]`)을 제공해 `"아까"`, `"어제"` 같은 시간적 맥락을 인식할 수 있습니다.
- **지시어(Deictic) 복원 제한**: `web_search.contextualize_search_query()`와 `ai_service.py:697-709`는 `"이거 검색해줘"`, `"그 영상 뭐야"` 같은 질문 시 답장 원문 또는 최근 6개 `user` 메시지에서 URL이나 비지시어 문장 1개를 역탐색하는 규칙 기반 보정에 의존합니다.
- **멀티유저 채널 맥락 부재**: Discord 서버의 한 채널에서 여러 유저가 대화를 나누더라도, Fleta는 **호출한 유저 1명과 해당 캐릭터의 1:1 DB 기록만** 프롬프트에 넣습니다(`guild_id` 무시, 타 유저 채널 히스토리 미참조). 직접 Reply한 메시지 1개만 `[답장한 메시지]`로 들어갑니다.

### 5.4 오류 감지와 자기 검증
- **잘 구현된 부분 (`services/grounding.py` + `ai_service.py:_verify_answer`)**:
  - 검색·유튜브·웹페이지 근거가 있을 때 답변에서 연도·날짜·단위 수치(`%`, `원`, `달러`, `°C`, `GB` 등)를 정규식으로 추출해 근거 텍스트 내 숫자 집합과 대조합니다.
  - 근거 없는 숫자가 검출되면 `temperature=0.0`으로 `_revise_with_evidence()`를 1회 호출해 수정하고, 재검증 후에도 남으면 경고 주석(`※ 다음 내용은 검색 자료에서 확인되지 않았어요...`)을 덧붙입니다.
  - 검색을 시도했으나 결과가 없을 때도 수치 주장이 포함되면 `_NO_EVIDENCE_NOTE`를 자동 부착합니다.
- **한계**:
  - **숫자 토큰 집합 매칭의 맹점**: 숫자 값만 자료 어딘가에 존재하면 통과되므로, **A 제품의 가격을 B 제품 가격으로 잘못 매칭**하거나 **단위/연도 맥락을 뒤바꾼 오류**를 잡지 못합니다.
  - **비수치 환각 미검출**: 인물명, 사건 내용, 인과관계, 존재하지 않는 추천 작품 등 숫자가 없는 거짓 진술은 검증하지 못합니다.
  - **일반 대화·추론 자가 검증 부재**: 논리 모순, 코드 오류, 캐릭터 말투 이탈, 이전 턴과의 모순에 대한 자기 검증(Self-Critique) 루프가 없습니다.

### 5.5 현재 구조의 한계
- **대화 챗봇 파이프라인의 경직성**: 모든 대화가 `"검색 판단 → 고정 프롬프트 1회 생성 → 숫자 검증"`의 고정 단선 파이프라인으로 흐르기 때문에, **질문 난이도에 따른 동적 사고 깊이 조절**, **도구 연쇄 실행(Multi-hop Tool Use)**, **실패 시 전략 수정(Re-planning)**, **장기 목표/태스크 상태 유지**가 불가능합니다.

---

## 6. Learning 시스템

### 6.1 사용자 피드백 처리 여부
- **미구현 (0%)**:
  - Discord 응답 메시지에 좋아요/싫어요(`👍/👎`), 재생성(`🔄`), 신고, 기억 수정 등 **명시적 피드백 수집 인터랙션(Button/Reaction)이 전혀 없습니다**.
  - 대화 중 사용자가 `"틀렸어"`, `"말투가 왜 그래"`, `"그렇게 길게 말하지 마"`라고 교정해도 이를 암묵적 피드백 신호로 분류·기록해 향후 프롬프트나 정책에 반영하는 메커니즘이 없습니다(오직 `_summarize_conversation` 프롬프트에 `"user correction을 우선하라"`는 일회성 텍스트 지시만 존재).

### 6.2 경험을 통한 행동 개선 가능성
- **미구현**:
  - 현재의 `affection`과 `mood`는 감정 수치 상태 변화일 뿐, **유저별 선호 스타일(답변 길이, 설명 깊이, 유머 빈도, 선호 포맷)이나 과거 실패 경험(Procedural Memory / Reflection)을 축적해 AI의 추론·응답 전략을 개선하는 구조가 없습니다**.

### 6.3 학습 데이터 관리 방식
- **학습 관점에서의 치명적 데이터 손실 구조**:
  - `database/database.py:320-330`의 `commit_summary_batch()`가 대화가 60건 이상 쌓여 요약이 실행될 때마다 **과거 `conversations` 행을 `DELETE`로 영구 삭제**합니다.
  - `/clear` 및 `/character delete` 역시 원문 대화를 영구 삭제합니다.
  - 모델명, 프로바이더명, 프롬프트 버전, 레이턴시, 검색 사용 여부, 근거 검증 통과 여부, 사용자 반응 등 **상호작용 텔레메트리 로그 테이블이 DB에 아예 존재하지 않습니다**.

### 6.4 향후 파인튜닝 가능성
- **현 상태로는 즉시 불가 (사전 데이터 파이프라인 구축 필수)**:
  - 현재 `bot.db`에 저장되는 데이터는 `(user_id, character_id, role, content, timestamp)`만 남고(그마저도 60턴마다 삭제됨), 어떤 시스템 프롬프트/모델/검색 컨텍스트에서 생성되었는지, 사용자 만족도가 어땠는지 기록되지 않아 **지도 미세조정(SFT)이나 선호 학습(DPO/ORPO) 데이터셋으로 정제하기 어렵습니다**.
  - 단, `conversations` 삭제를 중단(아카이빙 전환)하고 추론 메타데이터·피드백 테이블을 추가하면, 추후 **Qwen / Llama / EXAONE / Solar 등 오픈소스 한국어 모델의 QLoRA 파인튜닝(Fleta 독자 모델화)**으로 직결할 수 있는 데이터 파이프라인 기반이 완성됩니다.

---

## 7. 안정성과 보안

### 7.1 오류 처리
- **강점**: `AIServiceError`, `AIRateLimitError`, `AIConfigError(provider_wide=...)` 예외 계층을 통해 키 누락/인증 실패(401/402/403 → 프로바이더 10분 쿨다운), 레이트리밋(429/413/503 → 키 단위 60초 쿨다운), 모델 폐기/타임아웃(해당 모델만 10분 쿨다운)을 정교하게 격리합니다. 검색·유튜브 실패 시에도 봇이 죽지 않고 `"확인 불가"` 지침으로 우아하게 폴백합니다.
- **보완 필요**: `services/mood.py:154`, `services/ai_service.py:710`, `bot.py:125` 등 여러 곳에 로깅 없는 `except Exception: pass`가 있어 DB 잠금이나 파싱 예외가 조용히 묻힐 수 있습니다.

### 7.2 비동기 처리
- **잘 된 부분**: `ai_service.py`가 `build_prompt`, `_request_generation`, `deep_search`, `fetch_youtube_contexts`, `fetch_webpage_contexts`, `apply_delta`, `MoodService.update_from_interaction`, `_save_turn` 등을 `asyncio.to_thread()`로 워커 스레드에 위임하며, `_STATE_LOCK`, `_CACHE_LOCK`, `_cooldown_lock` 등으로 공유 인메모리 상태를 보호합니다.
- **동기 블로킹 및 리소스 누수 잔존**:
  1. `cogs/alarms.py:160-173`의 `_fire_due_alarms()`(20초 주기 루프)가 `db.get_due_alarms`, `db.reschedule_alarm`, `db.delete_alarm`을 `to_thread` 없이 이벤트 루프 스레드에서 **직접 동기 호출**합니다.
  2. `cogs/events.py`(line 222, 266, 389, 396, 409), `cogs/character.py`, `cogs/ai.py`, `cogs/admin.py`, `services/conversation_starter.py`도 DB 조회/쓰기를 이벤트 루프에서 직접 호출합니다.
  3. `bot.py:125`의 `db.close_thread_connection()`은 메인 스레드 연결만 닫을 뿐, `asyncio.to_thread` 워커 스레드에 생성된 `threading.local()` SQLite 연결은 종료 시 닫히지 않습니다.

### 7.3 API 키와 환경변수 관리
- **현재 코드 보안 상태**: `.env.example`로 템플릿을 분리하고 `.gitignore`에 `.env`와 `*.db*`를 등록해 현재 워킹 트리에는 하드코딩된 비밀값이 없습니다(`KLIPY_API_KEY`도 `os.getenv`로 읽음).
- **확인된 보안 이력 주의사항**:
  - 최근 커밋 로그(`b9d3e22`: *"fix: remove hardcoded KLIPY_API_KEY secret from config and gif service"*) 기록상, 직전까지 소스 코드 내 하드코딩된 API 키가 존재했다가 제거되었습니다. 공개 저장소 특성상 **Git 커밋 히스토리에 과거 키가 남아 있을 가능성이 높으므로** 해당 키의 폐기/재발급(rotation) 및 필요 시 히스토리 정리가 필요합니다(본 감사에서는 보안 규칙에 따라 해당 커밋 diff를 열람·출력하지 않았습니다).
- **기능별 방어선 평가**:
  - **멘션/스팸/탈옥 방어 (`utils/helpers.py`)**: `sanitize_mentions` (`@` 뒤 ZWSP 삽입), `AllowedMentions` 제한, `filter_spam_response` (연속 숫자/반복줄/1800자 제한), `check_prompt_safety` / `check_character_safety` 정규식 필터가 탄탄함. 단, 정규식 기반이므로 우회 표현(띄어쓰기 변형, 우회 지시, 외부 웹페이지 내 간접 프롬프트 인젝션)을 100% 막지는 못함.
  - **SSRF 방어 (`services/web_search.py:485-525, 1326-1333`)**: 사설/루프백 IP 차단, DNS 조회 결과 모든 IP의 `is_global` 검사, 리다이렉트 4단계마다 재검증을 수행함. 단, 검증 시점의 DNS 조회(`socket.getaddrinfo`)와 실제 `httpx.get()` 요청 시점의 DNS 조회가 분리되어 있어 이론상 **DNS Rebinding(TOCTOU) 공격 여지**가 남아 있음.
  - **수식/XML 안전성**: `/calc`는 `ast` 화이트리스트 파서(`safe_eval_math`)로 RCE/DoS를 차단하고, YouTube/Google News XML 파서는 `<!DOCTYPE`/`<!ENTITY` 차단으로 XXE를 방어함.
  - **치명적 프라이버시/테넌트 격리 취약점 (`cogs/admin.py:57`, `cogs/events.py:172, 416`)**:
    - `chat_log_channel_id`가 서버(`guild_id`)별 키가 아니라 **전역 단일 키(`settings` 테이블)**로 저장되며, `Events._send_chat_log()`는 DM(`message.guild is None`)을 포함한 모든 대화의 질문·응답을 이 단일 채널로 전송합니다. 봇이 2개 이상의 서버에서 동작하거나 유저가 DM으로 비밀 대화를 나눌 경우 **타 서버 관리자 채널로 대화 내용이 유출**됩니다. (`public_character_channel_id` 역시 전역 단일 키).
  - **재시작 권한 범위 (`cogs/admin.py:148`)**: `.env`에 `DISCORD_GUILD_ID`가 비어 있거나 `0`이면, 봇이 참여한 **다른 서버의 관리자**도 `/봇재시작`으로 전체 봇 프로세스를 재시작할 수 있습니다.

### 7.4 데이터 저장 안정성
- **구현**: SQLite `WAL` 모드, `busy_timeout=5000`, `delete_character`/`commit_summary_batch`/`add_memory` 트랜잭션(`with self.conn:`), 3개 복합 인덱스(`idx_conversations_user_char`, `idx_memories_user_char`, `idx_alarms_fire_at`) 적용.
- **취약점**:
  1. **백업·복구 부재**: 단일 로컬 파일(`database/bot.db`)에 모든 영속 데이터가 집중되어 있으나, 주기적 백업(`sqlite3.Connection.backup`)이나 외부 스냅샷 전략이 없음.
  2. **인메모리 상태 휘발**: 프로바이더/모델 쿨다운, `web_search` 캐시, `youtube_service` 캐시, `AffectionService` 3초 쿨다운, `Events.active_conversations` / `idle_starter_sent`가 모두 메모리에만 있어 `/봇재시작` 시 초기화됨.
  3. **모듈 임포트 부작용**: `database/database.py:412`의 전역 인스턴스 생성(`db = Database()`)으로 단순 테스트 import 시에도 실제 경로에 `bot.db`가 생성됨(테스트에서 `DATABASE_PATH`를 패치하기 전에 이미 기본 DB 파일이 생성되는 현상 확인).
  4. **스키마 버전 관리 부재**: `PRAGMA user_version` 없이 컬럼 존재 여부만 검사하는 단순 마이그레이션(`_migrate_schema`).

### 7.5 테스트 및 유지보수 상태
- **테스트 자산**: `tests/`에 11개 파일(총 2,113줄)의 잘 구성된 단위/회귀 테스트가 있으며(Stage 1 수정, Stage 2~4 통합, 웹 검색, 딥서치, 유튜브, 어드민 재시작, 하이브리드 명령어, 하드닝 감사 등), GitHub Actions CI(`.github/workflows/python-checks.yml`)가 `compileall`과 `unittest`를 자동 실행하도록 구성되어 있습니다.
- **현 실행 환경 검증 결과**:
  - `python3 -m compileall -q .` → **성공 (문법 오류 없음)**.
  - `python3 -m unittest discover -s tests -v` → **현 VM Python 환경에 `discord.py`, `httpx`, `python-dotenv` 미설치로 11개 테스트 모듈 모두 `ModuleNotFoundError` 실패** (코드 결함이 아닌 실행 환경 패키지 미설치 상태이며, 실제 CI/테스트 런너 결과는 현 시점에서 재실행 검증 필요).
- **유지보수 부채**:
  - `Fleta bot/` 미러 디렉터리 40개 파일 이중 관리 (CI `cmp`는 6개 파일만 검사해 나머지 34개 파일의 드리프트 위험).
  - 미사용 코드/변수 잔존 (`services/document_classifier.py`, `prompt_builder.py`의 `MAX_HISTORY_MESSAGES`, `max(PROMPT_HISTORY_LIMIT, 50)` 하드코딩, `_provider_keys` 대 `os.getenv` 1번 키만 체크하는 조건문).

---

# Part 2. 종합 평가 및 Fleta Intelligence 발전 계획

## A. 현재 Fleta의 기술적 수준과 상태

현재의 Fleta는 **"잘 엔지니어링된 무료-우선 멀티 프로바이더 Discord 캐릭터 챗봇 + 준에이전트형 검색·미디어 파이프라인"** 단계에 있습니다.

- **단순 챗봇을 넘어선 수준**:
  - 초기 LLM 래퍼 수준을 크게 벗어나, 다중 무료 AI 프로바이더 자동 폴백/키 로테이션, 2단계 심층 검색(`deep_search`), 수치 기반 환각 검증(`grounding.py`), 유튜브 자막·썸네일 이해, SQLite 기반 기분/호감도/기억/알람 관리까지 실제 24/7 서비스에 가까운 완성도를 갖췄습니다.
- **범용 자율 AI 시스템 대비 현재 위치**:
  - ChatGPT 수준의 **범용 지능·자율성·학습 관점에서는 아직 초기(Level 1.5 ~ 2 수준)**입니다.
  - LLM이 스스로 도구를 고르고 실행하는 **Tool Calling / ReAct 코어가 없고**, 장기 기억은 **최신 25개 단순 문자열 주입**에 머물러 있으며, **피드백 수집·경험 축적·자기 개선(Learning) 루프는 0%**입니다. 또한 Fleta 자체의 고유한 정체성(자아/세계관/사고방식)보다 유저가 만드는 캐릭터 프로필에 의존하는 구조입니다.

---

## B. 이미 잘 구현된 기능

1. **무료 우선 멀티 프로바이더 AI 라우팅 및 장애 격리 (`services/ai_service.py`)**:
   - 7개 무료/로컬 프로바이더 우선 + 유료 OpenAI 후순위 배치, 다중 API 키 순환, 프로바이더·키·모델 단위 분리 쿨다운, `threading.Lock` 기반 동시성 안전성.
2. **API 키 없이도 동작하는 하이브리드 검색 및 2단계 심층 리서치 (`web_search.py`, `deep_search.py`, `grounding.py`)**:
   - Open-Meteo(다중 도시 날씨), `open.er-api.com`(다중 통화 환산), Google News RSS, 한·영 Wikipedia, DuckDuckGo IA 조합 + 질문 분해·결과 검토·웹페이지 본문 열람·수치 근거 교정까지 무료로 완비.
3. **무료 YouTube 영상 및 웹페이지 본문 이해 (`youtube_service.py`, `web_search.py`)**:
   - Innertube/watch/oEmbed/자막 파싱 + 자막 부재 시 썸네일 비전 폴백, 답장·후속 질문 연동, SSRF/XXE 방어.
4. **추가 LLM 비용 없는 기분(Mood) 및 하이브리드 호감도 시스템 (`mood.py`, `affection.py`, `status_card.py`)**:
   - 6시간 반감기 자연 감쇠, KST 일일 첫 인사 판정, Discord Components V2 카드 UI.
5. **실서비스 지향 보안·유틸리티·테스트 (`helpers.py`, `utility.py`, `alarms.py`, `tests/`)**:
   - 멘션 테러 차단, AST 안전 계산기, SQLite WAL + 트랜잭션, 11개 회귀 테스트 모듈 및 자동완성 UX.

---

## C. 부족하거나 존재하지 않는 기능

| 영역 | 부재/미구현 기능 (코드 근거 기준 확인) |
|---|---|
| **추론 & 에이전트 코어** | LLM Function/Tool Calling 루프(ReAct), 작업 분해·실행 플래너(Planner-Executor), 난이도별 추론 깊이 동적 조절(Reasoning Budget), 코드 실행/파일 분석 샌드박스 |
| **기억 시스템** | 의미/키워드 기반 기억 검색(Vector + FTS5 RAG), 구조화된 사실 추출(`(주체, 속성, 값)`), 모순/업데이트 해결(Fact Superseding), 에피소드·절차 기억, 중요도 기반 망각 정책 |
| **Personality 시스템** | Fleta 자체 공식 기본 캐릭터/자아 헌법(Core Identity), 발화 예시(Few-shot), 호감도/기분별 구체적 행동·어조 정책, 모델 변경에도 흔들리지 않는 스타일 유지기 |
| **학습 & 평가** | 사용자 피드백 수집 UI(`👍/👎/🔄`), 교정/선호 기반 행동 적응(Adaptive Preference), 원문 대화 아카이빙, 상호작용 텔레메트리, 자동 품질 평가(Eval) 파이프라인 |
| **문맥 & 멀티모달 확장** | 다중 유저 채널 대화 문맥 이해, 음성 채널(STT/TTS), PDF/문서 첨부 파일 파싱(현재 `document_classifier.py`만 고아 상태로 존재) |
| **인프라/운영** | 응답 스트리밍(Message Edit Streaming), 비동기 HTTP/DB 완전 전환, 서버(Guild)별 로그·설정 격리, 자동 백업 |

---

## D. 기술적 문제와 개선 필요 사항

1. **프라이버시/테넌트 격리 버그 (`cogs/events.py:172`, `cogs/admin.py:57`)**: `chat_log_channel_id`가 길드별이 아닌 전역 키로 저장되어 DM·타 서버 대화가 다른 서버의 로그 채널로 전송될 수 있습니다. (`public_character_channel_id`도 동일).
2. **장기 기억의 구조적 병목 (`prompt_builder.py:79`, `database.py:353-357`)**: DB에 100개를 저장해도 프롬프트에는 최신 25개만 맹목 주입되어 26~100번 기억이 사실상 죽은 데이터이며, FIFO 100개 상한이 `explicit` 핵심 기억까지 지워버립니다.
3. **학습 원천 데이터 영구 삭제 (`database.py:320-330`)**: 60턴 요약 시마다 `conversations` 테이블의 원본 대화를 `DELETE`하여 향후 SFT/DPO 파인튜닝 및 회귀 분석용 데이터가 소실됩니다.
4. **이중 미러 디렉터리 유지보수 부채 (`Fleta bot/`)**: 40개 파일을 수동 복제 유지 중이나 CI는 6개 파일만 검사하므로 코드 불일치·배포 혼선 위험이 높습니다.
5. **응답 지연 및 이벤트 루프 잔존 블로킹**: 응답 전 동기 요약(`_summarize_conversation`), 최악 5~6회 직렬 LLM 호출, `youtube_service`/`gif_service`의 비풀링 HTTP 클라이언트, `alarms.py`/`events.py` 등의 동기 SQLite 직접 호출, 워커 스레드 SQLite 커넥션 미정리.
6. **과거 하드코딩 키의 Git 히스토리 잔존 가능성**: 커밋 `b9d3e22`로 코드에서는 제거되었으나 공개 저장소 과거 커밋에 키가 남아 있을 수 있으므로 키 로테이션이 필수입니다.
7. **데드 코드 및 설정 불일치**: 미사용 `services/document_classifier.py`, 미사용 `MAX_HISTORY_MESSAGES`, `max(PROMPT_HISTORY_LIMIT, 50)` 하드코딩, `config.py`(`upstage`)와 `.env.example`(`groq`) 기본 프로바이더 불일치, `KEY2` 단독 설정 시 프로바이더 누락 버그(`ai_service.py:379`).

---

## E. 기존 기능을 유지하면서 발전시키는 방법

기존 Discord 사용자 경험과 무료 운영 구조를 깨뜨리지 않으려면 **Strangler Fig(교살자 무화과) 패턴 + 어댑터/피처 플래그 전환**을 사용해야 합니다.

1. **Discord Cog 계층은 얇은 어댑터로 유지 (`cogs/*`)**:
   - 기존 `/character`, `/memory`, `/alarm`, `/search`, `/status` 등 슬래시 명령어와 멘션/답장 인터페이스를 그대로 유지합니다.
   - 대신 `cogs/events.py`가 `ai_service.generate_response()`라는 단일 모놀리식 함수만 부르는 대신, 단계적으로 **새 `FletaCore` 오케스트레이터 인터페이스**를 피처 플래그(`FLETA_CORE_V2=true/false`)로 호출하게 전환합니다. 문제 발생 시 환경변수 1줄로 즉시 기존 파이프라인으로 롤백 가능합니다.
2. **기존 도구를 버리지 않고 `Tool`로 래핑**:
   - 이미 완성도 높은 `web_search`, `deep_search`, `youtube_service`, `safe_eval_math`, `alarms`, `memory`, `gif_service` 코드를 폐기하지 말고, **표준화된 Tool 인터페이스(`name`, `description`, `json_schema`, `execute`)**로 감싸 LLM Tool Calling에서 호출하게 합니다. 기존 `/search`, `/calc`, `/alarm` 슬래시 명령어도 동일한 도구 함수를 공유합니다.
3. **무중단 가산형(Additive) SQLite 마이그레이션**:
   - `PRAGMA user_version`을 도입하고, 기존 9개 테이블 스키마는 삭제/변경하지 않고 **신규 테이블 추가(`memory_facts`, `memory_embeddings`, `episodic_logs`, `feedback_events`, `interaction_traces`, `user_preferences`, `agent_tasks`)** 및 컬럼 추가(`conversations.archived`, `settings`의 guild-scoped 키 폴백 지원) 방식으로 기존 `bot.db` 데이터를 100% 보존합니다.
4. **원문 보존형 요약(Non-Destructive Archiving)**:
   - `conversations`에 `is_summarized INTEGER DEFAULT 0` 컬럼을 추가해 `DELETE` 대신 마킹만 하고, 프롬프트 로딩 시 `WHERE is_summarized = 0`만 조회하면 기존 요약 동작을 그대로 유지하면서도 원문 대화 자산을 영구 보존할 수 있습니다.

---

## F. Fleta Intelligence의 권장 전체 아키텍처

장기적으로 Discord를 넘어 독립 실행 가능한 AI 시스템(**Fleta Core**)으로 진화하기 위해, **인터페이스(Discord)** 와 **지능 코어(Fleta Engine)** 를 완전히 분리하는 6계층 아키텍처를 권장합니다.

```mermaid
flowchart TB
    subgraph Interface["1. Channel & Interface Layer (어댑터 분리)"]
        Discord["Discord Adapter (cogs/*, ui/*)"]
        FutureUI["Future Web / CLI / API Adapter"]
    end

    subgraph Guard["2. Safety & Context Normalization"]
        InGuard["Input Guard & Identity/Guild Resolver"]
        OutGuard["Grounding Critic & Output Sanitizer"]
    end

    subgraph Core["3. Fleta Core Orchestrator (인지·추론 엔진)"]
        Router["Intent & Complexity Router (Fast vs Deep)"]
        Planner["ReAct / Task Planner & Working Memory"]
        Tools["Tool Registry (Search, DeepSearch, YouTube, Calc, Alarm, Memory)"]
    end

    subgraph Persona["4. Personality & Affective Engine"]
        CoreID["Fleta Core Constitution + Few-Shot Voice"]
        CharOverlay["Dynamic Character Overlay (characters DB)"]
        StateEng["Affection & Mood State Engine"]
    end

    subgraph Mem["5. 4-Tier Hybrid Memory Layer (SQLite)"]
        WM["Working Memory (세션/태스크 상태)"]
        Episodic["Episodic Archive (비파괴 대화 로그 + 요약)"]
        Semantic["Semantic Memory (구조화 Fact + FTS5 + Vector)"]
        Proc["Procedural Memory (학습된 유저별 선호/규칙)"]
    end

    subgraph Gateway["6. Model Gateway & Learning Loop"]
        RouterLLM["Async Model Gateway (Tool-Calling / Reasoning / Fast Tier)"]
        Telemetry["Interaction Traces & Discord Feedback (👍/👎/🔄)"]
        EvalFT["Offline Eval Suite & SFT/DPO Dataset Exporter"]
    end

    Discord --> InGuard
    FutureUI --> InGuard
    InGuard --> Router
    Router --> Planner
    Planner <--> Tools
    Planner <--> Mem
    Planner <--> Persona
    Planner --> RouterLLM
    RouterLLM --> OutGuard
    OutGuard --> Discord
    OutGuard --> Telemetry
    Telemetry --> Proc
    Telemetry --> EvalFT
```

### 계층별 핵심 설계 원칙
1. **이원화 추론 경로 (Dual-Path Routing)**:
   - **Fast Path (일상 잡담/감정 교류)**: 1회의 경량·고속 모델 호출 + 스트리밍 + 최소 기억/기분 반영으로 1초 내외 초고속 응답.
   - **Deep / Agent Path (정보 검색, 계산, 계획, 멀티스텝 요청)**: Tool-Calling + ReAct 루프(최대 N스텝 제한) + 필요 시 `reasoning_effort` 상향 + 의미론적 자기 검증 수행.
2. **역할 기반 모델 계층화 (Tiered Model Routing)**:
   - 현재처럼 모든 모델에 무작위 라운드로빈하지 않고, **페르소나 메인 발화용(한국어 문체 우수 모델)** / **도구 호출·계획·추론용(Tool-Use 정확도 우수 모델)** / **경량 백그라운드용(사실 추출·요약·감정 평가)**으로 모델 풀을 역할별 분리.
3. **4계층 하이브리드 기억**:
   - SQLite 단일 DB 파일 안에서 **FTS5(한국어/키워드 검색) + 경량 벡터 유사도(임베딩 BLOB) + 구조화 Fact 테이블(충돌 시 최신 사실이 구 사실을 `superseded_by`로 대체)**을 결합해 Top-K 관련 기억만 프롬프트에 동적 주입.

---

## G. 단계별 개발 로드맵 (운영 환경 `Fleta bot/main.py` · `512MB RAM` 반영)

### Phase 0: 기반 안정화 및 512MB 메모리·보안 정비 (1~2주)
- **운영 경로 안전 정비**: 실제 서버가 `Fleta bot/main.py`와 `Fleta bot/database/bot.db`를 사용하므로, 당장 `Fleta bot/` 삭제 대신 **CI `cmp` 검사를 40개 전 파일로 확대**해 코드 불일치를 원천 차단(장기적으로 호스팅 패널 시작 파일 변경 가능 시점에 `bot.db` 이관과 함께 단일화).
- **512MB RAM OOM 방어**:
  - `bot.py:29`의 `discord.Intents.all()`에서 불필요한 `presences`·대규모 `members` 상주 캐시를 제거(`Intents.default()` + `message_content=True`, `max_messages=200`, `MemberCacheFlags.none()`).
  - `web_search.py:1329`의 대용량 HTML 전체 버퍼링(`_http_get` 후 슬라이싱)을 `stream("GET")` 기반 250KB 조기 중단으로 교체하고, `youtube_service.py` 인메모리 `_CACHE` 저장 전 자막 길이 상한(예: 16,000자) 적용.
- **프라이버시·비동기·데이터 보존**:
  - `chat_log_channel_id` / `public_character_channel_id` 길드별 키 분리 및 DM 로그 유출 차단.
  - `conversations` 하드 삭제 제거(`is_summarized` 비파괴 아카이빙), `_summarize_conversation`의 **응답 후 백그라운드 비동기 실행** 이동.
  - `alarms.py`/`events.py` DB 호출의 `to_thread` 오프로드, `httpx.AsyncClient` 전환, 미사용 `document_classifier.py` 정리, 과거 노출 키 로테이션.

### Phase 1: 저메모리 하이브리드 장기 기억 & Fleta Core Personality 확립 (2~4주)
- **512MB 최적화 기억 시스템 개편**:
  - *제약*: 512MB RAM 컨테이너 내부에 `fastembed`/`PyTorch`/`ONNX` 로컬 임베딩 모델을 올리면 OOM 위험이 크므로 **프로세스 내 로컬 임베딩은 배제**합니다.
  - 대신 Python 표준 `sqlite3` 내장 **SQLite FTS5**(추가 RAM 점유 극소) + 구조화 Fact 테이블(`importance`, `superseded_by`, `last_accessed_at`)을 1차 검색 엔진으로 구축하고, 필요 시 **무료 외부 임베딩 API(Gemini Embedding 무료 티어)**로 768차원 float16 벡터(`~1.5KB/건`)만 SQLite BLOB에 저장해 경량 코사인 재정렬을 수행합니다.
  - 백그라운드 비동기 추출기로 대화에서 원자적 사실을 뽑아 모순 사실(이사·취향 변경)을 자동 갱신하고, `prompt_builder.py`의 `memories[:25]` 고정 슬라이싱을 **관련도+중요도+최신성 Top-K(12~15개)** 검색으로 교체합니다.
- **Personality 시스템 고도화**:
  - Fleta 기본 공식 캐릭터 자동 시드 및 **"Fleta Core Constitution"**(사고방식, 유머, 호기심, 가치관) 정립.
  - 캐릭터별 `dialogue_examples`(말투 예시 2~3쌍) 필드 및 `honorific_policy`(`auto`/`banmal`/`jondaetmal`) 분리로 유저 톤 미러링과 캐릭터 말투 충돌 해결.
  - 호감도 레벨(Lv.1~6) × 기분(7종)별 구체적 어조·행동 가이드를 프롬프트에 매핑.

### Phase 2: 범용 추론 및 Tool-Calling 에이전트 코어 구축 (3~5주)
- **네이티브 Tool Calling / ReAct 루프 도입**:
  - Groq/Gemini/OpenAI-compatible `tools` JSON 스키마 기반 실행 엔진 구축 (`max_steps=4~5`, 타임아웃·루프 가드).
  - 기존 서비스(`web_search`, `deep_search`, `youtube_service`, `fetch_webpage`, `safe_eval_math`, `alarms`, `gif_service`, `memory_search`, `memory_save`)를 Tool로 등록해 LLM이 일반 대화 중에도 동적으로 호출·조합.
- **동적 추론 및 시맨틱 검증**:
  - 질의 유형에 따라 `reasoning_effort` 및 `max_tokens`(예: 잡담 500 vs 분석/설명 1,500+) 동적 제어, Discord 메시지 편집 기반 의사 스트리밍(또는 청크 분할 전송) 지원.
  - `grounding.py`의 숫자 매칭에 더해, **팩트 체크 전용 경량 의미 검증(엔티티·관계 대조)** 추가.
  - 채널 단기 공용 맥락(최근 N분 내 같은 채널 타 유저 발화 요약) 선택적 반영 옵션 추가.

### Phase 3: 피드백·학습(Learning) 및 오프라인 평가 파이프라인 (3~4주)
- **피드백 수집 UI & 트레이싱**:
  - `interaction_traces` 테이블(프롬프트 해시, 사용 프로바이더/모델, 선택된 기억 ID, 호출된 도구, 응답 시간, 토큰 추정치) 기록.
  - 필요 시(복잡 답변/도움말/온디맨드) `👍 좋았어`, `👎 아쉬워`, `🔄 다시 답변` Discord 버튼 및 `/feedback` 제공; 대화 내 교정 발화 자동 태깅.
- **경험 기반 행동 적응 (Procedural Memory)**:
  - 누적 피드백 및 교정 패턴으로부터 유저별/전역 선호 프로필(`user_preferences`: `"간결한 답변 선호"`, `"이모지 적게"`, `"직설적 설명 선호"`)을 주기적 리플렉션(Reflection)으로 갱신해 프롬프트에 반영.
- **평가 & 데이터셋 파이프라인**:
  - 한국어 페르소나 일관성·기억 회상·사실 근거성·도구 정확도를 측정하는 50~100개 골든 테스트셋(LLM-as-a-Judge + 규칙 기반) 구축.
  - 축적된 `(context, chosen_response, rejected_response)` 쌍을 SFT/DPO 학습용 JSONL로 내보내는 스크립트 구축.

### Phase 4: 자율 작업 실행 & 독자적 AI 아키텍처 독립 (장기, 6주+)
- **자율 작업(Autonomous Task) 및 스케줄러 고도화**:
  - 기존 20초 알람 루프를 **범용 비동기 작업 스케줄러**로 확장(예: `"매일 아침 8시에 AI 뉴스 요약해서 DM 보내줘"`, `"내가 관심 있는 게임 패치노트 뜨면 알려줘"` — 백그라운드 에이전트 실행).
  - 복합 목표를 하위 스텝으로 쪼개 진행 상태를 SQLite에 저장·재개하는 체크포인트 실행기.
- **독립 AI 아키텍처 전환**:
  - `Fleta Core`를 FastAPI/WebSocket 또는 모듈형 서비스 프로세스로 분리해 Discord 외 웹 UI, 모바일, REST API에서도 동일 기억·성격·도구를 공유.
  - Phase 3에서 축적된 대화/선호 데이터를 활용해 오픈소스 한국어 모델(Qwen/EXAONE/Llama 등) QLoRA 파인튜닝 및 외부/별도 GPU 호스트 기반 자체 추론(Ollama/vLLM) 비중 확대. *(512MB 현 호스팅 내부에서는 직접 모델 서빙 불가)*

---

## H. 각 단계의 난이도와 예상 비용

> **전제 및 불확실성**: 운영 환경은 **`Fleta bot/main.py` / `512MB RAM`**으로 확인되었으나, 실제 일간 활성 사용자(DAU) 및 일일 트래픽 규모는 미확인이므로 **불확실**합니다. 아래 비용은 **소·중규모 Discord 커뮤니티(일 100~2,000턴 수준) 기준**의 현실적 추정치이며, 트래픽 증가 시 무료 API 일일 할당량(RPD/RPM) 초과 및 512MB RAM 여유분 감소가 선행 리스크가 됩니다.

| 단계 | 기술 난이도 | 예상 개발 기간 (1인 기준) | 추가 월간 API/인프라 비용 | 현 512MB RAM 호환성 | 핵심 리스크 |
|---|---|---|---|---|---|
| **Phase 0** (안정화·보안·메모리 최적화) | 하~중 (★★☆☆☆) | 1~2주 | **\$0** (기존 무료 인프라 그대로) | **매우 적합** (`Intents`/HTTP 스트리밍 정리 시 오히려 RAM 절감) | `Fleta bot/` 배포·DB 경로 유지 주의 |
| **Phase 1** (FTS5·외부 임베딩 기억·성격) | 중 (★★★☆☆) | 2~4주 | **\$0** (SQLite FTS5 + Gemini 무료 임베딩 API) | **적합** (로컬 ML 모델 미탑재 원칙 준수 시 RAM 증가 미미) | 무료 LLM/임베딩 API RPM 한도 관리 필요 |
| **Phase 2** (Tool Calling·추론 코어) | 중상 (★★★★☆) | 3~5주 | **\$0** (Groq/Gemini 무료 티어 Tool Calling 활용) | **적합** (상태 경량 유지) | 무료 모델 간 Tool Calling JSON 안정성 편차 |
| **Phase 3** (학습·피드백·Eval) | 상 (★★★★☆) | 3~4주 | **\$0** (SQLite 저장 + Colab/Kaggle 무료 GPU로 시범 파인튜닝) | **주의** (디스크/아카이브 증가분 주기적 정리 및 JSONL 외부 내보내기 권장) | 리워드 해킹(아부 편향), PII 마스킹 필요 |
| **Phase 4** (자율 작업·독립 AI) | 최상 (★★★★★) | 6주+ | **\$0 ~ 유동적** (외부 무료 API 유지 시 \$0; 자체 API/GPU 분리 시 별도 서버비 발생) | **호스팅 증설 필요** (독립 API/자체 모델 서빙은 512MB 초과) | 백그라운드 자율 루프의 레이트리밋·메모리 고갈 방어 |

---

## I. 무료로 활용 가능한 기술과 서비스

유료 API나 유료 클라우드 벡터 DB를 도입하지 않고 **512MB RAM 호스팅 제약 안에서** 현재 Fleta에 바로 결합 가능한 무료 기술 스택입니다.

| 분야 | 무료 기술 / 서비스 | 512MB RAM 적용 방식 및 장점 |
|---|---|---|
| **하이브리드 검색 DB** | **SQLite FTS5** (Python 표준 `sqlite3` 내장) + 순수 Python/경량 float16 코사인 유사도 | 별도 Vector DB·대용량 ML 라이브러리 없이 기존 `Fleta bot/database/bot.db` 단일 파일로 키워드+의미 검색 구현 (`PRAGMA cache_size` 제한으로 RAM 절약). |
| **무료 임베딩(Embedding)** | ① **Google Gemini Embedding API** 무료 티어 ② **원격 Ollama 임베딩** *(외부 서버 보유 시)* | **512MB 컨테이너 내부 로컬 ONNX/`fastembed`는 OOM 위험으로 제외**하고, 원격 무료 API로 벡터를 받아 SQLite BLOB에 저장해 RAM 부담 최소화. |
| **Tool-Calling 지원 무료 LLM** | **Groq** (무료 티어, 고속 Tool Calling), **Google AI Studio (Gemini 2.5 Flash)** 무료 티어 (Structured Outputs/Function Calling 강력), **OpenRouter `:free`**, **NVIDIA NIM** | 이미 `config.py`에 연결된 무료 프로바이더를 역할별(페르소나용 / Tool·추론용 / 백그라운드용)로 분리 지정하면 추가 비용 \$0. |
| **비동기 I/O & 메모리 절감** | **`httpx.AsyncClient`** (현재 `requirements.txt` 포함), `stream("GET")` 바이트 상한, `discord.Intents.default()` | 패키지 추가 없이 대용량 웹페이지·유튜브 자막·Discord 멤버 캐시로 인한 512MB OOM 위험을 직접 차단. |
| **실시간 정보·지식 도구** | 현행 유지: **Open-Meteo**, **open.er-api.com**, **Google News RSS**, **Wikipedia API**, **DuckDuckGo IA**, **YouTube Innertube/oEmbed** | 이미 검증된 무키(Keyless) 무료 엔진으로 추가 비용 없음. |
| **자체 모델 파인튜닝 (Phase 3~4)** | **Google Colab** 무료 T4 GPU / **Kaggle Notebooks** (주 30시간 무료 GPU) + **`Unsloth`** + **`TRL` (QLoRA)** + **Hugging Face Hub** | 학습 연산은 무료 클라우드 GPU에서 오프라인 수행하고, 호스팅 서버는 경량 추론 클라이언트 역할만 담당. |
| **코드 품질 & CI** | **GitHub Actions** (현재 사용 중), **`ruff`**, Python `unittest` | 무료 CI로 40개 전 파일 `Fleta bot/` 동기화 검증 및 자동 회귀 테스트 실행. |

---

## J. 가장 먼저 구현해야 할 기능 5가지

확인된 운영 환경(`Fleta bot/main.py`, `512MB RAM`)과 코드 결함을 기준으로 선정한 최우선 5가지 작업입니다.

### 1. 보안·512MB 메모리·운영 경로 긴급 하드닝 (`Fleta bot/` CI 전수 검사, 로그 격리, `Intents`·스트리밍 메모리 제한)
- **왜 1순위인가**: 실제 운영 서버가 `Fleta bot/main.py`를 512MB RAM에서 실행 중이므로, ① `Intents.all()`·무제한 HTTP 버퍼링·유튜브 전체 자막 캐시로 인한 잠재 OOM 방어, ② `chat_log_channel_id` 전역 설정의 DM/타 서버 유출 차단, ③ CI가 6개 파일만 검사해 운영 코드와 테스트 코드가 어긋나는 위험 차단, ④ 응답 전 동기 요약 지연 및 과거 노출 키 로테이션이 가장 시급합니다.
- **구현 방향**: CI `cmp` 40개 전 파일 확대, `Intents` 축소 및 `stream("GET")` 250KB 상한 적용, 로그 채널 `guild_id` 격리(DM 제외), 요약을 응답 후 백그라운드로 이동, `httpx.AsyncClient` 전환.

### 2. 대화 비파괴 아카이빙 전환 + SQLite FTS5 기반 하이브리드 장기 기억 검색
- **왜 2순위인가**: 현재 `commit_summary_batch()`가 60턴마다 원본 대화를 `DELETE`로 영구 삭제해 향후 학습 자산을 파괴하고 있으며(`database.py:327-330`), `memories[:25]` 맹목 슬라이싱 때문에 26번 이후 기억이 전혀 쓰이지 않습니다(`prompt_builder.py:79`).
- **구현 방향**: `conversations.is_summarized` 플래그 전환(삭제 금지), 512MB RAM에 부담 없는 **SQLite FTS5** 인덱스 + 중요도·모순 갱신(Fact Superseding) + 선택적 무료 외부 임베딩 API 결합 Top-K 기억 주입 구현.

### 3. 구조화된 도구 호출(Tool-Calling) & 통합 `ToolRegistry` 코어 구축
- **왜 3순위인가**: Fleta가 "단순 프롬프트 챗봇"에서 "스스로 판단해 도구를 쓰는 AI 시스템"으로 도약하는 핵심 관문입니다. 현재는 일반 대화에서 `/calc` 수식 계산이나 기억 조회조차 스스로 쓰지 못합니다.
- **구현 방향**: `services/tools.py`를 신설해 기존 `web_search`, `deep_search`, `youtube_service`, `fetch_webpage`, `safe_eval_math`, `alarms`, `memory`를 JSON 스키마 기반 도구로 감싸고, `ai_service.py`에 최대 4스텝의 Tool-Calling(ReAct) 루프 도입(미지원 모델용 텍스트 폴백 파서 병행).

### 4. Fleta 고유 Core Identity + 말투·상태 행동 매핑 엔진 구축
- **왜 4순위인가**: 현재 기본 플레타 페르소나가 DB에 시드되지 않고, `반말↔반말` 미러링이 캐릭터 말투와 충돌하며, 호감도·기분 수치가 구체적인 행동 변화 지침 없이 라벨 한 줄로만 들어갑니다.
- **구현 방향**: Fleta 공식 기본 페르소나 시드 + Core Constitution(자아·원칙) 수립, 캐릭터별 `dialogue_examples` 및 `honorific_mode` 추가, 모델 역할 분리(페르소나 대화용 vs 도구/추론용)로 말투 일관성 확보.

### 5. 피드백 수집 UI(`👍/👎/🔄`) + 상호작용 트레이싱 & 평가(Eval) 기반 구축
- **왜 5순위인가**: 피드백과 측정 기준 없이는 어떤 개선(프롬프트 수정, 기억 개선, 모델 교체, 파인튜닝)이 실제로 Fleta를 똑똑하게 만들었는지 객관적으로 검증하거나 자동 학습할 수 없습니다.
- **구현 방향**: SQLite `interaction_traces` 및 `feedback_events` 테이블 추가, Discord 주요/온디맨드 응답에 피드백·재생성 버튼 제공, 50개 핵심 시나리오 기반 자동 품질 검증(Eval) 스크립트 구축.

---

# Part 3. 분석에 사용한 주요 파일 및 확인 내용 요약

| 파일 경로 | 확인한 핵심 내용 |
|---|---|
| [`main.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/main.py) / [`Fleta bot/main.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/Fleta%20bot/main.py) | 실제 호스팅 운영 진입점은 `Fleta bot/main.py`(512MB RAM 환경)이며, 루트 `main.py`와 바이트 단위 동일(`bot.main()` 비동기 실행). |
| [`bot.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/bot.py) | 4경로 `.env` 로딩, 7개 Cog 로드(`COGS`), `Intents.all()` 사용(512MB RAM 환경상 주의점), `AllowedMentions` 기본 차단, `SIGINT`/`SIGTERM` 처리, 종료 시 메인 스레드 리소스 정리(워커 스레드 DB 미정리 확인), `os.execv` 재시작. |
| [`config.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/config.py) | 환경변수 기반 설정, 8개 AI 프로바이더 URL/모델 목록(`AI_PROVIDER` 기본 `"upstage"`), 컨텍스트·기억 한도(`100`/`30`/`1500`/`12000`/`60`/`20`/`100`), `MAX_RESPONSE_TOKENS=700`, `RESPONSE_TEMPERATURE=0.85`, `IDLE_TOPIC_ENABLED=false`, 실행 파일 기준 `database/bot.db` 경로 결정 확인. |
| [`database/database.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/database/database.py) | `threading.local` + SQLite WAL 모드 + 9개 테이블 + 3개 인덱스, 모듈 임포트 시 즉시 `db = Database()` 실행, `commit_summary_batch`의 원본 대화 `DELETE` 삭제, `memories` 100개 FIFO 제한, `PRAGMA user_version` 없는 컬럼 마이그레이션. |
| [`services/ai_service.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/ai_service.py) | 무료 우선 `_PROVIDER_POOL`, 키/모델 쿨다운 및 `_STATE_LOCK` 라운드로빈, Gemini `reasoning_effort="none"`, `_summarize_conversation`의 응답 전 실행, `guild_id` 무시(`del guild_id`), 25% 확률 `_ai_affection_delta` 병렬 실행, `_verify_answer` 보정 루프, Tool Calling 부재 확인. |
| [`services/prompt_builder.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/prompt_builder.py) | 시스템 프롬프트 구조(영문 Safety + Character Profile + Companion 지침 + Timeline + `memories[:25]` + `summary[:3000]`), `MAX_HISTORY_MESSAGES` 미사용, `max(PROMPT_HISTORY_LIMIT, 50)` 하한, 유저 메시지 말미 근거 자료·`EVIDENCE_RULES` 배치. |
| [`services/memory.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/memory.py) & [`services/summarizer.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/summarizer.py) | `extract_memory`(명시 지시 정규식) 및 `remember_message`(키워드 매칭, 300자/비의문문 제한, 정규화 문자열 완전일치 중복 방지). 의미 검색·모순 갱신·구조화 사실 추출 부재 확인. |
| [`services/mood.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/mood.py) & [`services/affection.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/affection.py) | 7종 기분 상태 및 6시간 반감기 감쇠(LLM 호출 0회), 0~100 호감도 6단계 및 3초 쿨다운·KST 일일 첫 인사 판정. |
| [`services/web_search.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/web_search.py) & [`services/deep_search.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/deep_search.py) | Tavily/Naver + 5종 무료 내장 검색 엔진, LRU 캐시, SSRF 공용 IP/DNS 검증, 웹페이지 HTML 파서, 복잡 질의 분해·검토·심층 열람 2단계 파이프라인. |
| [`services/grounding.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/grounding.py) | 정규식 기반 날짜/연도/단위 수치 추출 및 근거 텍스트 내 숫자 토큰 집합 대조 방식 확인. |
| [`services/youtube_service.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/youtube_service.py), [`services/gif_service.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/gif_service.py), [`services/intents.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/intents.py), [`services/conversation_starter.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/conversation_starter.py), [`services/document_classifier.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/services/document_classifier.py) | YouTube Innertube/자막/썸네일 추출(매 호출 새 `httpx.Client`), Klipy GIF API+스크래핑 폴백, 자연어 알람 인텐트 파서, 유휴 주제 말걸기(동기 DB 호출), 미사용 고아 모듈 `document_classifier.py` 확인. |
| [`cogs/events.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/events.py), [`cogs/character.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/character.py), [`cogs/ai.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/ai.py), [`cogs/alarms.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/alarms.py), [`cogs/admin.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/admin.py), [`cogs/utility.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/utility.py), [`cogs/help.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/cogs/help.py) | 메시지/멘션/답장/트리거 라우팅, `processing_users` 유저 단위 락, 전역 `chat_log_channel_id` 누출 위험, 캐릭터 CRUD·영구 포럼 뷰, 20초 알람 루프(동기 DB 직접 호출), `/봇재시작` 권한 범위, AST 안전 계산기 `/calc` 등 전체 인터페이스 확인. |
| [`ui/`](file:///home/antigravity/saramislove526-coder/Fleta-bot/ui/status_card.py) & [`utils/helpers.py`](file:///home/antigravity/saramislove526-coder/Fleta-bot/utils/helpers.py) | Components V2 상태 카드, 모달/페이지네이션 UI, 멘션 무력화·스팸 필터·정규식 프롬프트 차단 확인. |
| [`.github/workflows/python-checks.yml`](file:///home/antigravity/saramislove526-coder/Fleta-bot/.github/workflows/python-checks.yml), [`.env.example`](file:///home/antigravity/saramislove526-coder/Fleta-bot/.env.example), [`ROADMAP.md`](file:///home/antigravity/saramislove526-coder/Fleta-bot/ROADMAP.md), [`CHANGELOG.md`](file:///home/antigravity/saramislove526-coder/Fleta-bot/CHANGELOG.md), `tests/*`, `Fleta bot/*` | 11개 테스트 스위트 커버리지, `Fleta bot/` 40개 파일 완전 일치 및 CI `cmp` 6개 파일 제한, 환경변수 가이드 불일치, 커밋 `b9d3e22` 키 제거 이력 확인. |
