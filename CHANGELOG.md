# Changelog

모든 주요 변경 내역은 이 파일에 기록됩니다.

## [Model Refresh, Gemini 4 Compat & Vision Routing] - 2026-12-26
### Updated & Fixed
- **최신 무료·비전 모델 기본값 일괄 갱신 (`config.py`, `.env.example`, `scripts/test_ai_providers.py`)**:
  - Gemini: deprecated `gemini-2.5-flash` → `gemini-helium,gemini-4-hydrogen,gemini-3.6-flash,gemini-3.5-flash-lite` (1M 컨텍스트·비전·도구 지원, 백그라운드는 `3.5-flash-lite` 우선).
  - OpenRouter: 사라진 `openai/gpt-oss-20b:free` → `openrouter/free,google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free,nvidia/nemotron-3.5-lightning:free`.
  - Groq: 무료 잔존 3종(`openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b`) 모두 등록해 모델별 한도 분산.
  - NVIDIA NIM: `qwen/qwen4-35b-a3b,nvidia/nemotron-3.5-super-vl-120b-a12b` (비전·1M 컨텍스트)로 최신화.
  - Ollama: `qwen3.5:9b,gemma4:e4b`로 최신화.
- **Gemini 3 / 4 `reasoning_effort` 400 오류 방지 (`services/ai_service.py`)**: OpenAI 호환 엔드포인트에서 `"none"` 미지원 모델(`gemini-helium`/`3.x` → `"minimal"`, 기타 Gemini 4 → `"low"`) 자동 매핑 및 400 거부 시 파라미터 제거 재시도 추가.
- **멀티모달 비전 모델 판별 확장 (`services/ai_service.py`)**: `openrouter/free`, Gemma 4, Qwen 3.5/3.8/4, `-vl` 계열(OpenRouter/NVIDIA/Cloudflare/Ollama 멀티모달 포함)에서도 `image_url` 이미지 입력 전달.
- **Cloudflare Workers AI 선택 연동 (`config.py`, `services/ai_service.py`)**: `CLOUDFLARE_ACCOUNT_ID` + `CLOUDFLARE_API_TOKEN` 설정 시 무료 일일 10,000 Neurons OpenAI 호환 엔드포인트 자동 활성화.

## [Token Diet & Rate-Limit Resilience] - 2026-12-26
### Fixed & Optimized
- **모듈/키 단위 쿨다운 버그 수정 (`services/ai_service.py`)**: 429/413 한도 초과 시 키 전체를 잠그던 문제를 `(provider, model, key_index)` 단위 쿨다운 및 `retry-after` 헤더 파싱으로 분리해 동일 키의 예비 모델(`gpt-oss-20b` 등)과 타 프로바이더로 즉시 페일오버되도록 개선.
- **413 / TPM 한도 초과 자동 경량 재시도 (`services/ai_service.py`)**: 토큰/크기 한도로 실패 시 시스템·히스토리·참고자료를 자동 축소한 경량 페이로드로 1회 즉시 재시도.
- **일상 대화 프롬프트 다이어트 (`services/prompt_builder.py`, `config.py`)**: `compact_mode` 도입으로 일반 잡담 시 히스토리(10턴)·기억(6개)·요약(1,000자)·컨텍스트(5,200자)로 경량화하고 중복 타임라인/시스템 문구를 압축해 입력 토큰 대폭 절감.
- **불필요한 중복 LLM 호출 차단 (`services/ai_service.py`, `services/memory.py`)**: 선조회된 검색/유튜브/웹페이지 근거가 충분한 경우 700토큰 도구 스키마 첨부 생략, 백그라운드 사실 추출(`_should_extract_facts_llm`)을 자기소개 단서 + 미저장 + 유저당 45초 쿨다운으로 제한, 백그라운드/도구 풀에서 고한도 무료 티어(`gemini` 등) 우선 배치.
- **기본 프로바이더 조정 (`config.py`, `.env.example`)**: 기본 `AI_PROVIDER`를 분당 토큰 한도가 넉넉한 `gemini` 우선으로 전환(미설정 시 등록된 Groq 등 다른 무료 프로바이더 자동 선택).

