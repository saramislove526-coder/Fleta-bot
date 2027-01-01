# Fleta Bot 개발 로드맵 (Development Roadmap)

**Fleta**는 한국어 대화 스타일과 Discord 서버 감성에 맞춘 24/7 AI 캐릭터 챗봇 프로젝트입니다.  
이 문서는 코드베이스 전체 감사 결과를 바탕으로 기존 기능을 보존하면서 안정성·지능·UX를 단계별로 끌어올리기 위한 로드맵입니다.

---

## 현재 아키텍처 요약

- **진입점**: `main.py` → `bot.py` (`discord.py` `commands.Bot`, Cog 기반 구조, `SIGINT`/`SIGTERM` 및 `/봇재시작` 지원, 종료 시 리소스 정리)
- **Cog 계층** (`cogs/`):
  - `ai.py`: `/status`, `/clear`, `/memory list|add|remove(자동완성)|clear`
  - `character.py`: `/character create|edit|list|public|select|delete` + 자동완성 + 포럼 채널 공개 게시 + 페이지네이션
  - `events.py`: `on_message` 멘션/답장/이름 호출 처리, 유휴 자동 주제 말걸기, 자연어 알람/GIF 감지, Components V2 호감도·기분 카드 전송
  - `alarms.py`: 슬래시 명령 없음 — 자연어 알람("10분 뒤 알려줘")을 SQLite에 저장해 20초 주기로 발송 (1회성/매일/매주 반복, `fetch_channel` 폴백) + 예약 작업 자율 실행 루프(`autonomous_task_loop`, 슬래시 명령 없음)
  - `admin.py`: `/sync`, `/set_log_channel`, `/set_chat_log_channel`, `/호출설정`, `/봇재시작` + 실행 중 정기 DB 백업 루프
  - `help.py`: `/help`
  - (2026-12 `f1e32e3`에서 `utility.py`의 `/search`·`/translate`·`/calc`·`/gif` 등 중복 명령 제거 — 대화로 대체)
- **서비스/데이터 계층** (`database/`, `services/`, `ui/`, `utils/`):
  - SQLite (`WAL` 모드, thread-local 연결, 인덱스) 기반 유저/캐릭터/기억/대화/요약/호감도/기분/알람/설정 저장
  - `MoodService` (`services/mood.py`): 추가 LLM 호출 없는 맥락·시간 감쇠 기반 캐릭터 기분 시스템
  - 멀티 프로바이더 무료 우선 AI 폴백 체인 (`Gemini`, `Groq`, `Upstage`, `NVIDIA`, `OpenRouter`, `Cloudflare`, `HuggingFace`, `Ollama` 우선, 유료 `OpenAI` 후순위) + 스레드 안전 라운드로빈/쿨다운 + `httpx.Client` 커넥션 풀
  - 하이브리드 웹 검색(`services/web_search.py`, `services/deep_search.py`): Tavily/Naver(선택 키) + 무료 내장 엔진(Open-Meteo 날씨, 실시간 환율, Google 뉴스 KR RSS, 한·영 위키백과, DuckDuckGo IA) + 복합 질문 분해·결과 검토·본문 심층 열람 + 공개 웹페이지 본문 읽기 + 수치·날짜 근거 검증(`grounding.py`)
  - 유튜브 영상 인식(`services/youtube_service.py`): 직접 링크·멘션·답장(임베드/미캐시 메시지 포함)에서 제목·설명·자막·썸네일을 무료로 추출해 응답에 반영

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

### Stage 2 — 기분(Mood) 시스템, SQLite 장기 기억 고도화 및 기억 관리 UI ✅ (완료)
- [x] **캐릭터 기분/감정 상태(Mood) 시스템**: SQLite `moods` 테이블 및 `services/mood.py`(`MoodService`) 구현 — 7가지 한국어 기분 상태, 대화 맥락·호감도 변화 연동, 시간 경과 자연 감쇠, 추가 AI API 호출 0회, `prompt_builder`·`/status`·`/character current`·상태 카드 연동
- [x] **기억 관리 슬래시 명령어**: `/memory list`, `/memory add`, `/memory remove`, `/memory clear` 구현
- [x] 기억 `category`/`created_at` 스키마 마이그레이션 및 분류 저장(`explicit`, `profile`, `preference`, `general`)

### Stage 3 — 캐릭터 프로필 커스터마이징 & Discord UI/UX 개선 ✅ (완료)
- [x] `ui/character_modal.py` 5필드(`이름`, `소개`, `성격`, `말투`, `세계관`) 및 수정용 기본값(`initial`) 지원으로 고도화
- [x] `/character edit` 명령어 및 `db.update_character` 구현 (인자 직접 수정 + 옵션 생략 시 모달 창 오픈)
- [x] `/character list` / `/character public` 25개 초과 캐릭터 자동 페이지네이션(`CharacterView`) 및 소유자 인터랙션 검증 적용
- [x] `/help` 명령어 안내 최신화

