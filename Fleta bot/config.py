import os
from pathlib import Path

# ──────────────────────────────────────────────
# 봇 설정 모음입니다.
# 값은 전부 서버 환경 변수(.env 또는 호스팅 패널)에서 읽어 오고, 없으면 오른쪽 기본값을 씁니다.
# API 키는 여기 코드에 직접 적지 말고 꼭 환경 변수에 넣어야 합니다. (저장소가 공개라 바로 털립니다.)
# ──────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "database" / "bot.db"  # 대화 기록·호감도가 저장되는 DB 파일 위치입니다.
COMMAND_PREFIX = os.getenv("COMMAND_PREFIX", "!")

# 제일 먼저 써 볼 AI 프로바이더입니다. gemini / groq / upstage / nvidia / openrouter / cloudflare / huggingface / ollama / openai 중에 고르면 됩니다.
# (gemini 무료 티어는 분당 토큰 한도가 넉넉하고, 미설정 시 설정된 다른 무료 프로바이더로 자동 전환됩니다.)
AI_PROVIDER = os.getenv("AI_PROVIDER", "gemini").lower()


def _model_list(value: str) -> list[str]:
    """환경변수 하나에 쉼표 구분으로 여러 모델을 등록할 수 있게 파싱합니다."""
    return [m.strip() for m in value.split(",") if m.strip()]


# ──────────────────────────────────────────────
# 프로바이더별 모델 설정입니다.
# - API 키 환경 변수 이름: UPSTAGE_API_KEY, NVIDIA_API_KEY, GROQ_API_KEY, OPENAI_API_KEY,
#   HF_TOKEN, GEMINI_API_KEY, OPENROUTER_API_KEY, CLOUDFLARE_API_TOKEN(+CLOUDFLARE_ACCOUNT_ID) 입니다. 키가 있는 프로바이더만 사용됩니다.
# - 같은 프로바이더 키가 여러 개면 GROQ_API_KEY=키1,키2 처럼 쉼표로 넣거나
#   GROQ_API_KEY2 변수를 따로 만들면 됩니다. 1번 키가 한도에 걸리면 2번 키로 넘어갑니다.
# - 모델도 XXX_MODEL=모델1,모델2 처럼 쉼표로 여러 개 넣을 수 있고, 앞에 적은 모델부터 씁니다.
# ──────────────────────────────────────────────

# 한국어 1티어 추천 모델: Upstage Solar Pro (Solar LLM)입니다.
UPSTAGE_MODEL = os.getenv("UPSTAGE_MODEL", "solar-pro,solar-mini")
UPSTAGE_MODELS = _model_list(UPSTAGE_MODEL)
UPSTAGE_API_URL = "https://api.upstage.ai/v1/chat/completions"

# NVIDIA NIM 모델입니다. (비전·1M 컨텍스트 지원; 개발/프로토타이핑 무료 티어 최대 40 RPM)
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "qwen/qwen4-35b-a3b,nvidia/nemotron-3.5-super-vl-120b-a12b")
NVIDIA_MODELS = _model_list(NVIDIA_MODEL)
NVIDIA_API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

# Groq입니다. 무료 티어 잔존 3종을 모두 등록해 모델별 한도(각 10 RPM / 100 RPD / 8,000 TPM)를 분산 사용합니다.
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b")
GROQ_MODELS = _model_list(GROQ_MODEL)
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_MODELS = _model_list(OPENAI_MODEL)
OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"

# HuggingFace 모델입니다. (2026년 11월 무료 추론 종료로 PRO/크레딧 계정 전용)
HUGGINGFACE_MODEL = os.getenv("HUGGINGFACE_MODEL", "CohereLabs/c4ai-command-a-03-2025")
HUGGINGFACE_VISION_MODEL = os.getenv("HUGGINGFACE_VISION_MODEL", "CohereLabs/aya-vision-32b")
HUGGINGFACE_API_URL = os.getenv("HUGGINGFACE_API_URL", "https://router.huggingface.co/v1/chat/completions")
HUGGINGFACE_MODELS = _model_list(HUGGINGFACE_MODEL)

