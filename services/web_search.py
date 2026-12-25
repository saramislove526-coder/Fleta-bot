from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
import ipaddress
import os
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

import httpx

# ──────────────────────────────────────────────
# 웹 검색 및 링크 본문 읽기 담당 파일입니다.
# 1) Tavily / Naver(선택 키) + 무료 내장 검색(Open-Meteo 날씨, 실시간 환율, Google 뉴스 RSS,
#    한국어·영어 위키백과, DuckDuckGo Instant Answer)을 조합해 API 키가 없어도 동작합니다.
# 2) 사용자가 일반 웹페이지 링크를 공유하면 안전하게 본문과 제목을 읽어 근거 자료로 활용합니다.
# ──────────────────────────────────────────────

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
NAVER_NEWS_URL = "https://openapi.naver.com/v1/search/news.json"
NAVER_ENCYC_URL = "https://openapi.naver.com/v1/search/encyc.json"
NAVER_WEB_URL = "https://openapi.naver.com/v1/search/webkr.json"
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
EXCHANGE_RATE_URL = "https://open.er-api.com/v6/latest/USD"
DDG_IA_URL = "https://api.duckduckgo.com/"

_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; FletaBot/1.0; +https://github.com/saramislove526-coder/Fleta-bot)",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_ORIGINAL_HTTPX_POST = httpx.post
_ORIGINAL_HTTPX_GET = httpx.get
_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LOCK = threading.Lock()

# 이 말이 들어가면 무조건 검색합니다. 사용자가 대놓고 최신 정보나 검색을 원하는 경우입니다.
_EXPLICIT_TERMS = (
    "검색", "찾아봐", "찾아줘", "조사해", "웹에서", "인터넷에서", "팩트체크",
    "뉴스", "속보", "최신", "실시간", "가격", "시세", "날씨", "기온", "비 와", "비와",
    "눈 와", "눈와", "강수", "미세먼지", "일기예보", "주가", "코스피", "코스닥",
    "나스닥", "비트코인", "금값", "환율", "달러", "엔화", "유로", "위안", "파운드",
    "업데이트", "패치노트", "패치 노트", "일정", "경기 결과", "순위", "출시일",
    "개봉일", "발매일", "공휴일", "search", "latest", "news", "weather",
)
_FX_PATTERN = re.compile(
    r"(?:환율|달러|엔화|유로|위안|파운드|홍콩달러|대만달러|호주달러|캐나다달러|싱가포르달러|"
    r"\b(?:usd|jpy|eur|cny|gbp|krw|hkd|twd|aud|cad|sgd|thb|vnd)\b|"
    r"\d+(?:\.\d+)?\s*(?:만\s*\d*\s*)?엔(?:\b|[\s,?.!은는이가를의]|환율|얼마|짜리))",
    re.IGNORECASE,
)
_WEATHER_PATTERN = re.compile(
    r"(?:날씨|기온|체감\s*온도|비\s*와|비와|비오|비\s*올|눈\s*와|눈와|눈오|눈\s*올|"
    r"강수\s*확률|미세먼지|초미세먼지|일기예보|폭염|한파|태풍|weather|forecast)",
    re.IGNORECASE,
)
_NEWS_PATTERN = re.compile(
    r"(?:뉴스|속보|최신|실시간|오늘|이번\s*주|어제|방금|이슈|화제|논란|사건|"
    r"경기\s*결과|일정|라인업|선발|순위|시세|주가|코스피|코스닥|나스닥|비트코인|"
    r"금값|개봉일|발매일|출시일|업데이트|패치\s*노트|news|latest)",
    re.IGNORECASE,
)

# 사실 확인이 필요한 주제어입니다.
_FACT_TERMS = (
    "출생", "태어났", "태어난", "사망", "생몰", "본명", "국적",
    "작위", "경력", "업적", "역사", "사건", "연도", "몇 년",
    "몇년", "몇 월", "몇월", "몇 일", "몇일", "며칠", "정의", "원리",
    "정확한", "사실", "근거", "출처", "무슨 뜻", "의미", "호환성",
    "스펙", "법률", "규정", "통계", "최초", "최대", "최소", "인구", "수도",
)
# "나/너/우리/플레타"로 시작하는 말은 캐릭터나 사용자 본인 얘기라서 검색하지 않습니다.
# 단, "우리나라" 같은 공적 주체는 제외합니다.
_PERSONAL_START = re.compile(
    r"^(?:나|내|내가|나는|넌|너는|너|우리|우리는|플레타)(?:\s|가|는|의|한테|에게|랑|도|야|를)"
)
_PERSONAL_DATE_MEMORY = re.compile(r"^(?:내|나의|우리)\s*(?:생일|기분|일정|약속|목표|취향)")
# 인사·잡담은 검색하지 않습니다.
_SMALL_TALK = re.compile(
    r"^(?:안녕|ㅎㅇ|하이|고마워|감사|ㅋㅋ|ㅎㅎ|뭐해|뭐하냐|오늘 뭐해|"
    r"심심해|배고파|사랑해|좋아해|놀자|잘자|잘 지냈어|좋은 아침)"
)
# "이완용은 누구야?", "광합성 원리 알려줘"처럼 바깥 세상의 사실을 묻는 질문 형태입니다.
_PUBLIC_QUESTION = re.compile(
    r"(?:[가-힣a-z0-9]{2,})(?:은|는|이|가|의|란|이란|에 대해|에 대해서|에서)?\s*"
    r"(?:누구|무엇|뭐야|뭐임|어디|언제|몇\s*(?:년|월|일|명|개|세|살)|"
    r"왜|어떤|무슨|어떻게|알려줘|설명해|정리해)",
    re.IGNORECASE,
)
_FRESHNESS_TERMS = (
    "최신", "오늘", "내일", "모레", "현재", "실시간", "이번주", "이번 주",
    "방금", "속보", "날씨", "기온", "환율", "주가", "시세", "경기", "뉴스",
)
_META_PREFIXES = ("Custom emoji reaction:", "Sticker sent:", "Attached files:", "The user called your name")

_DEICTIC_OR_REFERENTIAL = re.compile(
    r"(?:이거|그거|저거|이것|그것|저것|이게|그게|저게|여기|거기|"
    r"이\s*(?:기사|뉴스|글|링크|사이트|페이지|사람|인물|내용)|"
    r"그\s*(?:기사|뉴스|사람|인물|선수|게임|영화|회사|노래|작품)|"
    r"방금\s*(?:말한|보낸|이야기한)|아까\s*(?:말한|이야기한)|그럼)",
    re.IGNORECASE,
)
_REPLY_BLOCK_RE = re.compile(r"^\[답장한 메시지[^\]]*\]:\s*(.+)$")

_WEBPAGE_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
_YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
_IGNORED_URL_HOSTS = (
    "tenor.com", "giphy.com", "klipy.", "cdn.discordapp.com", "media.discordapp.net",
    "discord.com", "discordapp.com", "i.ytimg.com", "ytimg.com",
)
_IGNORED_URL_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".svg",
    ".mp4", ".mov", ".webm", ".avi", ".mp3", ".wav", ".ogg", ".flac",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".apk", ".pdf",
)

