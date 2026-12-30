import logging
import random
import re
import threading
from urllib.parse import quote
import httpx
from config import KLIPY_API_KEY

log = logging.getLogger("fleta.gif")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Origin": "https://klipy.com",
    "Referer": "https://klipy.com/",
}

# Klipy 웹사이트 기본 헤더/UI 아이콘 GIF (검색 결과가 아니므로 제외)
EXCLUDED_GIFS = {
    "https://static.klipy.com/ii/d7aec6f6f171607374b2065c836f92f4/ec/f3/OXB1QWhn.gif",
}

_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LOCK = threading.Lock()


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                headers=HEADERS,
                follow_redirects=True,
                timeout=6.0,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            )
        return _HTTP_CLIENT


def close_gif_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:
                pass
            _HTTP_CLIENT = None


_GIF_WORD = r"(?:gif|움짤|짤방|짤)"
_REQUEST_TAIL = (
    r"(?:\s*(?:좀|하나|한\s*개|아무거나|부탁해|부탁|해\s*줘|보내\s*줘\s*봐|보내\s*줘|보내|보여\s*줘|"
    r"찾아\s*줘|올려\s*줘|검색해\s*줘|내놔|띄워\s*줘|줘\s*봐|주세요|줄래요?|줘|봐|[!?.~]))+$"
)


def clean_search_term(term: str) -> str:
    """자연어 검색어에서 조사나 불필요한 요청 문구를 정제합니다."""
    q = (term or "").strip()
    q = re.sub(r"^(?:나\s*|저\s*|제발\s*|혹시\s*|플레타(?:야)?\s*)", "", q).strip()
    q = re.sub(_REQUEST_TAIL, "", q).strip()
    q = re.sub(rf"\s*{_GIF_WORD}$", "", q, flags=re.IGNORECASE).strip()
    q = re.sub(_REQUEST_TAIL, "", q).strip()
    return q


def search_gif(query: str, limit: int = 20) -> str | None:
    """Klipy에서 검색어에 맞는 고화질 애니메이션 GIF의 직링크(static.klipy.com)를 반환합니다."""
    clean_q = clean_search_term(query)
    if not clean_q:
        return None

    client = _get_http_client()

    # 1. Klipy 공식 Search API 호출 (키가 설정된 경우에만 호출)
    api_key = (KLIPY_API_KEY or "").strip()
    if api_key:
        api_url = f"https://api.klipy.com/api/v1/{api_key}/gifs/search?q={quote(clean_q)}&limit={limit}"
        try:
            resp = client.get(api_url)
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("data", {}).get("data", [])
                candidates = []
                for item in items:
                    f = item.get("file", {})
                    gif_url = (
                        f.get("hd", {}).get("gif", {}).get("url")
                        or f.get("md", {}).get("gif", {}).get("url")
                        or f.get("sm", {}).get("gif", {}).get("url")
                    )
                    if gif_url and gif_url not in EXCLUDED_GIFS:
                        candidates.append(gif_url)
                if candidates:
                    return random.choice(candidates[:8])
        except Exception as err:
            log.warning("Klipy API 호출 중 오류 (fallback 시도): %s", err)

    # 2. API 미설정 또는 실패 시 Klipy 웹페이지 폴백 스크래핑
    # 주의: 웹페이지 폴백은 일부 인기 영어 검색어(cat, happy 등)만 결과가 담겨 와서 거의 실패합니다.
    # GIF를 제대로 쓰려면 KLIPY_API_KEY 환경 변수가 필요합니다.
    return _scrape_klipy(client, clean_q)


def _scrape_klipy(client: httpx.Client, query: str) -> str | None:
    try:
        resp = client.get(f"https://klipy.com/search/{quote(query)}")
        if resp.status_code == 200:
            clean_text = resp.text.replace(r"\/", "/").replace('\\"', '"')
            gifs = re.findall(r"https://static\.klipy\.com/ii/[^\s\"\'<>\\]+\.gif", clean_text)
            valid_gifs = [g for g in dict.fromkeys(gifs) if g not in EXCLUDED_GIFS]
            if valid_gifs:
                return random.choice(valid_gifs[:8])
    except Exception as err:
        log.warning("Klipy 스크래핑 폴백 오류: %s", err)
    return None


def extract_gif_query(text: str) -> str | None:
    """유저의 메시지에서 GIF/움짤 요청 의도와 검색어를 감지합니다."""
    t = (text or "").strip()
    # '짤리다'·'짤막한' 같은 말은 제외하고, 단독 '짤'이나 요청이 붙은 '짤'만 GIF 요청으로 봅니다.
    m = re.search(r"gif|움짤|짤방|짤(?=$|[\s!?.~]|보내|줘|좀|하나)", t, re.IGNORECASE)
    if not m:
        return None

    before = clean_search_term(t[: m.start()])
    after = clean_search_term(t[m.end():])
    # 주제 없이 "움짤 하나 줘"처럼만 오면 무난한 반응 짤을 보냅니다.
    return before or after or "funny"