# Google Gemini입니다. (OpenAI 호환 주소로 호출합니다.)
# gemini-2.5-flash는 deprecated되어 Gemini 4(gemini-helium, gemini-4-hydrogen)와 Gemini 3.6/3.5-Flash-Lite로 교체했습니다.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-helium,gemini-4-hydrogen,gemini-3.6-flash,gemini-3.5-flash-lite")
GEMINI_MODELS = _model_list(GEMINI_MODEL)
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")

# OpenRouter입니다. openrouter/free 라우터는 현재 가용한 무료 모델 중 비전·도구 지원 모델을 자동 선택합니다.
OPENROUTER_MODEL = os.getenv(
    "OPENROUTER_MODEL",
    "openrouter/free,google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free,nvidia/nemotron-3.5-lightning:free",
)
OPENROUTER_MODELS = _model_list(OPENROUTER_MODEL)
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

# Cloudflare Workers AI입니다. (매일 10,000 Neurons 무료; CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN 모두 설정 시 활성화)
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_MODEL = os.getenv(
    "CLOUDFLARE_MODEL",
    "@cf/google/gemma-4-26b-a4b-it,@cf/qwen/qwen3.8-27b,@cf/meta/llama-3.3-70b-instruct-fp8-fast",
)
CLOUDFLARE_MODELS = _model_list(CLOUDFLARE_MODEL)
CLOUDFLARE_API_URL = (
    f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions"
    if CLOUDFLARE_ACCOUNT_ID
    else ""
)

# Ollama 로컬 LLM 서버입니다. 키 대신 OLLAMA_HOST(서버 주소)를 넣으면 후보에 들어갑니다.
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_API_URL = f"{OLLAMA_HOST}/v1/chat/completions"
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:9b,gemma4:e4b")
OLLAMA_MODELS = _model_list(OLLAMA_MODEL)

# ──────────────────────────────────────────────
# 대화 길이·기억 관련 설정입니다. 숫자를 키우면 더 많이 기억하지만 토큰(비용)도 늘어납니다.
# ──────────────────────────────────────────────
MAX_HISTORY_MESSAGES = int(os.getenv("MAX_HISTORY_MESSAGES", "100"))
PROMPT_HISTORY_LIMIT = int(os.getenv("PROMPT_HISTORY_LIMIT", "24"))
COMPACT_HISTORY_LIMIT = int(os.getenv("COMPACT_HISTORY_LIMIT", "10"))
MAX_USER_INPUT_CHARS = int(os.getenv("MAX_USER_INPUT_CHARS", "1500"))  # 사용자가 한 번에 보낼 수 있는 글자 수입니다.
MAX_CONTEXT_TOTAL_CHARS = int(os.getenv("MAX_CONTEXT_TOTAL_CHARS", "10000"))
COMPACT_CONTEXT_TOTAL_CHARS = int(os.getenv("COMPACT_CONTEXT_TOTAL_CHARS", "5200"))
SUMMARY_TRIGGER_COUNT = int(os.getenv("SUMMARY_TRIGGER_COUNT", "60"))  # 대화가 이만큼 쌓이면 옛날 대화를 요약합니다.
SUMMARY_KEEP_RECENT = int(os.getenv("SUMMARY_KEEP_RECENT", "20"))  # 요약할 때도 최근 대화는 이만큼 원문으로 남깁니다.
MAX_MEMORY_ITEMS = int(os.getenv("MAX_MEMORY_ITEMS", "200"))
MEMORY_PROMPT_TOP_K = int(os.getenv("MEMORY_PROMPT_TOP_K", "15"))
COMPACT_MEMORY_TOP_K = int(os.getenv("COMPACT_MEMORY_TOP_K", "6"))
KLIPY_API_KEY = os.getenv("KLIPY_API_KEY", "")
MAX_CHARACTER_NAME_LENGTH = 50
MAX_RESPONSE_TOKENS = int(os.getenv("MAX_RESPONSE_TOKENS", "600"))  # 일반 대화 최대 길이(토큰)입니다.
DEEP_RESPONSE_TOKENS = int(os.getenv("DEEP_RESPONSE_TOKENS", "1100"))  # 추론/복합 분석 응답 최대 길이(토큰)입니다.
RESPONSE_TEMPERATURE = float(os.getenv("RESPONSE_TEMPERATURE", "0.85"))  # 잡담 답변의 자유도입니다. 사실 질문은 코드에서 0.2로 낮춥니다.
CHAT_TEMPERATURE_CAP = float(os.getenv("CHAT_TEMPERATURE_CAP", "0.85"))
DISCORD_GUILD_ID = int(os.getenv("DISCORD_GUILD_ID", "0"))
PUBLIC_CHARACTER_CHANNEL_ID = int(os.getenv("PUBLIC_CHARACTER_CHANNEL_ID", "0"))
CHAT_TRIGGER = os.getenv("CHAT_TRIGGER", "플레타")  # 메시지를 이 이름으로 시작하면 봇이 대답합니다.
CONVERSATION_TIMEOUT_SECONDS = int(os.getenv("CONVERSATION_TIMEOUT_SECONDS", "300"))
# 사실 질문이나 "검색/최신/뉴스" 같은 말이 나오면 웹 검색을 합니다. 키가 없어도 무료 내장 검색이 동작합니다.
AUTO_WEB_SEARCH = os.getenv("AUTO_WEB_SEARCH", "true").lower() == "true"
# 비교·분석·교차검증 같은 복잡한 질문은 다중 검색→결과 검토→보완 열람을 자동 수행합니다.
AUTO_DEEP_SEARCH = os.getenv("AUTO_DEEP_SEARCH", "true").lower() == "true"

