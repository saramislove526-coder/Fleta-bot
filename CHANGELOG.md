# Changelog

모든 주요 변경 내역은 이 파일에 기록됩니다.

## [Security & Feature Expansion] - 2026-12-25

### Added
- **프로필/이미지 경로** (`cogs/information.py`, `services/media.py`, `services/ai_service.py`):
  - `/profile`은 봇 API로 실제 접근 가능한 표시 이름/사용자 이름/아바타/계정 생성일/서버 가입일/역할만 표시하고, bio·상태·비공개 정보는 "제공되지 않음"으로 명시합니다.
  - 아바타/첨부는 실제 바이트를 안전하게 내려받아 데이터 URL로 변환해 비전 지원 모델에만 전달합니다. 텍스트 전용 모델에 URL만 넣지 않으며, 지원 프로바이더가 없으면 명확한 오류를 냅니다.
  - 이미지 형식/크기(총 10MiB)/리다이렉트/공인 IP 검사를 추가하고 SVG·내부망을 차단합니다.
- **URL 읽기 분리** (`services/web_search.py`, `cogs/information.py`):
  - `/url`은 검색과 구분되는 단일 페이지 읽기이며, 사설망/404/로그인/JS/크기/형식/시간초과/빈 본문 실패를 구분해 안내합니다.
- **제재/검토** (`cogs/moderation.py`, `services/moderation.py`, `database/database.py`):
  - `/mod warn|timeout|kick|ban|unban|removetimeout|undo|audit|reviews|resolve|warn_review` 추가.
  - 규칙 기반 탐지는 자동 제재하지 않고 검토 기록만 남깁니다. 실제 제재는 권한/역할 계층/소유자/봇 역할을 재검사하고 확인 후 실행하며, 감사 기록과 오탐 해제 절차를 제공합니다.
- **호스팅 제어 골격** (`cogs/hosting.py`, `services/hosting.py`):
  - `/mc status|start|stop|logs|backup`, `/site status` 추가. 기본 비활성이며 봇은 셸 대신 좁은 에이전트 API만 사용합니다. 버전/자원 허용 목록과 감사 로그를 포함합니다.
- **알람 수정** (`cogs/alarms.py`, `database/database.py`): `/alarm update`(시간/메모/반복), 소유자/미래 시각 검사.
- **자동 검토 반복 도배 집계** (`services/moderation.py`, `cogs/moderation.py`): 최근 30초 내 동일 내용 3회를 반복 스팸으로 집계. **실제 디스코드 검증 런북** (`docs/real-discord-verification.md`) 추가.

### Fixed
- `/profile` 역할 목록에서 `@everyone`을 제외했습니다.
- 호스팅 명령의 서버 ID 형식 검증과 백업 확인 절차를 추가했습니다.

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