## [Slash Command Cleanup] - 2026-12-26
### Removed
- 일반 대화·도구 루프와 겹치거나 불필요한 슬래시 명령어 24개 정리(42개 → 18개):
  - `cogs/utility.py` 및 `Fleta bot/cogs/utility.py` 제거 (`/dice`, `/choose`, `/poll`, `/avatar`, `/userinfo`, `/serverinfo`, `/ping`, `/translate`, `/calc`, `/gif`, `/summarize`, `/search`) 및 `bot.py` `COGS` 목록에서 제외.
  - `cogs/alarms.py`: `/alarm list|add|cancel`, `/task add|list|cancel` 슬래시 그룹 제거(자연어 알람 예약·백그라운드 발송 루프는 유지).
  - `cogs/ai.py`: `/learning`, `/memory search` 제거.
  - `cogs/character.py`: `/character current` 제거(`/status`로 일원화).
  - `cogs/admin.py`: `/log_channel`, `/chat_log_channel`, `/eval` 제거(CLI 평가 `scripts/run_eval.py`는 유지).
### Updated
- `cogs/help.py`: 남아 있는 핵심 18개 명령어와 자연어 대화 안내에 맞춰 도움말 갱신.

## [Fleta Intelligence Architecture & 512MB RAM Upgrade] - 2026-12-26
### Removed / Cleaned Up
- 미사용 `services/document_classifier.py` 및 `Fleta bot/services/document_classifier.py` 제거.
- 루트 `test_ai_providers.py`를 `scripts/test_ai_providers.py`로 이동(중복 `Fleta bot/test_ai_providers.py` 제거).
- `services/prompt_builder.py` 내 데드 변수 `MAX_HISTORY_MESSAGES` 및 `max(PROMPT_HISTORY_LIMIT, 50)` 하한 강제 제거, `services/ai_service.py` 수식 평가기 `utils/math_eval.py`로 분리.

### Fixed (512MB RAM · 안정성 · 격리 · 이벤트 루프)
- `bot.py`: `Intents.default()` 기반으로 `presences`/`members` 인텐트 제거, `max_messages=200`·`MemberCacheFlags.none()` 적용, 종료 시 모든 HTTP 풀/SQLite 연결 정리 및 `AUTO_DB_BACKUP` 백업 수행.
- `services/web_search.py`·`youtube_service.py`·`gif_service.py`: 웹페이지 스트리밍 읽기 250KB 상한(`_MAX_WEBPAGE_BYTES`), 유튜브 캐시 자막 상한(`MAX_CACHED_TRANSCRIPT_CHARS`), `KLIPY_API_KEY` 미설정 시 불필요 API 호출 생략 및 공용 `httpx.Client` 풀 정리 추가.
- `cogs/events.py`·`cogs/alarms.py`·`cogs/character.py`·`cogs/utility.py`: DM 채팅 로그 서버 유출 차단 및 길드별 로그 채널 격리, 장기 오프라인 후 반복 알람 연속 catch-up 폭주 수정, `on_ready` 영구 View 중복 등록 방지, `asyncio.to_thread` 오프로딩 및 2차 키(`*2`) 단독 설정 인식 보완.
- `.github/workflows/python-checks.yml`·`.gitignore`: `Fleta bot/` 전체 미러 파일 바이트 단위 `cmp` 검증 확장 및 백업/내보내기 경로 무시 규칙 추가.

### Added (Fleta Intelligence)
- **기억 시스템 v2 (`database/database.py`, `services/memory.py`)**: SQLite FTS5(`memories_fts`) + 한국어 바이그램 + 중요도·접근 빈도·최신성 기반 하이브리드 기억 검색, `fact_key` 모순 기억 자동 대체(`superseded_by`), 비파괴 아카이브(`is_summarized = 1`), 공식 플레타 캐릭터 시딩 및 백그라운드 LLM 사실 추출.
- **성격·맥락 시스템 (`services/persona.py`, `services/channel_context.py`, `services/prompt_builder.py`)**: 플레타 핵심 헌법, 존댓말/반말 정책(`honorific_policy`), Few-shot 대화 예시(`dialogue_examples`), 채널 단기 흐름 링 버퍼(120채널 상한).
- **도구·에이전트·자기검증 (`services/tools.py`, `services/agent_core.py`, `services/grounding.py`, `services/ai_service.py`)**: Fast/Agent/Deep 듀얼 패스, 최대 3스텝 ReAct 루프(웹검색/상세조회/유튜브/계산/메모/알람 예약), 역할 기반 무료 티어 모델 라우팅 및 시맨틱 자기검증.
- **학습·평가·자율 작업 (`services/learning.py`, `services/eval_suite.py`, `ui/feedback_view.py`, `cogs/admin.py`, `cogs/alarms.py`, `scripts/`)**: 👍/👎/🔄 피드백 UI, 선호 자동 학습, SQLite 트레이스 로깅 및 PII 스크러빙 JSONL 내보내기(`scripts/export_training_data.py`), 오프라인 평가(`/eval`, `scripts/run_eval.py`), `/memory search`, `/learning`, `/task add|list|cancel` 자율 루프.

