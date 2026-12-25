# Fleta Bot 개발 로드맵 (Development Roadmap)

**Fleta**는 한국어 대화 스타일과 Discord 서버 감성에 맞춘 24/7 AI 캐릭터 챗봇 프로젝트입니다.  
이 문서는 코드베이스 전체 감사 결과를 바탕으로 기존 기능을 보존하면서 안정성·지능·UX를 단계별로 끌어올리기 위한 로드맵입니다.

---

## 현재 아키텍처 요약

- **진입점**: `main.py` → `bot.py` (`discord.py` `commands.Bot`, Cog 기반 구조, `SIGTER`/`SIGINT` 및 `/봇재시작` 지원)
- **Cog 계층** (`cogs/`):
  - `ai.py`: `/status`, `/clear`
  - `character.py`: `/character create|list|public|current|select|delete` + 포럼 채널 공개 게시
  - `events.py`: `on_message` 멘션/답장/이름 호출 처리, 유휴 자동 주제 말걸기, 자연어 알람/GIF 감지, Components V2 호감도 카드 전송
  - `alarms.py`: SQLite 기반 20초 주기 알람 루프 (1회성/매일/매주 반복)
  - `admin.py`: `/sync`, `/set_log_channel`, `/set_chat_log_channel`, `/호출설정`, `/봇재시작`
  - `utility.py`: `/summarize`, `/poll`, `/serverinfo`, `/userinfo`, `/avatar`, `/dice`, `/choose`, `/translate`, `/calc`, `/ping`, `/gif`
  - `help.py`: `/help`
- **서비스/데이터 계층** (`database/`, `services/`, `ui/`, `utils/`):
  - SQLite (`WAL` 모드, thread-local 연결) 기반 유저/캐릭터/기억/대화/요약/호감도/알람/설정 저장
  - 멀티 프로바이더 무료 우선 AI 폴백 체인 (`Upstage`, `Groq`, `NVIDIA`, `OpenAI`, `Gemini`, `OpenRouter`, `HuggingFace`, `Ollama`)
  - Tavily 기반 실시간 웹 검색 + 수치·날짜 근거 검증(`grounding.py`)

> **참고**: `.github/workflows/python-checks.yml`이 루트 파일과 `Fleta bot/` 미러 디렉터리 주요 파일 간 `cmp` 일치를 검사하므로, 구조 정리 전까지는 모든 공유 수정분을 `Fleta bot/`에도 동일하게 동기화합니다.

---

## 단계별 개발 계획

### Stage 1 — 긴급 버그 수정, 보안·안정성 강화, 테스트 기반 정비 ✅ (완료)
- [x] 로컬 테스트 환경 정비 및 기존 50개 단위 테스트 통과 확인
- [x] `/character create` 실행 시 아바타 URL이 비어 있거나 잘못된 경우 `embed.set_thumbnail`로 크래시되는 버그 수정
- [x] `delete_character` 실행 시 `summaries` 테이블 고아 행이 남는 버그 수정 및 트랜잭션 원자성 보장 + 조회 인덱스 추가
- [x] 명시적 기억(`기억해줘: ...`) 저장 시 `extract_memory`와 `remember_message`가 동일 내용을 중복 저장하는 버그 수정, `save_memory` 중복 방지, `"전 "` 오탐 개선
- [x] `prompt_builder.py`가 `config.py`의 `MAX_CONTEXT_TOTAL_CHARS` 설정값을 실제로 반영하도록 일치화
- [x] `cogs/alarms.py`에서 캐시에 없는 DM/스레드/재시작 직후 채널의 알람이 무시되지 않도록 `fetch_channel` 폴백 추가
- [x] `cogs/events.py` 비동기 `await` 구간 중복 응답 레이스 컨디션 방지 및 `user_cooldowns` 메모리 누수 정리
- [x] `cogs/utility.py` DM 환경 `/userinfo` 크래시 수정 및 `/calc`의 `eval()`을 안전한 `ast` 수식 파서로 교체
- [x] Stage 1 회귀 방지 단위 테스트 추가 (`tests/test_stage1_fixes.py`)

### Stage 2 — 기분(Mood) 시스템, SQLite 장기 기억 고도화 및 기억 관리 UI
- [ ] **캐릭터 기분/감정 상태(Mood) 시스템**: SQLite `moods` 테이블(또는 `affection` 확장)로 유저×캐릭터별 기분 상태(예: 기쁨/평온/삐짐/설렘/피곤) 및 시간 감쇠·대화 맥락 기반 변화 추적, `prompt_builder`와 `/status`·상태 카드 연동
- [ ] **기억 관리 슬래시 명령어**: `/memory list`, `/memory add`, `/memory remove` (유저가 저장된 기억을 직접 확인·추가·삭제 가능)
- [ ] 기억 중요도/카테고리/타임스탬프 스키마 마이그레이션 및 오래된 중복 기억 자동 병합·정리

### Stage 3 — 캐릭터 프로필 커스터마이징 & Discord UI/UX 개선
- [ ] 미사용 상태인 `ui/character_modal.py` 연동 및 `/character edit` (모달/인자 기반 캐릭터 프로필 수정: 소개, 성격, 말투, 세계관, 아바타, 공개 여부)
- [ ] `/character list` / `/character public` 페이지네이션(25개 초과 캐릭터 지원) 및 검색·필터 UX 개선
- [ ] 유휴 자동 대화(`conversation_starter.py`)의 채널별 설정 및 호감도/기분 카드 디자인 다듬기

### Stage 4 — 동시성 최적화, 연결 풀링 및 무료 AI 추론 효율화
- [ ] `ai_service.py`의 `_provider_rr_index` / 쿨다운 딕셔너리 스레드 락 보호 및 공유 `httpx.Client` 커넥션 풀 적용
- [ ] 무료 AI 프로바이더 우선 라우팅/헬스 스코어링 강화, 불필요한 토큰 소비 절감, `build_prompt`/DB I/O 비동기 오프로드(`asyncio.to_thread`) 확대
- [ ] `config.py` / `gif_service.py` 하드코딩 폴백 키 정리 및 `.env.example` 문서화

### Stage 5 — 24/7 프로덕션 운영 준비 및 배포 안정화
- [ ] `Fleta bot/` 중복 디렉터리 구조 정리 여부 검토 및 `.github/workflows/python-checks.yml` CI 파이프라인 고도화
- [ ] 구조화 로깅, 그레이스풀 셧다운(진행 중 대화·알람·DB 커넥션 정리), 헬스체크/부하 테스트 추가
- [ ] 상시 호스팅용 실행 가이드 및 배포 설정(`Dockerfile` / `Procfile` 등) 점검