### Stage 4 — 동시성 최적화, 연결 풀링 및 무료 AI 추론 효율화 ✅ (완료)
- [x] `ai_service.py`의 `_provider_rr_index` 및 쿨다운 딕셔너리 스레드 락(`_STATE_LOCK`) 보호
- [x] 공유 `httpx.Client` 커넥션 풀 적용 (기존 테스트 `httpx.post` 모킹 호환 유지)
- [x] 무료/무료티어 프로바이더(`Groq`, `NVIDIA`, `Gemini`, `OpenRouter`, `HuggingFace`, `Ollama`)를 유료 `OpenAI`보다 우선 라우팅하도록 정렬
- [x] `generate_response()`의 `build_prompt` 및 기분 갱신 호출을 `asyncio.to_thread`로 오프로드해 다중 유저 동시 응답 시 이벤트 루프 블로킹 방지
- [x] `.env.example` 환경 변수 템플릿 추가

### Stage 5 — 24/7 프로덕션 운영 준비 및 배포 안정화 ✅ (완료)
- [x] `bot.py` 및 `Fleta bot/bot.py` 종료·재시작 시 HTTP 커넥션 풀·SQLite 연결 정리(`finally`) 및 `cogs.utility` 누락 보완
- [x] `.github/workflows/python-checks.yml`에서 `Fleta bot/` 전체 미러 파일 바이트 단위(`cmp`) 일치 검증 자동화
- [ ] (선택) 상시 호스팅 배포 시 `Fleta bot/` 미러 디렉터리 제거 여부 및 `Dockerfile`/클라우드 패널 시작 명령 최종 확인
- [x] `config.py` 내 `KLIPY_API_KEY` 하드코딩 키 제거, 환경 변수 전용으로 전환 (`b9d3e22`)

### Stage 6 — Fleta Intelligence 아키텍처 & 512MB RAM 최적화 ✅ (완료)
- [x] 512MB RAM 경량화(`Intents`·캐시 상한, 웹 스트리밍 250KB 제한, SQLite 2MB 페이지 캐시 및 FTS5 하이브리드 기억)
- [x] `fact_key` 모순 기억 대체(`superseded_by`), 비파괴 대화 아카이브, 길드별 로그·캐릭터 채널 격리, 반복 알람 보정
- [x] `services/persona.py` 플레타 코어 헌법·존댓말 정책·예시 대화 및 `services/channel_context.py` 링 버퍼 도입
- [x] `services/tools.py`·`services/agent_core.py` ReAct 에이전트 루프, 역할 기반 무료 모델 라우팅, 시맨틱 자기검증
- [x] 👍/👎/🔄 피드백 UI(`ui/feedback_view.py`), 선호 학습(`services/learning.py`), 오프라인 Eval(`services/eval_suite.py`), `/task` 자율 작업 루프 및 단위/통합/오프라인 Eval 검증 완료


### Stage 7 — 단체방 답변 품질·운영 안정화 (2026-12, `juhyuk` 브랜치)
- [x] Groq 모델 단위 한도가 키 전체를 막던 문제, gpt-oss 답 잘림, 무관 검색·출처 고집, 유튜브 @링크 깨짐 수정 (`8734206`)
- [x] 부팅 직후 45초간 사실 추출이 막히던 쿨다운 버그(CI 실패 원인) 수정 (`0580f42`)
- [x] `requirements.txt` 버전 범위 고정, 실행 중 6시간마다 DB 자동 백업(`DB_BACKUP_INTERVAL_HOURS`, `DB_BACKUP_KEEP`)
- [x] 모델마다 반말/존댓말이 섞이던 말투 고정 (auto = 기본 반말, 프롬프트 끝 재확인)
- [x] 연속 시간 초과 모델 쿨다운 2배씩 증가(최대 6시간), 기본 Gemini 목록에서 응답 없는 `gemini-4-hydrogen` 제외
- [x] GIF 요청 인식 개선(짤/보내주세요/주제 없는 요청), `KLIPY_API_KEY` 없으면 시작 시 경고
- [x] CI 액션 v7·파이썬 3.11/3.14 매트릭스, 실제 AI를 부르던 느린 테스트 수정 (55초 → 5초)
- [ ] 호스팅 서버에 `KLIPY_API_KEY` 등록 (키 없는 웹페이지 폴백은 거의 실패)
- [ ] 호스팅 패널 시작 경로 확인 후 `Fleta bot/` 미러 디렉터리 제거 검토