## [Hardening & UX Polish] - 2026-12-25

### Fixed
- **답장/메타데이터 오염 방지** (`services/ai_service.py`):
  - 다른 사람 메시지에 답장할 때 붙는 `[답장한 메시지 - ...]`, 이모지·스티커·첨부 메타 줄이 호출자의 장기 기억(`remember_message`), 호감도, 기분 평가에 섞여 들어가던 버그를 수정했습니다.
- **SQLite 동시성·KST 일일 초기화·아바타 검증·호출어 파싱 보완** (`services/affection.py`, `database/database.py`, `ui/status_card.py`, `cogs/events.py`, `services/intents.py`):
  - `AffectionService` 쿨다운 딕셔너리 스레드 락 및 트랜잭션 격리, UTC 호스팅 서버에서도 KST 기준 자정으로 동작하는 첫 인사 판정(`+9 hours`)·알람 시각 파싱 적용, `generate_response()`의 기억·호감도·대화 저장 DB 작업을 `asyncio.to_thread`로 오프로드했습니다.
  - `ui/status_card.py` 썸네일 URL `http://`/`https://` 검증 추가로 잘못된 아바타 URL 전송 오류를 차단했습니다.
  - `플레타야`, `플레타님`, `플레타,` 호출 시 호칭 조사·구두점 잔여물이 프롬프트에 남지 않도록 정제했습니다.
- **검색 정확도·균형 심층 열람 개선** (`services/deep_search.py`, `services/web_search.py`):
  - 비교 검색 시 한쪽 주제의 동음이의 문서 2개 대신 비교 대상별로 본문을 균형 있게 심층 열람하고, 관련 없는 위키백과 괄호 동음이의(예: `파이썬 (미사일)`) 점수 감점/제외, 괄호 내부 쉼표 분리 오작동 방지, 답장 팩트체크 질문(`"이거 진짜야?"`) 연동을 추가했습니다.

### Added
- **슬래시 명령어 자동완성 & 충돌 해결** (`cogs/character.py`, `cogs/ai.py`):
  - `/character select|edit|delete` 캐릭터명 자동완성 및 본인 캐릭터 이름 우선 선택, `/memory remove` 기억 번호 자동완성을 추가했습니다.
- **`/alarm` 슬래시 명령어 그룹** (`cogs/alarms.py`, `cogs/help.py`, `database/database.py`):
  - `/alarm list`, `/alarm add`, `/alarm cancel`(개별 번호 자동완성 및 채널 일괄 취소)을 추가했습니다.

## [Deep Search & Result Verification] - 2026-12-25

### Added & Improved
- **복잡한 질문 다단계 검색 및 결과 검토 엔진** (`services/deep_search.py`, `services/ai_service.py`, `services/prompt_builder.py`):
  - 비교(`A vs B`, `A랑 B`), 다중 항목(출시일·가격·스펙 등), 원인/분석/교차검증 질문 감지 시 하위 질의 분해(`plan_complex_search`) → 1차 병렬 검색 → 결과 검토(`review_search_results`, 누락·부실 스니펫·연도/수치 상충 감지) → 2차 보완 검색 + 주요 링크 본문 심층 열람(`fetch_webpage_contexts`) → 항목별 균형 출처 선별(`_select_balanced_items`)을 수행합니다.
  - AI 키가 없을 때도 규칙 기반 분해·검토·보완이 동작하며, AI 키가 있을 때는 LLM 계획·검토 콜백으로 정확도를 높입니다.
- **다중 도시 날씨·다중 통화 환율 동시 지원** (`services/web_search.py`):
  - `_detect_cities`로 한 질문 내 여러 도시(예: `"서울이랑 도쿄 날씨 비교"`)를 한 번에 조회하고, `_search_exchange_rate`에서 여러 통화 환산 금액을 동시에 계산합니다.
- **`/search` 명령어 심층 모드 지원** (`cogs/utility.py`, `cogs/help.py`, `config.py`):
  - `mode` 선택(`자동 판단`, `심층 검토`, `빠른 검색`) 및 임베드 내 `🧪 검색 검토 결과`(단계 수, 하위 질의, 본문 열람·확인 현황) 표시를 추가했습니다.