# Fleta Intelligence 확장 옵션 (무료 스택 · 512MB RAM 최적화 기본값)
ENABLE_TOOL_CALLING = os.getenv("ENABLE_TOOL_CALLING", "true").lower() == "true"
MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "4"))
ENABLE_REMOTE_EMBEDDINGS = os.getenv("ENABLE_REMOTE_EMBEDDINGS", "true").lower() == "true"
ENABLE_BACKGROUND_FACT_EXTRACTION = os.getenv("ENABLE_BACKGROUND_FACT_EXTRACTION", "true").lower() == "true"
CHANNEL_CONTEXT_ENABLED = os.getenv("CHANNEL_CONTEXT_ENABLED", "true").lower() == "true"
FEEDBACK_BUTTONS_ENABLED = os.getenv("FEEDBACK_BUTTONS_ENABLED", "true").lower() == "true"
ENABLE_STREAMING_EDIT = os.getenv("ENABLE_STREAMING_EDIT", "false").lower() == "true"
AUTO_TASK_LOOP_ENABLED = os.getenv("AUTO_TASK_LOOP_ENABLED", "true").lower() == "true"
ENABLE_EVAL_LOGGING = os.getenv("ENABLE_EVAL_LOGGING", "true").lower() == "true"
AUTO_DB_BACKUP = os.getenv("AUTO_DB_BACKUP", "true").lower() == "true"
# 실행 중 정기 백업 간격(시간)입니다. 종료 백업만으로는 강제 종료·서버 사고 때 백업이 안 남습니다.
DB_BACKUP_INTERVAL_HOURS = max(1.0, float(os.getenv("DB_BACKUP_INTERVAL_HOURS", "6")))
DB_BACKUP_KEEP = max(1, int(os.getenv("DB_BACKUP_KEEP", "8")))
MAX_CACHED_TRANSCRIPT_CHARS = int(os.getenv("MAX_CACHED_TRANSCRIPT_CHARS", "16000"))

# 유휴 상태 자동 대화 주제입니다. 도배 방지를 위해 기본은 꺼 둡니다.
IDLE_TOPIC_ENABLED = os.getenv("IDLE_TOPIC_ENABLED", "false").lower() == "true"
IDLE_TOPIC_INTERVAL_MINUTES = int(os.getenv("IDLE_TOPIC_INTERVAL_MINUTES", "10"))
IDLE_TOPIC_MIN_IDLE_MINUTES = int(os.getenv("IDLE_TOPIC_MIN_IDLE_MINUTES", "30"))
IDLE_TOPIC_COOLDOWN_MINUTES = int(os.getenv("IDLE_TOPIC_COOLDOWN_MINUTES", "120"))
