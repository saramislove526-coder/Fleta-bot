# Changelog

모든 주요 변경 내역은 이 파일에 기록됩니다.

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