## [Enhanced Search & Webpage Reader] - 2026-12-25

### Added & Improved
- **무료 다중 검색 엔진 폴백 및 특화 실시간 검색** (`services/web_search.py`):
  - `TAVILY_API_KEY`가 없거나 한도 초과/오류 시에도 무료 내장 엔진으로 동작하도록 강화했습니다 (`Open-Meteo` 실시간 날씨·3일 예보, `open.er-api.com` 실시간 환율·금액 환산, `Google 뉴스 KR RSS`, `한국어·영어 위키백과`, `DuckDuckGo Instant Answer`, 선택형 `Naver 검색 API`).
  - `TAVILY_API_KEY` 쉼표 다중 키 순환 및 뉴스 질의 시 `topic="news"`·발행일 표시를 지원합니다.
- **문맥·답장 연동 검색 및 공개 웹페이지 본문 읽기** (`services/web_search.py`, `cogs/events.py`, `services/ai_service.py`, `services/prompt_builder.py`, `services/grounding.py`):
  - 다른 사람/봇 메시지에 답장해 `"이거 검색해줘"`라고 하거나 후속 질문(`"그거 뉴스 더 찾아봐"`)을 하면 원문·대화 맥락에서 검색어를 복원합니다.
  - 유튜브 외 일반 뉴스·블로그·문서 링크 공유/답장 시 SSRF 검증(공인 IP + DNS 확인 + 안전한 리다이렉트 추적) 후 본문을 읽어 요약·질의응답에 반영합니다.
  - 긴 뉴스 출처 URL이 잘리지 않도록 링크 길이 상한을 확장하고, 온도(`°C`)·통화(`엔`, `유로`, `위안`) 단위를 `grounding.py` 검증에 추가했습니다.
- **`/search` 슬래시 명령어 및 도움말 업데이트** (`cogs/utility.py`, `cogs/help.py`):
  - 실시간 웹·뉴스·위키·날씨·환율 검색 및 선택적 AI 요약을 제공하는 `/search` 명령어를 추가했습니다.

## [YouTube Video Support] - 2026-12-25

### Added
- **유튜브 영상 시청/이해 기능** (`services/youtube_service.py`, `cogs/events.py`, `services/ai_service.py`, `services/prompt_builder.py`, `services/web_search.py`, `cogs/help.py`):
  - 일반 호출(`플레타 ...`), 멘션(`@플레타 ...`), DM, 그리고 **유튜브 링크가 담긴 다른 사람/봇 메시지에 답장하며 멘션·호출하는 경우**(캐시 미보관 메시지 포함) 모두에서 유튜브 링크(`watch`, `youtu.be`, `shorts`, `live`, `embed`)를 자동 추출합니다.
  - 무료 공개 YouTube 엔드포인트(Innertube/watch/oEmbed)로 제목, 채널, 영상 길이, 설명, 타임스탬프 자막(한국어 우선)을 추출하고 30분 캐싱하며, 자막이 없거나 시각 질문일 때는 영상 썸네일을 비전 입력으로 함께 전달합니다.
  - 후속 질문(`"그 영상"`, `"아까 영상"`) 시 최근 대화 기록의 유튜브 링크를 자동 참조하며, 단위 테스트(`tests/test_youtube_support.py`)를 추가했습니다.

## [Stage 2 ~ 4 & Stage 5 Core] - 2026-12-25

### Added
- **SQLite 캐릭터 기분(Mood) 시스템** (`database/database.py`, `services/mood.py`):
  - `moods` 테이블 및 `MoodService` 추가 (`기쁨`, `설렘`, `평온`, `장난`, `걱정`, `삐짐`, `피곤` 7종 상태).
  - 추가 LLM API 호출 없이 대화 맥락·호감도 변화·시간대·경과 시간 자연 감쇠로 기분을 갱신하고, `prompt_builder.py`, `/status`, `/character current`, `ui/status_card.py`에 반영했습니다.
- **기억 관리 슬래시 명령어** (`cogs/ai.py`, `services/memory.py`, `database/database.py`):
  - `/memory list`, `/memory add`, `/memory remove`, `/memory clear` 명령어 추가.
  - 기존 `memories` 테이블에 `category`, `created_at` 컬럼 자동 마이그레이션 추가.