_CACHE: OrderedDict[str, tuple[float, SearchBundle]] = OrderedDict()
_PAGE_CACHE: OrderedDict[str, tuple[float, dict[str, str] | None]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_LIMIT = 128
_PAGE_CACHE_LIMIT = 64
_MAX_WEBPAGE_BYTES = 250_000
_KST = timezone(timedelta(hours=9))

# 한국 주요 도시 및 세계 주요 도시 좌표 테이블 (Open-Meteo 지오코딩 한국어 약칭 누락·동명이인 보완)
_CITY_COORDS: dict[str, tuple[str, float, float, str]] = {
    "서울": ("서울", 37.5665, 126.9780, "Asia/Seoul"),
    "서울시": ("서울", 37.5665, 126.9780, "Asia/Seoul"),
    "강남": ("서울 강남", 37.4979, 127.0276, "Asia/Seoul"),
    "홍대": ("서울 마포", 37.5563, 126.9237, "Asia/Seoul"),
    "잠실": ("서울 송파", 37.5133, 127.1001, "Asia/Seoul"),
    "여의도": ("서울 영등포", 37.5219, 126.9245, "Asia/Seoul"),
    "명동": ("서울 중구", 37.5636, 126.9826, "Asia/Seoul"),
    "성수": ("서울 성동", 37.5446, 127.0557, "Asia/Seoul"),
    "인천": ("인천", 37.4563, 126.7052, "Asia/Seoul"),
    "부산": ("부산", 35.1796, 129.0756, "Asia/Seoul"),
    "해운대": ("부산 해운대", 35.1631, 129.1636, "Asia/Seoul"),
    "서면": ("부산 서면", 35.1578, 129.0591, "Asia/Seoul"),
    "대구": ("대구", 35.8714, 128.6014, "Asia/Seoul"),
    "대전": ("대전", 36.3504, 127.3845, "Asia/Seoul"),
    "광주": ("광주", 35.1595, 126.8526, "Asia/Seoul"),
    "울산": ("울산", 35.5384, 129.3114, "Asia/Seoul"),
    "세종": ("세종", 36.4801, 127.2890, "Asia/Seoul"),
    "수원": ("수원", 37.2636, 127.0286, "Asia/Seoul"),
    "성남": ("성남", 37.4201, 127.1262, "Asia/Seoul"),
    "분당": ("성남 분당", 37.3827, 127.1189, "Asia/Seoul"),
    "판교": ("성남 판교", 37.3948, 127.1112, "Asia/Seoul"),
    "고양": ("고양", 37.6584, 126.8320, "Asia/Seoul"),
    "일산": ("고양 일산", 37.6584, 126.7700, "Asia/Seoul"),
    "용인": ("용인", 37.2411, 127.1776, "Asia/Seoul"),
    "창원": ("창원", 35.2280, 128.6811, "Asia/Seoul"),
    "청주": ("청주", 36.6424, 127.4890, "Asia/Seoul"),
    "전주": ("전주", 35.8242, 127.1480, "Asia/Seoul"),
    "천안": ("천안", 36.8151, 127.1139, "Asia/Seoul"),
    "제주": ("제주", 33.4996, 126.5312, "Asia/Seoul"),
    "제주도": ("제주", 33.4996, 126.5312, "Asia/Seoul"),
    "서귀포": ("서귀포", 33.2541, 126.5601, "Asia/Seoul"),
    "춘천": ("춘천", 37.8813, 127.7298, "Asia/Seoul"),
    "강릉": ("강릉", 37.7519, 128.8761, "Asia/Seoul"),
    "원주": ("원주", 37.3422, 127.9202, "Asia/Seoul"),
    "속초": ("속초", 38.2070, 128.5918, "Asia/Seoul"),
    "포항": ("포항", 36.0190, 129.3435, "Asia/Seoul"),
    "경주": ("경주", 35.8562, 129.2247, "Asia/Seoul"),
    "안동": ("안동", 36.5684, 128.7294, "Asia/Seoul"),
    "여수": ("여수", 34.7604, 127.6622, "Asia/Seoul"),
    "순천": ("순천", 34.9506, 127.4872, "Asia/Seoul"),
    "목포": ("목포", 34.8118, 126.3922, "Asia/Seoul"),
    "군산": ("군산", 35.9677, 126.7366, "Asia/Seoul"),
    "평택": ("평택", 36.9921, 127.1129, "Asia/Seoul"),
    "화성": ("화성", 37.1995, 126.8312, "Asia/Seoul"),
    "부천": ("부천", 37.5034, 126.7660, "Asia/Seoul"),
    "안산": ("안산", 37.3219, 126.8309, "Asia/Seoul"),
    "김해": ("김해", 35.2285, 128.8894, "Asia/Seoul"),
    "진주": ("진주", 35.1802, 128.1076, "Asia/Seoul"),
    "도쿄": ("도쿄", 35.6762, 139.6503, "Asia/Tokyo"),
    "오사카": ("오사카", 34.6937, 135.5023, "Asia/Tokyo"),
    "교토": ("교토", 35.0116, 135.7681, "Asia/Tokyo"),
    "후쿠오카": ("후쿠오카", 33.5902, 130.4017, "Asia/Tokyo"),
    "삿포로": ("삿포로", 43.0618, 141.3545, "Asia/Tokyo"),
    "베이징": ("베이징", 39.9042, 116.4074, "Asia/Shanghai"),
    "상하이": ("상하이", 31.2304, 121.4737, "Asia/Shanghai"),
    "홍콩": ("홍콩", 22.3193, 114.1694, "Asia/Hong_Kong"),
    "타이베이": ("타이베이", 25.0330, 121.5654, "Asia/Taipei"),
    "방콕": ("방콕", 13.7563, 100.5018, "Asia/Bangkok"),
    "싱가포르": ("싱가포르", 1.3521, 103.8198, "Asia/Singapore"),
    "하노이": ("하노이", 21.0285, 105.8542, "Asia/Bangkok"),
    "다낭": ("다낭", 16.0544, 108.2022, "Asia/Bangkok"),
    "뉴욕": ("뉴욕", 40.7128, -74.0060, "America/New_York"),
    "로스앤젤레스": ("로스앤젤레스", 34.0522, -118.2437, "America/Los_Angeles"),
    "샌프란시스코": ("샌프란시스코", 37.7749, -122.4194, "America/Los_Angeles"),
    "런던": ("런던", 51.5072, -0.1276, "Europe/London"),
    "파리": ("파리", 48.8566, 2.3522, "Europe/Paris"),
    "베를린": ("베를린", 52.5200, 13.4050, "Europe/Berlin"),
    "로마": ("로마", 41.9028, 12.4964, "Europe/Rome"),
    "시드니": ("시드니", -33.8688, 151.2093, "Australia/Sydney"),
    "토론토": ("토론토", 43.6532, -79.3832, "America/Toronto"),
    "밴쿠버": ("밴쿠버", 49.2827, -123.1207, "America/Vancouver"),
}

_WMO_WEATHER_KO: dict[int, str] = {
    0: "맑음",
    1: "대체로 맑음",
    2: "구름 조금",
    3: "흐림",
    45: "안개",
    48: "서리 안개",
    51: "가벼운 이슬비",
    53: "이슬비",
    55: "짙은 이슬비",
    56: "약한 얼어붙는 이슬비",
    57: "얼어붙는 이슬비",
    61: "약한 비",
    63: "비",
    65: "강한 비",
    66: "약한 어는 비",
    67: "강한 어는 비",
    71: "약한 눈",
    73: "눈",
    75: "강한 눈",
    77: "싸락눈",
    80: "약한 소나기",
    81: "소나기",
    82: "강한 소나기",
    85: "약한 눈보라",
    86: "강한 눈보라",
    95: "천둥번개",
    96: "약한 우박 동반 천둥번개",
    99: "우박 동반 천둥번개",
}

_CURRENCIES: tuple[tuple[str, str, int, str], ...] = (
    (r"달러|미국\s*달러|usd", "USD", 1, "달러"),
    (r"엔화|일본\s*엔|jpy|\d+(?:\.\d+)?\s*(?:만\s*)?엔(?:\b|[\s,?.!은는이가를의]|환율|얼마|짜리)", "JPY", 100, "엔"),
    (r"유로|eur", "EUR", 1, "유로"),
    (r"위안|중국\s*위안|cny", "CNY", 1, "위안"),
    (r"파운드|영국\s*파운드|gbp", "GBP", 1, "파운드"),
    (r"홍콩\s*달러|hkd", "HKD", 1, "홍콩달러"),
    (r"대만\s*달러|twd", "TWD", 1, "대만달러"),
    (r"호주\s*달러|aud", "AUD", 1, "호주달러"),
    (r"캐나다\s*달러|cad", "CAD", 1, "캐나다달러"),
    (r"싱가포르\s*달러|sgd", "SGD", 1, "싱가포르달러"),
    (r"바트|태국\s*바트|thb", "THB", 1, "바트"),
    (r"베트남\s*동|vnd", "VND", 100, "동"),
)


@dataclass(frozen=True)
class SearchBundle:
    context: str
    sources: list[tuple[str, str]]
    engines: list[str]
    items: list[dict[str, str]]


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                headers=_DEFAULT_HEADERS,
            )
        return _HTTP_CLIENT


def close_search_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:
                pass
            _HTTP_CLIENT = None


def _http_post(url: str, **kwargs) -> httpx.Response:
    if httpx.post is not _ORIGINAL_HTTPX_POST:
        return httpx.post(url, **kwargs)
    return _get_http_client().post(url, **kwargs)


def _http_get(url: str, **kwargs) -> httpx.Response:
    if httpx.get is not _ORIGINAL_HTTPX_GET:
        return httpx.get(url, **kwargs)
    return _get_http_client().get(url, **kwargs)


def _split_env_keys(env_name: str) -> list[str]:
    keys = [item.strip() for item in os.getenv(env_name, "").split(",") if item.strip()]
    for idx in range(2, 10):
        for suffix in (str(idx), f"_{idx}"):
            keys.extend(item.strip() for item in os.getenv(f"{env_name}{suffix}", "").split(",") if item.strip())
    return list(dict.fromkeys(keys))


def _user_text(text: str) -> str:
    """[답장한 메시지 …], 이모지·첨부 안내 같은 부가 줄을 빼고 사용자가 직접 친 글만 남깁니다."""
    lines = [
        line.strip()
        for line in (text or "").splitlines()
        if line.strip() and not line.lstrip().startswith("[") and not line.startswith(_META_PREFIXES)
    ]
    return " ".join(lines)


def _extract_reply_text(text: str) -> str:
    for line in (text or "").splitlines():
        m = _REPLY_BLOCK_RE.match(line.strip())
        if m:
            return m.group(1).strip()
    return ""


def has_explicit_search_cue(text: str) -> bool:
    """사용자가 명시적으로 웹 검색/최신 뉴스/날씨 등을 요청했는지 확인한다."""
    normalized = re.sub(r"\s+", " ", _user_text(text)).casefold()
    if not normalized:
        return False
    return (
        any(term in normalized for term in _EXPLICIT_TERMS)
        or bool(_FX_PATTERN.search(normalized))
        or bool(_WEATHER_PATTERN.search(normalized))
    )


def needs_search(text: str) -> bool:
    """이 메시지를 검색해야 하는지 판단합니다. True면 검색하고, 답변 온도도 낮추고, 답변 후 숫자 검증까지 합니다."""
    normalized = re.sub(r"\s+", " ", _user_text(text)).casefold()
    if not normalized:
        return False
    if has_explicit_search_cue(text):
        return True
    if _SMALL_TALK.match(normalized):
        return False
    if _PERSONAL_DATE_MEMORY.match(normalized):
        return False
    if _PERSONAL_START.match(normalized):
        return False
    if any(term in normalized for term in _FACT_TERMS):
        return True
    if _PUBLIC_QUESTION.search(normalized):
        return True
    if re.search(r"[가-힣a-z0-9]{2,}(?:에 대해|에 대해서)\s*(?:알려|설명|정리)", normalized):
        return True
    reply_body = _extract_reply_text(text)
    if reply_body and re.search(r"(?:진짜야|진짜임|실화야|사실이야|맞아|맞는\s*(?:말|얘기)|확실해)", normalized):
        reply_lower = re.sub(r"\s+", " ", reply_body).strip().casefold()
        if reply_lower and not _SMALL_TALK.match(reply_lower) and not _PERSONAL_START.match(reply_lower):
            if needs_search(reply_body) or len(reply_lower) >= 6:
                return True
    return False


def prepare_search_query(text: str) -> str:
    """검색어를 다듬습니다. 멘션, URL, "플레타야/저기/혹시" 같은 부르는 말, 디스코드 부가 줄을 지웁니다."""
    query = re.sub(r"<@!?\d+>|<@&\d+>|@everyone|@here|https?://\S+", " ", _user_text(text))
    query = re.sub(r"^(?:(?:플레타|플레타야|야야|저기|혹시)[,!\s]+)+", "", query.strip(), flags=re.IGNORECASE)
    query = re.sub(r"\s+", " ", query).strip()
    return query[:240]