- **캐릭터 프로필 수정 & 페이지네이션 UI** (`cogs/character.py`, `ui/character_modal.py`, `ui/character_view.py`):
  - `/character edit` 및 `db.update_character()` 추가 (인자 직접 수정 또는 옵션 생략 시 기존 값이 채워진 `CharacterModal` 오픈).
  - `CharacterModal`에 `세계관(world)` 필드 및 `initial` 기본값 지원 추가.
  - `CharacterView`에 25개 초과 캐릭터 자동 페이지네이션(`◀ 이전` / `다음 ▶`) 및 요청자 권한 검증 추가.
- **`.env.example` 추가**: 무료 AI 추론 프로바이더 우선 설정 가이드 제공.
- **Stage 2~4 단위 테스트** (`tests/test_stage2_to_4.py`) 10개 추가.

### Improved
- **동시성·커넥션 풀링·무료 AI 우선 라우팅** (`services/ai_service.py`):
  - `_STATE_LOCK`으로 라운드로빈 인덱스 및 프로바이더/모델 쿨다운 딕셔너리 동시 접근 보호.
  - 공유 `httpx.Client` 커넥션 풀 적용 (단위 테스트용 `httpx.post` 패치 호환 유지).
  - `_PROVIDER_POOL`에서 유료 `openai`를 후순위로 배치해 무료/무료티어 프로바이더 우선 사용.
  - `generate_response()`의 `build_prompt` 및 `MoodService` 업데이트를 워커 스레드(`asyncio.to_thread`)로 오프로드.
- **안정적 종료/재시작 및 미러 엔트리포인트 동기화** (`bot.py`, `Fleta bot/bot.py`, `cogs/help.py`):
  - 봇 종료/재시작 시 HTTP 클라이언트 및 SQLite 스레드 연결 정리 추가.
  - `Fleta bot/bot.py`에 누락되어 있던 `cogs.utility` 등록.
  - `/help` 임베드 안내에 `/character edit`, `/memory` 명령어 반영.

## [Stage 1] - 2026-12-25

### Fixed
- **캐릭터 생성 크래시 수정** (`cogs/character.py`): `/character create`에서 `avatar`를 비워 두면 `embed.set_thumbnail(url="")` 호출로 Discord API 오류가 발생하던 문제를 수정하고, `http://`/`https://` URL 형식 검증을 추가했습니다.
- **캐릭터 삭제 시 데이터 누수 및 트랜잭션 수정** (`database/database.py`): `delete_character()`가 `summaries` 테이블의 데이터를 함께 삭제하도록 수정하고, 다중 삭제 쿼리를 단일 트랜잭션으로 묶었으며, 주요 조회 성능 향상을 위해 SQLite 인덱스를 추가했습니다.
- **장기 기억 중복 저장 및 오탐 수정** (`services/memory.py`, `services/ai_service.py`): `"기억해줘: ..."` 입력 시 명시적 기억과 원문이 이중 저장되던 버그를 해결하고, `save_memory()`에도 정규화 기반 중복 검사를 적용했으며, `"10분 전"` 같은 일반 표현이 `"전 "` 키워드로 오인 저장되지 않도록 규칙을 정교화했습니다.
- **컨텍스트 길이 설정 불일치 수정** (`services/prompt_builder.py`): `config.MAX_CONTEXT_TOTAL_CHARS`가 실제로 프롬프트 트리밍에 반영되도록 수정했습니다.
- **재시작·DM·스레드 알람 누락 수정** (`cogs/alarms.py`): 캐시에 없는 채널의 알람이 버려지지 않도록 `bot.fetch_channel()` 폴백을 추가했습니다.
- **동시 메시지 레이스 컨디션 및 메모리 누수 수정** (`cogs/events.py`): 답장 여부 확인(`await`) 이후 `processing_users` 재검사를 추가하고, `user_cooldowns` 딕셔너리의 오래된 항목을 주기적으로 정리합니다.
- **DM `/userinfo` 오류 및 `/calc` 보안 개선** (`cogs/utility.py`): DM 환경에서 `.roles` 접근으로 발생하던 `AttributeError`를 방지하고, `/calc`의 `eval()`을 안전한 `ast` 기반 수식 계산기로 교체했습니다.

### Added
- `ROADMAP.md` 및 `CHANGELOG.md` 문서화 추가
- Stage 1 수정 사항을 검증하는 단위 테스트 (`tests/test_stage1_fixes.py`) 추가