def _is_deictic_followup(query: str) -> bool:
    cleaned = re.sub(r"[?!.~,\s]+", " ", (query or "")).strip()
    if not cleaned:
        return True
    if _DEICTIC_OR_REFERENTIAL.search(cleaned):
        return True
    cue_only = re.sub(
        r"(?:웹에서|인터넷에서|다시|자세히|좀|더|한번|지금|방금|검색(?:해서|해\s*)?(?:알려줘|봐줘|줘|봐|해)?|"
        r"찾아(?:봐줘|봐|줘)?|조사해줘|알려줘|설명해줘|요약해줘|정리해줘|진짜야|사실이야|맞아)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return len(cue_only) <= 2


def looks_like_search_followup(text: str) -> bool:
    base = prepare_search_query(text)
    if _extract_reply_text(text) and _is_deictic_followup(base):
        return True
    return _is_deictic_followup(base)


def contextualize_search_query(text: str, recent_history: list | None = None) -> str:
    """답장 메시지나 직전 대화를 참고해 지시어('이거/그거')만 있는 검색 질문을 구체화합니다.

    완전한 독립 질문("엔비디아 CEO 누구야?")은 원본 문자열과 동일하면 text 그대로 돌려줘 기존 동작과 호환합니다.
    """
    base = prepare_search_query(text)
    user_line = _user_text(text)
    raw_stripped = (text or "").strip()

    if not _is_deictic_followup(base):
        # 독립 질문은 기존과 동일하게 처리 (호출자가 원문 그대로 넘겼다면 원문 유지)
        return raw_stripped if base == raw_stripped else base

    reply_body = _extract_reply_text(text)
    if reply_body:
        clean_reply = re.sub(r"<@!?\d+>|<@&\d+>|@everyone|@here|https?://\S+", " ", reply_body)
        clean_reply = re.sub(r"\s+", " ", clean_reply).strip()
        if clean_reply and len(clean_reply) >= 2:
            # 사용자가 덧붙인 구체 의도(뉴스/환율/날씨/가격/언제/누구 등)가 있으면 함께 결합
            extra = re.sub(
                r"(?:이거|그거|저거|이것|이게|저게|좀|웹에서|인터넷에서|"
                r"검색(?:해서|해\s*)?(?:알려줘|봐줘|줘|봐|해)?|"
                r"찾아(?:봐줘|봐|줘)?|조사해\s*줘|알려\s*줘|설명해\s*줘|요약해\s*줘|"
                r"팩트체크(?:해줘)?|[?？!.])",
                "",
                base,
                flags=re.IGNORECASE,
            ).strip()
            combined = f"{clean_reply[:160]} {extra}".strip() if extra else clean_reply[:200]
            return combined[:240]

    if recent_history:
        for row in reversed(recent_history):
            row_role = row.get("role") if isinstance(row, dict) else row["role"]
            if row_role != "user":
                continue
            prev_content = (row.get("content") if isinstance(row, dict) else row["content"]) or ""
            prev_clean = prepare_search_query(prev_content)
            if not prev_clean or _SMALL_TALK.match(prev_clean.casefold()) or _is_deictic_followup(prev_clean):
                continue
            return f"{prev_clean[:120]} {base}".strip()[:240]

    return raw_stripped if user_line == raw_stripped else (base or raw_stripped[:240])


def _clean_engine_keywords(query: str) -> str:
    """엔진 검색 효율을 높이기 위해 한국어 종결어미·명령어를 덜어낸 핵심 키워드를 만듭니다."""
    q = prepare_search_query(query) or (query or "").strip()
    q = re.sub(
        r"(?:\s*(?:에\s*대해(?:서)?|관련\s*(?:해서)?))?"
        r"\s*(?:자세히\s*)?(?:웹에서|인터넷에서)?\s*"
        r"(?:검색(?:해서|해\s*)?(?:알려줘|봐줘|줘|봐|해)?|찾아(?:봐줘|봐|줘)|조사해\s*줘|알려\s*줘|설명해\s*줘|정리해\s*줘)[?？!.\s]*$",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip()
    q = re.sub(
        r"\s*(?:은|는|이|가)?\s*(?:누구|무엇|뭐|어디|언제|어떻게|왜|얼마)(?:야|이야|예요|에요|인가요|인지|였어|됐어|함|임)?[?？!.\s]*$",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip()
    q = re.sub(r"[?？!]+$", "", q).strip()
    return q or (query or "").strip()


def _wiki_query_variants(query: str) -> list[str]:
    core = _clean_engine_keywords(query)
    variants: list[str] = []
    # 개념/질문 꼬리표 추가 제거 (예: "광합성 원리" -> "광합성", "아이폰 16 스펙" -> "아이폰 16")
    entity = re.sub(
        r"(?:\s*(?:원리|정의|뜻|의미|스펙|사양|특징|정보|역사|경력|업적|차이|비교|장단점|정책|전망|출생|사망|태어난\s*해|태어났어|언제\s*태어났))+"
        r"[?？!.\s]*$",
        "",
        core,
        flags=re.IGNORECASE,
    ).strip()
    entity = re.sub(r"^(?:오늘|어제|내일|요즘|최근|지금)\s+", "", entity).strip()
    entity = re.sub(r"(?:은|는|이|가|의|란|이란)$", "", entity).strip()
    if entity and entity not in variants:
        variants.append(entity)
    if core and core not in variants:
        variants.append(core)
    return variants[:2]


def _public_url(url: str) -> str | None:
    """공개 인터넷 주소만 통과시킵니다. localhost·내부 IP 같은 주소는 출처로 쓰지 않습니다."""
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in ("http", "https") or not hostname or parsed.username or parsed.password:
            return None
        if hostname in ("localhost",) or hostname.endswith((".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(hostname).is_global:
                return None
        except ValueError:
            pass
        return url
    except (ValueError, TypeError):
        return None


def _is_safe_public_host(url: str) -> str | None:
    """URL 형식 검사 + DNS 조회 결과까지 모두 공인 IP인지 검증합니다(SSRF 방어)."""
    safe_url = _public_url(url)
    if not safe_url:
        return None
    hostname = (urlparse(safe_url).hostname or "").lower().rstrip(".")
    try:
        addr_info = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if not addr_info:
        return None
    for entry in addr_info:
        ip_str = entry[4][0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return None
        if not ip_obj.is_global:
            return None
    return safe_url


def _source_score(
    url: str,
    api_score: object,
    title: str = "",
    snippet: str = "",
    query: str = "",
) -> float:
    """출처 신뢰도와 질의 관련성을 합산한 점수를 계산합니다."""
    host = (urlparse(url).hostname or "").lower()
    if host.endswith((".go.kr", ".ac.kr", ".gov", ".edu")) or host in ("go.kr", "ac.kr") or host.endswith("who.int"):
        domain_weight = 0.25
    elif (
        host.endswith((".or.kr", ".org"))
        or host.endswith(("britannica.com", "wikipedia.org", "open-meteo.com", "open.er-api.com", "yna.co.kr", "yonhapnews.co.kr"))
    ):
        domain_weight = 0.14
    elif any(tag in host for tag in ("blog.", "tistory.", "namu.wiki", "fandom.com", "kin.naver.com")):
        domain_weight = -0.20
    else:
        domain_weight = 0.0

    relevance = float(api_score) if isinstance(api_score, (int, float)) and not isinstance(api_score, bool) else 0.0
    score = domain_weight + max(0.0, min(1.0, relevance))

    if query:
        q_tokens = [tok for tok in re.findall(r"[가-힣a-z0-9]{2,}", query.casefold()) if tok not in {"누구", "무엇", "알려줘", "검색"}]
        if q_tokens:
            haystack = f"{title} {snippet}".casefold()
            matched = sum(1 for tok in q_tokens if tok in haystack)
            score += 0.12 * (matched / len(q_tokens))
    return score


def _get_cached_bundle(query: str) -> SearchBundle | None:
    with _CACHE_LOCK:
        cached = _CACHE.get(query)
        if not cached:
            return None
        expires_at, bundle = cached
        if expires_at <= time.monotonic():
            del _CACHE[query]
            return None
        _CACHE.move_to_end(query)
        return SearchBundle(
            context=bundle.context,
            sources=list(bundle.sources),
            engines=list(bundle.engines),
            items=[dict(it) for it in bundle.items],
        )


def _set_cached_bundle(query: str, bundle: SearchBundle, ttl: int) -> None:
    with _CACHE_LOCK:
        _CACHE[query] = (time.monotonic() + ttl, bundle)
        _CACHE.move_to_end(query)
        while len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


def _strip_html_tags(text: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", text or "")
    return " ".join(unescape(no_tags).split())


def _format_pubdate(raw_date: str | None) -> str:
    val = (raw_date or "").strip()
    if not val:
        return ""
    # ISO date prefix
    m = re.match(r"(\d{4}-\d{2}-\d{2})", val)
    if m:
        return m.group(1)
    try:
        dt = parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_KST).strftime("%Y-%m-%d %H:%M KST")
    except (TypeError, ValueError):
        return val[:20]


def _search_tavily(query: str, is_news: bool = False) -> list[dict[str, object]]:
    keys = _split_env_keys("TAVILY_API_KEY")
    if not keys:
        return []
    payload_body: dict[str, object] = {
        "query": query,
        "search_depth": "basic",
        "max_results": 6,
        "topic": "news" if is_news else "general",
    }
    if is_news:
        payload_body["days"] = 7

    for key in keys:
        try:
            response = _http_post(
                TAVILY_SEARCH_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload_body,
                timeout=12.0,
            )
            if response.status_code in (401, 402, 429, 432, 433):
                continue
            response.raise_for_status()
            payload = response.json()
            results = payload.get("results", []) if isinstance(payload, dict) else []
            if isinstance(results, list):
                out = []
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    out.append({
                        "url": item.get("url", ""),
                        "title": str(item.get("title") or "검색 결과"),
                        "snippet": str(item.get("content") or ""),
                        "score": item.get("score"),
                        "published_at": _format_pubdate(item.get("published_date")),
                        "engine": "Tavily",
                    })
                return out
        except (httpx.HTTPError, ValueError, TypeError):
            continue
    return []


def _search_naver(query: str, is_news: bool = False) -> list[dict[str, object]]:
    client_id = (os.getenv("NAVER_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("NAVER_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        return []

    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
    }
    endpoints = [(NAVER_NEWS_URL, "Naver 뉴스"), (NAVER_ENCYC_URL, "Naver 백과")] if is_news else [
        (NAVER_ENCYC_URL, "Naver 백과"), (NAVER_WEB_URL, "Naver 웹"), (NAVER_NEWS_URL, "Naver 뉴스")
    ]
    out: list[dict[str, object]] = []
    for url, engine_name in endpoints[:2]:
        try:
            resp = _http_get(
                url,
                headers=headers,
                params={"query": query[:100], "display": 4, "sort": "sim" if "news" not in url else "date"},
                timeout=8.0,
            )
            if not resp.is_success:
                continue
            items = (resp.json() or {}).get("items", [])
            if not isinstance(items, list):
                continue
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                out.append({
                    "url": item.get("originallink") or item.get("link") or "",
                    "title": _strip_html_tags(item.get("title", "")) or "Naver 검색 결과",
                    "snippet": _strip_html_tags(item.get("description", "")),
                    "score": max(0.3, 0.78 - idx * 0.08),
                    "published_at": _format_pubdate(item.get("pubDate")),
                    "engine": engine_name,
                })
        except (httpx.HTTPError, ValueError, TypeError):
            continue
    return out


def _detect_cities(query: str, limit: int = 3) -> list[tuple[str, float, float, str]]:
    cleaned = re.sub(r"\s+", " ", query)
    found: list[tuple[int, tuple[str, float, float, str]]] = []
    seen_labels: set[str] = set()
    # 긴 이름 우선 매칭으로 "제주도"·"제주" 등의 중복/부분 매칭 방지
    for city in sorted(_CITY_COORDS, key=len, reverse=True):
        idx = cleaned.find(city)
        if idx == -1:
            continue
        info = _CITY_COORDS[city]
        if info[0] in seen_labels:
            continue
        seen_labels.add(info[0])
        found.append((idx, info))
    if found:
        found.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in found[:limit]]

    # 사전 테이블에 없으면 Open-Meteo 지오코딩 시도 (도시/지역명 후보 추출)
    stripped = re.sub(
        r"(?:오늘|내일|모레|이번\s*주|지금|현재|날씨|기온|온도|비\s*와|비와|눈\s*와|눈와|"
        r"강수\s*확률|미세먼지|일기예보|어때|비교|알려줘|알려|어떨까|춥나|덥나|weather|forecast|[?？!.])",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    candidate = " ".join(stripped.split())
    candidate = re.sub(r"(?:의|에|은|는|이|가)$", "", candidate).strip()
    if 2 <= len(candidate) <= 30:
        try:
            resp = _http_get(
                OPEN_METEO_GEOCODE_URL,
                params={"name": candidate, "count": 5, "language": "ko", "format": "json"},
                timeout=6.0,
            )
            if resp.is_success:
                results = (resp.json() or {}).get("results") or []
                if isinstance(results, list) and results:
                    best = max(
                        results,
                        key=lambda r: (
                            1 if r.get("country_code") == "KR" else 0,
                            r.get("population") or 0,
                        ),
                    )
                    label = best.get("name") or candidate
                    if best.get("country") and best.get("country_code") != "KR":
                        label = f"{label} ({best['country']})"
                    return [(
                        label,
                        float(best["latitude"]),
                        float(best["longitude"]),
                        str(best.get("timezone") or "Asia/Seoul"),
                    )]
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            pass
    return [_CITY_COORDS["서울"]] if _WEATHER_PATTERN.search(query) else []


def _detect_city(query: str) -> tuple[str, float, float, str] | None:
    cities = _detect_cities(query, limit=1)
    return cities[0] if cities else None


def _search_weather(query: str) -> list[dict[str, object]]:
    cities = _detect_cities(query, limit=3)
    if not cities:
        return []
    out: list[dict[str, object]] = []
    now_label = datetime.now(_KST).strftime("%Y-%m-%d %H:%M KST")
    for idx, (label, lat, lon, tz) in enumerate(cities):
        try:
            resp = _http_get(
                OPEN_METEO_FORECAST_URL,
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum",
                    "timezone": tz,
                    "forecast_days": 3,
                },
                timeout=8.0,
            )
            if not resp.is_success:
                continue
            data = resp.json()
            cur = data.get("current") or {}
            daily = data.get("daily") or {}
            temp = cur.get("temperature_2m")
            feels = cur.get("apparent_temperature")
            humidity = cur.get("relative_humidity_2m")
            wind = cur.get("wind_speed_10m")
            precip = cur.get("precipitation")
            wmo = _WMO_WEATHER_KO.get(cur.get("weather_code"), "정보 있음")

            lines = [
                f"{label} 현재 날씨: {wmo}, 기온 {temp}°C (체감 {feels}°C), 습도 {humidity}%, 강수량 {precip}mm, 풍속 {wind}km/h."
            ]
            times = daily.get("time") or []
            tmax = daily.get("temperature_2m_max") or []
            tmin = daily.get("temperature_2m_min") or []
            pop = daily.get("precipitation_probability_max") or []
            dwmo = daily.get("weather_code") or []
            day_names = ["오늘", "내일", "모레"]
            for i in range(min(3, len(times))):
                day_tag = day_names[i] if i < len(day_names) else times[i]
                d_desc = _WMO_WEATHER_KO.get(dwmo[i], "맑음") if i < len(dwmo) else ""
                d_min = tmin[i] if i < len(tmin) else "-"
                d_max = tmax[i] if i < len(tmax) else "-"
                d_pop = pop[i] if i < len(pop) else "-"
                lines.append(f"{day_tag}({times[i]}): {d_desc}, 최저 {d_min}°C / 최고 {d_max}°C, 강수확률 {d_pop}%")

            out.append({
                "url": f"https://open-meteo.com/en/docs#latitude={lat:.4f}&longitude={lon:.4f}",
                "title": f"{label} 실시간 날씨 및 3일 예보 (Open-Meteo)",
                "snippet": " | ".join(lines)[:700],
                "score": max(0.85, 0.96 - idx * 0.02),
                "published_at": now_label,
                "engine": "Open-Meteo",
            })
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            continue
    return out


def _search_exchange_rate(query: str) -> list[dict[str, object]]:
    try:
        resp = _http_get(EXCHANGE_RATE_URL, timeout=8.0)
        if not resp.is_success:
            return []
        data = resp.json()
        rates = data.get("rates") or {}
        krw = rates.get("KRW")
        if not isinstance(krw, (int, float)) or krw <= 0:
            return []
        updated = _format_pubdate(data.get("time_last_update_utc"))

        parts = []
        # 주요 통화 기준 환율
        major = [("USD", 1, "달러"), ("JPY", 100, "엔"), ("EUR", 1, "유로"), ("CNY", 1, "위안"), ("GBP", 1, "파운드")]
        for code, unit, ko_name in major:
            r = rates.get(code)
            if isinstance(r, (int, float)) and r > 0:
                krw_val = (krw / r) * unit
                parts.append(f"{unit}{ko_name}({code}) = {krw_val:,.2f}원")

        # 사용자가 "100달러", "5만엔", "1만5000엔", "25유로"처럼 특정 금액을 물어보면 모두 계산해 넣어줍니다.
        calc_parts = []
        seen_calcs: set[str] = set()
        for conv_match in re.finditer(
            r"(?:(\d+(?:,\d+)*(?:\.\d+)?)\s*만\s*(\d+(?:,\d+)*)?|(\d+(?:,\d+)*(?:\.\d+)?))\s*(달러|엔화|엔|유로|위안|파운드|홍콩달러|대만달러|호주달러|캐나다달러|싱가포르달러|바트|동|usd|jpy|eur|cny|gbp)",
            query,
            re.IGNORECASE,
        ):
            if conv_match.group(1):
                raw_num = float(conv_match.group(1).replace(",", "")) * 10000
                if conv_match.group(2):
                    raw_num += float(conv_match.group(2).replace(",", ""))
            else:
                raw_num = float(conv_match.group(3).replace(",", ""))
            token = conv_match.group(4)
            _token_map = {
                "달러": ("USD", "달러"), "usd": ("USD", "달러"),
                "엔화": ("JPY", "엔"), "엔": ("JPY", "엔"), "jpy": ("JPY", "엔"),
                "유로": ("EUR", "유로"), "eur": ("EUR", "유로"),
                "위안": ("CNY", "위안"), "cny": ("CNY", "위안"),
                "파운드": ("GBP", "파운드"), "gbp": ("GBP", "파운드"),
                "홍콩달러": ("HKD", "홍콩달러"), "대만달러": ("TWD", "대만달러"),
                "호주달러": ("AUD", "호주달러"), "캐나다달러": ("CAD", "캐나다달러"),
                "싱가포르달러": ("SGD", "SGD"), "바트": ("THB", "바트"), "동": ("VND", "동"),
            }
            mapped = _token_map.get(token.casefold())
            if mapped:
                target_code, target_name = mapped
                if target_code == "SGD":
                    target_name = "싱가포르달러"
            else:
                target_code, target_name = None, token
                for pat, code, _u, ko_name in _CURRENCIES:
                    if re.search(pat, conv_match.group(0), re.IGNORECASE):
                        target_code, target_name = code, ko_name
                        break
            if target_code and isinstance(rates.get(target_code), (int, float)) and rates[target_code] > 0:
                calc_key = f"{raw_num}:{target_code}"
                if calc_key in seen_calcs:
                    continue
                seen_calcs.add(calc_key)
                converted = (krw / rates[target_code]) * raw_num
                calc_parts.append(f"[계산] {raw_num:g}{target_name}({target_code}) ≈ {converted:,.0f}원")

        all_parts = calc_parts + parts
        return [{
            "url": "https://open.er-api.com/v6/latest/USD",
            "title": "실시간 주요 통화 대 원화(KRW) 환율",
            "snippet": f"매매기준 추정 환율: {', '.join(all_parts)} (기준시각: {updated or '최신'})"[:700],
            "score": 0.96,
            "published_at": updated,
            "engine": "ExchangeRate",
        }]
    except (httpx.HTTPError, ValueError, TypeError, ZeroDivisionError):
        return []


def _search_google_news_rss(query: str) -> list[dict[str, object]]:
    news_q = _clean_engine_keywords(query)
    if not news_q:
        return []
    try:
        resp = _http_get(
            GOOGLE_NEWS_RSS_URL,
            params={"q": news_q[:120], "hl": "ko", "gl": "KR", "ceid": "KR:ko"},
            timeout=8.0,
        )
        if not resp.is_success:
            return []
        raw_bytes = resp.content if isinstance(resp.content, (bytes, bytearray)) and resp.content else resp.text.encode("utf-8", errors="ignore")
        head = raw_bytes[:500].upper()
        if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
            return []
        root = ET.fromstring(raw_bytes)
        items = root.findall(".//item")[:6]
        out: list[dict[str, object]] = []
        for idx, item in enumerate(items):
            link = (item.findtext("link") or "").strip()
            title = _strip_html_tags(item.findtext("title") or "")
            source_name = _strip_html_tags(item.findtext("source") or "")
            pub_date = _format_pubdate(item.findtext("pubDate"))
            desc_clean = _strip_html_tags(item.findtext("description") or "")
            snippet_parts = []
            if source_name:
                snippet_parts.append(f"매체: {source_name}")
            if pub_date:
                snippet_parts.append(f"시각: {pub_date}")
            if desc_clean and desc_clean != title:
                snippet_parts.append(desc_clean[:350])
            else:
                snippet_parts.append(title)
            out.append({
                "url": link,
                "title": title or "Google 뉴스",
                "snippet": " | ".join(snippet_parts)[:700],
                "score": max(0.35, 0.78 - idx * 0.06),
                "published_at": pub_date,
                "engine": "Google News",
            })
        return out
    except (httpx.HTTPError, ET.ParseError, ValueError, TypeError):
        return []


def _search_wikipedia(query: str, lang: str = "ko") -> list[dict[str, object]]:
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    variants = _wiki_query_variants(query)
    if not variants:
        return []

    seen_urls: set[str] = set()
    out: list[dict[str, object]] = []
    for search_term in variants:
        try:
            resp = _http_get(
                api_url,
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": search_term[:100],
                    "gsrlimit": 3,
                    "prop": "extracts|info",
                    "exintro": 1,
                    "explaintext": 1,
                    "exchars": 650,
                    "inprop": "url",
                    "format": "json",
                    "utf8": 1,
                },
                timeout=7.0,
            )
            if not resp.is_success:
                continue
            pages_dict = ((resp.json() or {}).get("query") or {}).get("pages") or {}
            if not isinstance(pages_dict, dict):
                continue
            pages = sorted(pages_dict.values(), key=lambda p: p.get("index", 99) if isinstance(p, dict) else 99)
            term_tokens = [tok.casefold() for tok in re.findall(r"[가-힣a-z0-9]{2,}", search_term)]
            for idx, page in enumerate(pages):
                if not isinstance(page, dict):
                    continue
                url = str(page.get("fullurl") or "")
                title = str(page.get("title") or "")
                extract = " ".join(str(page.get("extract") or "").split())
                if not url or not extract or url in seen_urls:
                    continue
                # 제목이나 본문에 핵심 검색어가 거의 안 겹치면 엉뚱한 문서이므로 제외
                haystack = f"{title} {extract[:250]}".casefold()
                if term_tokens and not any(tok in haystack for tok in term_tokens):
                    continue
                exact_match = title.casefold().strip() == search_term.casefold().strip()
                paren_match = re.search(r"\(([^)]+)\)", title)
                disambig_penalty = 0.0
                if paren_match:
                    paren_words = [w.casefold() for w in re.findall(r"[가-힣a-z0-9]{2,}", paren_match.group(1))]
                    if paren_words and not any(w in query.casefold() for w in paren_words):
                        # 정확 일치 문서가 이미 있으면 엉뚱한 동음이의(미사일/군함 등) 스킵
                        if any(it.get("exact_match") for it in out):
                            continue
                        disambig_penalty = 0.22
                title_bonus = 0.20 if exact_match else (0.12 if any(tok in title.casefold() for tok in term_tokens) else 0.0)
                seen_urls.add(url)
                out.append({
                    "url": url,
                    "title": f"{title} ({lang.upper()} 위키백과)",
                    "snippet": extract[:700],
                    "score": min(0.95, max(0.32, 0.74 - idx * 0.08 + title_bonus - disambig_penalty)),
                    "published_at": "",
                    "engine": f"Wikipedia({lang})",
                    "exact_match": exact_match,
                })
            if out:
                break
        except (httpx.HTTPError, ValueError, TypeError):
            continue
    return out


def _search_duckduckgo_ia(query: str) -> list[dict[str, object]]:
    term = _clean_engine_keywords(query)
    if not term:
        return []
    try:
        resp = _http_get(
            DDG_IA_URL,
            params={"q": term[:150], "format": "json", "no_html": 1, "skip_disambig": 1},
            timeout=6.0,
        )
        if not resp.is_success or not resp.text.strip():
            return []
        data = resp.json()
        if not isinstance(data, dict):
            return []
        abstract = " ".join(str(data.get("AbstractText") or "").split())
        abstract_url = str(data.get("AbstractURL") or "")
        heading = str(data.get("Heading") or term)
        out: list[dict[str, object]] = []
        if abstract and abstract_url:
            out.append({
                "url": abstract_url,
                "title": f"{heading} (DuckDuckGo 요약)",
                "snippet": abstract[:700],
                "score": 0.72,
                "published_at": "",
                "engine": "DuckDuckGo IA",
            })
        return out
    except (httpx.HTTPError, ValueError, TypeError):
        return []


def search_web_details(query: str) -> SearchBundle | None:
    """여러 검색 엔진을 조합해 근거 자료·출처 목록·사용 엔진 정보를 반환합니다."""
    search_query = prepare_search_query(query)
    if not search_query:
        return None
    cache_key = search_query.casefold()
    cached = _get_cached_bundle(cache_key)
    if cached:
        return cached

    is_weather = bool(_WEATHER_PATTERN.search(search_query))
    is_fx = bool(_FX_PATTERN.search(search_query))
    is_news = bool(_NEWS_PATTERN.search(search_query))

    candidates: list[dict[str, object]] = []

    # 1) 특수 실시간 도메인 (날씨 / 환율) — 키 없이도 정확한 수치 제공
    if is_weather:
        candidates.extend(_search_weather(search_query))
    if is_fx:
        candidates.extend(_search_exchange_rate(search_query))

    # 2) 유료/키 기반 웹 검색 (Tavily → Naver 선택 API)
    tavily_results = _search_tavily(search_query, is_news=is_news)
    candidates.extend(tavily_results)

    if len(candidates) < 2:
        candidates.extend(_search_naver(search_query, is_news=is_news))

    # 3) 무료 내장 검색 폴백 (Tavily가 없거나 결과가 부족할 때, 또는 뉴스/백과 보강)
    if len(candidates) < 2 and not is_weather and not is_fx:
        if is_news:
            candidates.extend(_search_google_news_rss(search_query))
            if len(candidates) < 3:
                candidates.extend(_search_wikipedia(search_query, lang="ko"))
        else:
            candidates.extend(_search_wikipedia(search_query, lang="ko"))
            if len(candidates) < 2:
                candidates.extend(_search_google_news_rss(search_query))
            if len(candidates) < 2:
                has_ascii = bool(re.search(r"[A-Za-z]{2,}", search_query))
                if has_ascii or not candidates:
                    candidates.extend(_search_wikipedia(search_query, lang="en"))
            if len(candidates) < 2:
                candidates.extend(_search_duckduckgo_ia(search_query))
    elif (is_weather or is_fx) and not tavily_results and len(candidates) == 0:
        candidates.extend(_search_google_news_rss(search_query))

    ranked: list[tuple[float, dict[str, str]]] = []
    seen_urls: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        url = _public_url(str(item.get("url") or ""))
        if not url or url in seen_urls:
            continue
        title = re.sub(r"[\[\]()<>]", " ", str(item.get("title") or "검색 결과"))
        title = " ".join(title.split())[:100]
        snippet = " ".join(str(item.get("snippet") or "").split())[:700]
        if not snippet:
            continue
        published_at = str(item.get("published_at") or "").strip()
        engine = str(item.get("engine") or "Web")
        seen_urls.add(url)
        score = _source_score(url, item.get("score"), title=title, snippet=snippet, query=search_query)
        ranked.append((
            score,
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "published_at": published_at,
                "engine": engine,
            },
        ))

    if not ranked:
        return None

    ranked.sort(key=lambda row: row[0], reverse=True)
    selected = [row[1] for row in ranked[:4]]

    context_blocks = []
    for index, row in enumerate(selected, 1):
        date_tag = f" ({row['published_at']})" if row["published_at"] else ""
        context_blocks.append(f"[{index}] {row['title']}{date_tag}\n출처: {row['url']}\n내용: {row['snippet']}")

    context = "\n\n".join(context_blocks)
    sources = [(row["title"], row["url"]) for row in selected]
    engines = list(dict.fromkeys(row["engine"] for row in selected))
    bundle = SearchBundle(context=context, sources=sources, engines=engines, items=selected)
    ttl = 300 if any(term in cache_key for term in _FRESHNESS_TERMS) or is_weather or is_fx or is_news else 1800
    _set_cached_bundle(cache_key, bundle, ttl)
    return bundle


def search_web(query: str) -> tuple[str, list[tuple[str, str]]] | None:
    """검색해서 (AI에게 줄 근거 자료, 출처 링크 목록)을 돌려줍니다.

    결과에는 [1], [2]처럼 번호를 붙입니다. 모든 검색 엔진이 실패하면 None을 돌려줍니다.
    """
    bundle = search_web_details(query)
    if not bundle:
        return None
    return bundle.context, bundle.sources


# ──────────────────────────────────────────────
# 일반 웹페이지 링크 본문 읽기 (SSRF 방지 + 안전한 HTML 텍스트 추출)
# ──────────────────────────────────────────────

class _ReadableHTMLParser(HTMLParser):
    _SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "nav", "footer", "aside", "header", "form", "button", "select", "option", "menu"}
    _BLOCK_TAGS = {"p", "div", "article", "section", "h1", "h2", "h3", "h4", "li", "br", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.p_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.text_parts: list[str] = []
        self.p_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self.skip_depth += 1
            return
        if tag == "title" and self.skip_depth == 0:
            self.in_title = True
        elif tag == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs if k}
            key = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag == "p" and self.skip_depth == 0:
            self.p_depth += 1
            self.text_parts.append("\n")
            self.p_parts.append("\n")
        elif tag in self._BLOCK_TAGS and self.skip_depth == 0:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
        elif tag == "title":
            self.in_title = False
        elif tag == "p" and self.skip_depth == 0:
            if self.p_depth > 0:
                self.p_depth -= 1
            self.text_parts.append("\n")
            self.p_parts.append("\n")
        elif tag in self._BLOCK_TAGS and self.skip_depth == 0:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)
            if self.p_depth > 0:
                self.p_parts.append(data)


def _is_readable_webpage_url(url: str) -> bool:
    safe = _public_url(url)
    if not safe:
        return False
    parsed = urlparse(safe)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in _YOUTUBE_HOSTS or any(bad in host for bad in _IGNORED_URL_HOSTS):
        return False
    path_lower = (parsed.path or "").lower()
    if any(path_lower.endswith(ext) for ext in _IGNORED_URL_EXTENSIONS):
        return False
    return True


def extract_webpage_urls(text: str, limit: int = 2) -> list[str]:
    if not text:
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for match in _WEBPAGE_URL_RE.finditer(text):
        raw = match.group(0).rstrip(").,!?:;\"'")
        if not raw or not _is_readable_webpage_url(raw) or raw in seen:
            continue
        seen.add(raw)
        urls.append(raw)
        if len(urls) >= limit:
            break
    return urls


def extract_webpage_urls_from_message(message, limit: int = 2) -> list[str]:
    if message is None:
        return []
    parts: list[str] = []
    content = getattr(message, "content", None)
    if content:
        parts.append(str(content))
    for embed in getattr(message, "embeds", None) or []:
        for attr in ("url", "title", "description"):
            val = getattr(embed, attr, None)
            if val:
                parts.append(str(val))
    return extract_webpage_urls("\n".join(parts), limit=limit)


def _parse_html_summary(raw_html: str, final_url: str) -> dict[str, str]:
    parser = _ReadableHTMLParser()
    parser.feed(raw_html)
    parser.close()

    title = (
        parser.meta.get("og:title")
        or parser.meta.get("twitter:title")
        or "".join(parser.title_parts)
        or urlparse(final_url).hostname
        or "웹 페이지"
    )
    title = re.sub(r"[\[\]()<>]", " ", " ".join(title.split()))[:120]
    desc = " ".join((parser.meta.get("og:description") or parser.meta.get("description") or "").split())
    pub = _format_pubdate(
        parser.meta.get("article:published_time")
        or parser.meta.get("og:updated_time")
        or parser.meta.get("date")
    )

    p_lines = [" ".join(line.split()) for line in "".join(parser.p_parts).splitlines()]
    p_lines = [line for line in p_lines if len(line) >= 12]
    p_text = "\n".join(p_lines)

    if len(p_text) >= 80:
        body_text = p_text
    else:
        body_lines = [" ".join(line.split()) for line in "".join(parser.text_parts).splitlines()]
        body_lines = [line for line in body_lines if len(line) >= 12]
        body_text = "\n".join(body_lines)

    if not body_text and desc:
        body_text = desc
    elif desc and desc[:40] not in body_text[:300]:
        body_text = f"{desc}\n{body_text}"

    return {
        "url": final_url,
        "title": title,
        "published_at": pub,
        "content": body_text[:2000],
    }


def _fetch_single_webpage(url: str) -> dict[str, str] | None:
    with _CACHE_LOCK:
        cached = _PAGE_CACHE.get(url)
        if cached:
            exp, info = cached
            if exp > time.monotonic():
                _PAGE_CACHE.move_to_end(url)
                return dict(info) if info else None
            del _PAGE_CACHE[url]

    current_url = url
    result_info: dict[str, str] | None = None
    try:
        for _ in range(4):
            if not _is_safe_public_host(current_url) or not _is_readable_webpage_url(current_url):
                return None
            resp = _http_get(current_url, timeout=8.0, follow_redirects=False)
            if 300 <= resp.status_code < 400 and resp.headers.get("location"):
                current_url = urljoin(current_url, resp.headers["location"].strip())
                continue
            if not resp.is_success:
                break
            ctype = (resp.headers.get("content-type") or "").lower()
            if ctype and not any(allowed in ctype for allowed in ("text/html", "application/xhtml+xml", "text/plain")):
                break

            raw_bytes = resp.content[:_MAX_WEBPAGE_BYTES] if isinstance(resp.content, (bytes, bytearray)) else b""
            if raw_bytes:
                charset = resp.encoding or "utf-8"
                text = raw_bytes.decode(charset, errors="replace")
            else:
                text = (resp.text or "")[:_MAX_WEBPAGE_BYTES]

            if "text/plain" in ctype:
                clean_plain = " ".join(text.split())[:2000]
                if clean_plain:
                    result_info = {
                        "url": current_url,
                        "title": urlparse(current_url).hostname or "텍스트 문서",
                        "published_at": "",
                        "content": clean_plain,
                    }
            else:
                parsed = _parse_html_summary(text, current_url)
                if parsed.get("content"):
                    result_info = parsed
            break
    except (httpx.HTTPError, ValueError, TypeError):
        result_info = None

    with _CACHE_LOCK:
        _PAGE_CACHE[url] = (time.monotonic() + (600 if result_info else 60), result_info)
        _PAGE_CACHE.move_to_end(url)
        while len(_PAGE_CACHE) > _PAGE_CACHE_LIMIT:
            _PAGE_CACHE.popitem(last=False)

    return dict(result_info) if result_info else None


def _page_error(url: str, error: str, *, status: int | None = None, final_url: str | None = None) -> dict:
    return {"url": url, "final_url": final_url or url, "ok": False, "title": "", "content": "", "error": error, "http_status": status}


def fetch_webpage_details(urls: list[str], limit: int = 2) -> list[dict]:
    """URL 하나를 실제로 받아 제목/본문을 읽고, 실패 이유를 구분해 돌려준다.

    - 검색이 아니라 '이 주소 읽기'다. 검색 결과가 필요하면 search_web을 쓴다.
    - 로그인 필요/JS 렌더링 필요/크기 초과/사설망/형식 미지원을 구분해 내용을 지어내지 않는다.
    - 리다이렉트는 최대 3홉, 매 홉 공인 IP 재검사, 본문 250KiB/8초 제한.
    """
    results: list[dict] = []
    for url in (urls or [])[:limit]:
        current = url
        result: dict | None = None
        for _hop in range(4):
            if not _is_safe_public_host(current):
                result = _page_error(url, "private_network", final_url=current)
                break
            if not _is_readable_webpage_url(current):
                result = _page_error(url, "unsupported_url", final_url=current)
                break
            try:
                with _get_http_client().stream(
                    "GET",
                    current,
                    timeout=8.0,
                    headers={"Accept-Encoding": "identity", "User-Agent": _DEFAULT_HEADERS.get("User-Agent", "")},
                ) as response:
                    if 300 <= response.status_code < 400 and response.headers.get("location"):
                        current = str(urljoin(current, response.headers["location"].strip()))
                        continue
                    if response.status_code in (401, 403):
                        result = _page_error(url, "login_required", status=response.status_code, final_url=current)
                        break
                    if response.status_code == 404:
                        result = _page_error(url, "not_found", status=404, final_url=current)
                        break
                    if not response.is_success:
                        result = _page_error(url, "http_error", status=response.status_code, final_url=current)
                        break

                    ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if ctype and not any(k in ctype for k in ("text/html", "application/xhtml+xml", "text/plain")):
                        result = _page_error(url, "unsupported_type", status=response.status_code, final_url=current)
                        break
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > _MAX_WEBPAGE_BYTES:
                        result = _page_error(url, "too_large", status=response.status_code, final_url=current)
                        break

                    raw = bytearray()
                    too_large = False
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > _MAX_WEBPAGE_BYTES:
                            too_large = True
                            break
                    if too_large:
                        result = _page_error(url, "too_large", status=response.status_code, final_url=current)
                        break
                    if not raw:
                        result = _page_error(url, "empty", status=response.status_code, final_url=current)
                        break
                    charset = response.encoding or "utf-8"
                    html = raw.decode(charset, errors="replace")
                    if "text/plain" in ctype:
                        body = " ".join(html.split())[:2000]
                        result = {
                            "url": url,
                            "final_url": current,
                            "ok": True,
                            "title": urlparse(current).hostname or "텍스트 문서",
                            "content": body,
                            "error": None,
                            "http_status": response.status_code,
                        }
                        break
                    parsed = _parse_html_summary(html, current)
                    body = parsed.get("content") or ""
                    lowered = body.casefold()
                    if len(body) < 40:
                        if any(k in lowered for k in ("log in", "sign in", "로그인", "로그인이 필요")):
                            result = _page_error(url, "login_required", status=response.status_code, final_url=current)
                        elif any(k in html.casefold() for k in ('id="root"', 'id="app"', "javascript")) and len(html) < 20000:
                            result = _page_error(url, "javascript_required", status=response.status_code, final_url=current)
                        else:
                            result = _page_error(url, "empty", status=response.status_code, final_url=current)
                        break
                    result = {
                        "url": url,
                        "final_url": current,
                        "ok": True,
                        "title": parsed.get("title") or urlparse(current).hostname or "웹 페이지",
                        "content": body[:2000],
                        "error": None,
                        "http_status": response.status_code,
                    }
                    break
            except httpx.TimeoutException:
                result = _page_error(url, "timeout", final_url=current)
                break
            except httpx.HTTPError as err:
                result = _page_error(url, "network_error", final_url=current)
                break
            except ValueError:
                result = _page_error(url, "bad_url", final_url=current)
                break
        results.append(result or _page_error(url, "network_error"))
    return results


def fetch_webpage_contexts(urls: list[str], limit: int = 2) -> tuple[str | None, list[tuple[str, str]]]:
    """공유된 일반 웹페이지 URL 목록에서 제목·본문 요약을 안전하게 추출합니다.

    스트리밍/크기/사설망/실패 사유 구분이 있는 fetch_webpage_details 경로를 사용합니다.
    """
    blocks: list[str] = []
    sources: list[tuple[str, str]] = []
    for info in fetch_webpage_details(urls, limit=limit):
        if not info.get("ok"):
            continue
        date_tag = ""
        idx = len(blocks) + 1
        blocks.append(f"[링크 {idx}] {info.get('title') or '웹 페이지'}\n주소: {info.get('final_url') or info['url']}\n본문 발췌:\n{info.get('content') or ''}")
        sources.append((info.get("title") or "웹 페이지", info.get("final_url") or info["url"]))

    if not blocks:
        return None, []
    return "\n\n".join(blocks), sources
