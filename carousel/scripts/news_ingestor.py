#!/usr/bin/env python3
"""
news_ingestor.py — news-carousel-v1 최신 뉴스 수집기
모드 A: --auto-trend --category <cat> [--query "키워드"]  (Gemini + Google Search 그라운딩)
모드 B: --input-text <파일경로 또는 텍스트> / --capture-img <이미지경로> (Gemini Vision 사실 추출)
모드 C: --input-url "기사URL"  (trafilatura + Gemini url_context 추출 → 다른 언론사 1~2건 google_search 교차 수집)
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import List

from dotenv import load_dotenv

SKILL_DIR = Path(__file__).resolve().parent.parent
load_dotenv(SKILL_DIR / ".env")

CATEGORY_DESC = {
    "politics": "한국 정치·국회·정부 정책 주요 뉴스",
    "economy": "한국 경제·금리·환율·물가·부동산·증시 주요 뉴스",
    "society": "한국 사회·사건·생활·교육·노동 주요 뉴스",
    "culture": "한국 문화·전시·도서·공연·사회 트렌드 주요 뉴스",
    "entertainment": "한국 연예·영화·드라마 공식 발표 뉴스",
    "variety": "한국 예능·방송·OTT 화제 뉴스",
    "sports": "한국 스포츠·프로야구·축구·국제경기 결과 뉴스",
}

OUTLET_DOMAIN_MAP = {
    "yna.co.kr": "연합뉴스",
    "yonhapnewstv.co.kr": "연합뉴스TV",
    "news1.kr": "뉴스1",
    "newsis.com": "뉴시스",
    "news.kbs.co.kr": "KBS",
    "kbs.co.kr": "KBS",
    "imnews.imbc.com": "MBC",
    "news.sbs.co.kr": "SBS",
    "ytn.co.kr": "YTN",
    "news.jtbc.co.kr": "JTBC",
    "mbn.co.kr": "MBN",
    "asiae.co.kr": "아시아경제",
    "mt.co.kr": "머니투데이",
    "sedaily.com": "서울경제",
    "mk.co.kr": "매일경제",
    "hankyung.com": "한국경제",
    "edaily.co.kr": "이데일리",
    "fnnews.com": "파이낸셜뉴스",
    "heraldcorp.com": "헤럴드경제",
    "chosun.com": "조선일보",
    "joongang.co.kr": "중앙일보",
    "donga.com": "동아일보",
    "hani.co.kr": "한겨레",
    "khan.co.kr": "경향신문",
    "hankookilbo.com": "한국일보",
    "seoul.co.kr": "서울신문",
    "kmib.co.kr": "국민일보",
    "segye.com": "세계일보",
    "munhwa.com": "문화일보",
    "nocutnews.co.kr": "노컷뉴스",
    "ohmynews.com": "오마이뉴스",
    "pressian.com": "프레시안",
    "biz.chosun.com": "조선비즈",
    "news.mt.co.kr": "머니투데이",
    "view.asiae.co.kr": "아시아경제",
    "xportsnews.com": "엑스포츠뉴스",
    "osen.co.kr": "OSEN",
    "sports.chosun.com": "스포츠조선",
    "sports.donga.com": "스포츠동아",
    "sports.khan.co.kr": "스포츠경향",
    "sports.hankooki.com": "스포츠한국",
    "starnewskorea.com": "스타뉴스",
    "mydaily.co.kr": "마이데일리",
    "sportalkorea.com": "스포탈코리아",
    "spochoo.com": "스포츠춘추",
    "isplus.com": "일간스포츠",
    "sportsseoul.com": "스포츠서울",
    "mhnse.com": "MHN스포츠",
    "spotvnews.co.kr": "스포티비뉴스",
    "bntnews.co.kr": "bnt뉴스",
    "slist.kr": "싱글리스트",
    "newsen.com": "뉴스엔",
    "heraldpop.com": "헤럴드POP",
    "tenasia.hankyung.com": "텐아시아",
    "tenasia.co.kr": "텐아시아",
    "joynews24.com": "조이뉴스24",
    "tvreport.co.kr": "TV리포트",
    "celuvmedia.com": "셀럽미디어",
    "stoo.com": "스포츠투데이",
    "etoday.co.kr": "이투데이",
    "enews.imbc.com": "iMBC연예",
    "ent.sbs.co.kr": "SBS연예뉴스",
    "m.entertain.naver.com": "네이버엔터",
    "entertain.naver.com": "네이버엔터",
    "n.news.naver.com": "네이버뉴스",
    "m.sports.naver.com": "네이버스포츠",
    "sports.news.naver.com": "네이버스포츠",
    "v.daum.net": "다음뉴스",
}

BAD_IMAGE_PATTERNS = (
    "ssl.pstatic.net/static/news",
    "static.news.naver.net",
    "nnews_og",
    "og_default",
    "naver_og",
    "newsstand",
    "favicon",
    "daum_logo",
    "daumtop",
    "kakao_og",
    "t1.daumcdn.net/news/201701",
    "watermark",
    "noimage",
    "no_img",
    "no-img",
    "default_img",
    "default_og",
    "placeholder",
    "/logo",
    "_logo",
    "-logo",
    "logo.",
    "/icon",
    "_icon",
    "icon.",
    "/banner",
    "_banner",
    "banner.",
    "avatar",
    "profile",
    "symbol",
    "/ci_",
    "/bi_",
    "btn_",
    "badge",
    "emoji",
    "blank.",
    ".svg",
    ".gif",
    "1x1",
)

PRESS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}


def get_gemini_client():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "여기에_키_입력":
        raise RuntimeError(
            "GEMINI_API_KEY가 설정되지 않았습니다. "
            f"'{SKILL_DIR / '.env'}' 파일에 GEMINI_API_KEY=실제키 형태로 입력해 주세요."
        )
    from google import genai
    return genai.Client(api_key=api_key)


def _generate_with_retry(client, contents, config=None, models=("gemini-3.5-flash-lite", "gemini-3.5-flash")):
    import time
    from google.genai import types
    last_err = None
    for model_name in models:
        for wait_s in (0, 1):
            if wait_s:
                print(f"  [재시도] {model_name} 일시 혼잡 -> {wait_s}초 후 다시 요청합니다...")
                time.sleep(wait_s)
            try:
                kwargs = {"model": model_name, "contents": contents}
                if config is not None:
                    kwargs["config"] = config
                elif "lite" not in model_name:
                    kwargs["config"] = types.GenerateContentConfig(
                        thinking_config=types.ThinkingConfig(thinking_budget=0),
                    )
                return client.models.generate_content(**kwargs)
            except Exception as e:
                last_err = e
                msg = str(e).upper()
                if "503" in msg or "UNAVAILABLE" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    continue
                break
    raise last_err


def _extract_json_block(text: str) -> dict:
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    raw = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1]
    return json.loads(raw)


def _fetch_google_news_rss(query: str, max_items: int = 4) -> list:
    """Google Search 그라운딩 쿼터가 없을 때 무료 Google News 한국 RSS에서 실제 최신 기사 수집."""
    import urllib.parse
    import urllib.request
    import xml.etree.ElementTree as ET

    q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        xml_data = resp.read()
    root = ET.fromstring(xml_data)
    items = []
    for it in root.findall(".//item")[:max_items]:
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        src_el = it.find("source")
        outlet = (src_el.text if src_el is not None and src_el.text else "한국 뉴스").strip()
        if title:
            items.append({"outlet": outlet, "title": title, "url": link, "published_at": pub})
    return items


def ingest_auto_trend(category: str, query: str = "") -> dict:
    from google.genai import types

    client = get_gemini_client()
    today = datetime.date.today().strftime("%Y년 %m월 %d일")
    topic_hint = f"특히 '{query}' 주제로" if query else f"{CATEGORY_DESC[category]} 중 오늘 가장 화제인 이슈 1건을 골라"
    prompt = f"""오늘은 {today}입니다.
{topic_hint} Google 검색을 통해 최신 사실만 확인하고, 최소 2개 이상의 서로 다른 언론사 또는 공식 기관 출처를 포함해 아래 JSON 형식으로만 답하세요.
기자의 주관적 논평은 빼고 확인된 육하원칙·수치·공식 입장만 정리하세요.

```json
{{
  "topic": "이슈 한 줄 제목",
  "category": "{category}",
  "date": "{datetime.date.today().strftime('%Y%m%d')}",
  "source_excerpt": "검색으로 확인한 핵심 사실 요약문(중립적)",
  "facts": ["사실 1 (수치·날짜 포함)", "사실 2", "사실 3"],
  "sources": [
    {{"outlet": "언론사/기관명1", "title": "기사 제목1", "url": "https://...", "published_at": "{datetime.date.today().isoformat()}"}},
    {{"outlet": "언론사/기관명2", "title": "기사 제목2", "url": "https://...", "published_at": "{datetime.date.today().isoformat()}"}}
  ]
}}
```"""
    try:
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
            ),
        )
        data = _extract_json_block(resp.text or "")
        # 그라운딩 메타데이터에 실제 URL이 있으면 보조 보강
        try:
            chunks = resp.candidates[0].grounding_metadata.grounding_chunks or []
            existing_urls = {s.get("url") for s in data.get("sources", [])}
            for ch in chunks:
                web = getattr(ch, "web", None)
                if web and getattr(web, "uri", None) and web.uri not in existing_urls:
                    if len(data.get("sources", [])) < 4:
                        data.setdefault("sources", []).append({
                            "outlet": getattr(web, "title", "검색 출처"),
                            "title": getattr(web, "title", "관련 보도"),
                            "url": web.uri,
                            "published_at": datetime.date.today().isoformat(),
                        })
                        existing_urls.add(web.uri)
        except Exception:
            pass
        data["ingest_mode"] = "auto_trend" if not query else "query_search"
        return data
    except Exception as e:
        print(f"[안내] Google Search 그라운딩 한도 초과/오류 -> Google News RSS 자동 전환 ({str(e)[:80]})")
        rss_q = query if query else f"한국 {CATEGORY_DESC[category].split(' ')[1].split('·')[0]}"
        rss_items = _fetch_google_news_rss(rss_q, max_items=5)
        if not rss_items:
            raise RuntimeError("최신 뉴스 RSS 수집 결과가 비어 있습니다.")
        rss_prompt = f"""아래는 방금 수집한 오늘 실제 한국 뉴스 목록입니다.
이 중 가장 핵심적인 단일 이슈 1건과 관련 기사 2건 이상을 골라, 논평 없이 확인되는 사실과 수치만 아래 JSON으로 정리하세요.
주의: 목록에 없는 URL이나 수치는 절대 지어내지 마세요.

[수집 기사]
{json.dumps(rss_items, ensure_ascii=False)}

```json
{{
  "topic": "핵심 이슈 한 줄 제목",
  "category": "{category}",
  "date": "{datetime.date.today().strftime('%Y%m%d')}",
  "source_excerpt": "선정한 기사 제목들의 사실 요약",
  "facts": ["확인된 사실 1", "확인된 사실 2", "확인된 사실 3"],
  "sources": [
    {{"outlet": "언론사명", "title": "실제 제목", "url": "실제 URL", "published_at": "{datetime.date.today().isoformat()}"}}
  ]
}}
```"""
        resp2 = _generate_with_retry(client, rss_prompt)
        data = _extract_json_block(resp2.text or "")
        if len(data.get("sources", [])) < 2:
            data["sources"] = rss_items[:3]
        data["ingest_mode"] = "google_news_rss_fallback"
        return data


def ingest_text(category: str, text_or_path: str) -> dict:
    client = get_gemini_client()
    p = Path(text_or_path)
    raw_text = p.read_text(encoding="utf-8") if p.exists() and p.is_file() else text_or_path
    prompt = f"""아래 기사/메모 원문에서 기자의 감정·논평·추측은 모두 제거하고, 객관적으로 확인되는 육하원칙·수치·공식 발언만 뽑아 아래 JSON 형식으로만 답하세요.

[원문]
{raw_text[:8000]}

```json
{{
  "topic": "이슈 한 줄 제목",
  "category": "{category}",
  "date": "{datetime.date.today().strftime('%Y%m%d')}",
  "source_excerpt": "핵심 사실 요약",
  "facts": ["사실 1", "사실 2", "사실 3"],
  "sources": [
    {{"outlet": "사용자 제공 원문", "title": "제공 기사 요약", "url": "", "published_at": "{datetime.date.today().isoformat()}"}}
  ]
}}
```"""
    resp = client.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
    data = _extract_json_block(resp.text or "")
    data["ingest_mode"] = "input_text"
    return data


def ingest_image(category: str, img_path: str) -> dict:
    from PIL import Image
    client = get_gemini_client()
    im = Image.open(img_path).convert("RGB")
    prompt = f"""이 캡처 이미지에 적힌 뉴스 내용에서 객관적으로 확인되는 사실(누가/언제/어디서/무엇을/수치/공식 입장)만 추출해 아래 JSON 형식으로만 답하세요.
추측이나 의견은 적지 마세요.

```json
{{
  "topic": "이슈 한 줄 제목",
  "category": "{category}",
  "date": "{datetime.date.today().strftime('%Y%m%d')}",
  "source_excerpt": "이미지에서 확인된 핵심 사실 요약",
  "facts": ["사실 1", "사실 2", "사실 3"],
  "sources": [
    {{"outlet": "사용자 제공 캡처 이미지", "title": "{Path(img_path).name}", "url": "", "published_at": "{datetime.date.today().isoformat()}"}}
  ]
}}
```"""
    resp = client.models.generate_content(model="gemini-3.5-flash-lite", contents=[prompt, im])
    data = _extract_json_block(resp.text or "")
    data["ingest_mode"] = "capture_img"
    return data


def _extract_domain(url: str) -> str:
    from urllib.parse import urlparse
    try:
        host = (urlparse(url).netloc or "").lower()
        return host.removeprefix("www.")
    except Exception:
        return ""


def _is_blocked_or_login_html(html: str) -> str:
    """차단·봇 확인·로그인 요구 페이지 여부를 휴리스틱으로 감지해 안내 문구를 반환."""
    if not html:
        return ""
    low = html.lower()
    if any(k in low for k in ("cf-turnstile", "challenges.cloudflare.com", "verify you are human", "g-recaptcha", "hcaptcha")):
        return "보안 확인(CAPTCHA/봇 차단)이 걸린 페이지입니다."
    if any(k in low for k in ("just a moment...", "attention required! | cloudflare")):
        return "웹 방화벽(Cloudflare)으로 자동 접근이 차단된 페이지입니다."
    return ""


def _fetch_article_with_trafilatura(url: str) -> dict:
    """
    trafilatura로 기사 HTML 텍스트(제목·작성일·언론사·본문)만 추출.
    기사 내 보도사진·언론사 이미지는 절대 다운로드하거나 사용하지 않음.
    """
    import urllib.error
    import urllib.request
    import trafilatura

    result = {
        "ok": False,
        "title": "",
        "outlet": _extract_domain(url),
        "published_at": "",
        "text": "",
        "blocked_reason": "",
    }

    downloaded = None
    try:
        downloaded = trafilatura.fetch_url(url)
    except Exception as e:
        result["blocked_reason"] = f"trafilatura 요청 오류: {e}"

    # trafilatura가 빈 응답이면 텍스트 HTML만 안전하게 1회 재시도 (이미지 URL 금지)
    if not downloaded:
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
                    ),
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "html" not in ctype and "text" not in ctype:
                    result["blocked_reason"] = f"HTML 기사 페이지가 아닙니다 (Content-Type: {ctype})."
                    return result
                raw_bytes = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                downloaded = raw_bytes.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                result["blocked_reason"] = f"로그인이 필요하거나 접근이 차단된 페이지입니다 (HTTP {e.code})."
            elif e.code == 429:
                result["blocked_reason"] = "요청이 너무 많아 일시 차단된 페이지입니다 (HTTP 429)."
            else:
                result["blocked_reason"] = f"웹페이지 응답 오류 (HTTP {e.code})."
            return result
        except Exception as e:
            if not result["blocked_reason"]:
                result["blocked_reason"] = f"웹페이지에 접속하지 못했습니다: {e}"
            return result

    blocked = _is_blocked_or_login_html(downloaded)
    if blocked:
        result["blocked_reason"] = blocked
        return result

    try:
        from bs4 import BeautifulSoup
        soup_clean = BeautifulSoup(downloaded, "html.parser")
        noise_pat = re.compile(
            r"(related|rel[_-]|recommend|recommand|popular|ranking|most|top[-_]?news|"
            r"sidebar|aside|banner|footer|header|comment|reply|cmt|share|sns|ad[-_]|promotion|"
            r"hot[-_]?news|more[-_]?news|link[-_]?news|best[-_]?news|news[-_]?list|art[-_]?list|"
            r"관련기사|추천뉴스|추천글|많이본|인기글|댓글|함께볼만한)",
            re.I,
        )
        for bad in list(soup_clean.find_all(["script", "style", "noscript", "iframe", "aside", "nav", "footer", "header", "form", "button"])):
            bad.decompose()
        for el in list(soup_clean.find_all(True)):
            if getattr(el, "attrs", None) is None:
                continue
            cls = " ".join(el.get("class") or [])
            pid = el.get("id") or ""
            if noise_pat.search(cls) or noise_pat.search(pid):
                el.decompose()
        extracted_raw = trafilatura.extract(
            str(soup_clean),
            url=url,
            output_format="json",
            with_metadata=True,
            include_images=False,
            include_links=False,
            include_comments=False,
            favor_precision=True,
        )
        if not extracted_raw:
            result["blocked_reason"] = "본문 텍스트를 추출하지 못했습니다 (로그인/유료 구독 전용 또는 동적 페이지일 수 있음)."
            return result
        parsed = json.loads(extracted_raw)
        text = (parsed.get("text") or "").strip()
        if len(text) < 80:
            result["blocked_reason"] = "추출된 본문이 너무 짧습니다 (로그인/유료 구독/차단 페이지 가능성)."
            return result
        result["ok"] = True
        result["title"] = (parsed.get("title") or "").strip()
        result["outlet"] = (parsed.get("sitename") or parsed.get("hostname") or result["outlet"]).strip()
        result["published_at"] = (parsed.get("date") or "").strip()
        result["text"] = text[:10000]
        result["blocked_reason"] = ""
    except Exception as e:
        result["blocked_reason"] = f"trafilatura 본문 파싱 오류: {e}"
    return result


def _search_other_outlets(client, topic: str, keywords: str, primary_url: str, max_add: int = 2) -> list:
    """
    저작권 안전 교차 검증용으로 google_search 그라운딩을 사용해
    원본 기사와 다른 언론사 기사 1~2건을 추가 수집한다. (실패 시 Google News RSS 자동 폴백)
    """
    from google.genai import types

    primary_domain = _extract_domain(primary_url)
    search_q = (keywords or topic or "").strip()
    if not search_q:
        return []

    def _filter_others(candidates: list) -> list:
        picked = []
        seen_urls = {primary_url}
        seen_domains = {primary_domain} if primary_domain else set()
        for item in candidates:
            u = (item.get("url") or "").strip()
            dom = _extract_domain(u)
            if not u or u in seen_urls:
                continue
            if dom and dom in seen_domains:
                continue
            picked.append({
                "outlet": (item.get("outlet") or dom or "언론사").strip(),
                "title": (item.get("title") or "").strip() or topic,
                "url": u,
                "published_at": (item.get("published_at") or datetime.date.today().isoformat()).strip(),
            })
            seen_urls.add(u)
            if dom:
                seen_domains.add(dom)
            if len(picked) >= max_add:
                break
        return picked

    prompt = f"""다음 사건/이슈와 동일한 내용을 다룬 **서로 다른 언론사 기사 2건**을 Google 검색으로 찾아 아래 JSON 형식으로만 답하세요.
- 원본 URL과 같은 언론사/도메인({primary_domain or '없음'})은 제외하세요.
- 실제 검색된 URL·언론사명·제목만 적고, 없는 내용은 지어내지 마세요.

[이슈 제목]: {topic}
[검색 키워드]: {search_q}

```json
{{
  "related_sources": [
    {{"outlet": "언론사명", "title": "기사 제목", "url": "https://...", "published_at": "{datetime.date.today().isoformat()}"}}
  ]
}}
```"""
    try:
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.1,
            ),
        )
        cands = []
        try:
            parsed = _extract_json_block(resp.text or "")
            cands.extend(parsed.get("related_sources", []) or [])
        except Exception:
            pass
        # 그라운딩 메타데이터의 실제 URL 보조 보강
        try:
            chunks = resp.candidates[0].grounding_metadata.grounding_chunks or []
            for ch in chunks:
                web = getattr(ch, "web", None)
                if web and getattr(web, "uri", None):
                    cands.append({
                        "outlet": getattr(web, "title", "검색 출처"),
                        "title": getattr(web, "title", topic),
                        "url": web.uri,
                        "published_at": datetime.date.today().isoformat(),
                    })
        except Exception:
            pass
        picked = _filter_others(cands)
        if picked:
            return picked
    except Exception as e:
        print(f"  [안내] google_search 추가 검색 오류/한도 -> Google News RSS 자동 전환 ({str(e)[:80]})")

    # RSS 폴백
    try:
        rss_items = _fetch_google_news_rss(search_q, max_items=6)
        return _filter_others(rss_items)
    except Exception as e:
        print(f"  [안내] Google News RSS 보조 검색 실패: {e}")
        return []


SNS_OUTLET_KO_MAP = {
    "@topstarnews": "톱스타뉴스",
    "topstarnews": "톱스타뉴스",
    "@insight_co_kr": "인사이트",
    "insight_co_kr": "인사이트",
    "@wikitree": "위키트리",
    "wikitree": "위키트리",
    "@dispatch_sns": "디스패치",
    "@koreadispatch": "디스패치",
}


_REPORTER_TITLE_RE = re.compile(
    r"(?:선임|수석|책임|전문|객원|인턴|논설|편집|보도|취재|영상|사진)?"
    r"(?:기자|특파원|편집인|편집장|편집국장|논설위원|대기자|리포터|에디터|PD|아나운서|앵커)"
)


def _is_reporter_byline(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    if _REPORTER_TITLE_RE.search(s):
        return True
    if re.match(r"^(?:by|글|사진|취재|편집)\s*[:=]?\s*[가-힣A-Za-z·\s]{2,15}$", s, flags=re.I):
        return True
    return False


def _clean_outlet_name(raw_name: str) -> str:
    s = (raw_name or "").strip()
    low = s.lower()
    if low in SNS_OUTLET_KO_MAP:
        return SNS_OUTLET_KO_MAP[low]
    if s.startswith("@"):
        return s.lstrip("@").strip()
    if _REPORTER_TITLE_RE.search(s):
        cleaned = re.sub(
            r"[가-힣A-Za-z·\s]{0,14}\s*" + _REPORTER_TITLE_RE.pattern + r"(?:\s*\([^)]*\))?",
            "",
            s,
        ).strip(" ·|-/,()")
        if len(cleaned) < 2 or _is_reporter_byline(cleaned):
            return ""
        s = cleaned
    return s


def _guess_outlet_name(url: str, fallback: str = "") -> str:
    dom = _extract_domain(url)
    for k, v in OUTLET_DOMAIN_MAP.items():
        if dom == k or dom.endswith("." + k):
            if v not in ("네이버뉴스", "다음뉴스"):
                return _clean_outlet_name(v)
    if fallback:
        parts = [p.strip() for p in re.split(r"\s*[-|·/]\s*", fallback.strip()) if p.strip()]
        for part in parts:
            if _is_reporter_byline(part):
                continue
            cleaned = _clean_outlet_name(part)
            if cleaned and cleaned not in ("네이버", "네이버뉴스", "다음", "다음뉴스", "NAVER", "언론사", "검색 출처"):
                return cleaned
    return _clean_outlet_name(dom or "언론사") or "언론사"


def _is_bad_press_image_url(img_url: str) -> bool:
    if not img_url or not re.match(r"^https?://", img_url, flags=re.I):
        return True
    low = img_url.lower()
    if any(pat in low for pat in BAD_IMAGE_PATTERNS):
        return True
    # 기자 프로필, 배너, 광고, SNS 공유 버튼, 추적 픽셀, 유튜브·블로그 캡처 추가 차단
    extra_bad = (
        "journalist", "reporter", "profile", "author", "avatar", "sns", "share",
        "btn_", "button", "banner", "pixel", "tracking", "adimg", "/ads/", "/ad/",
        "1x1", "blank.", "spacer", "/thumb/", "promotion", "promo_", "doubleclick",
        "criteo", "taboola", "dable", "mobon", "related_", "hot_news", "card_thumb",
        "ytimg.com", "youtube.com", "youtu.be", "yt3.ggpht.com",
        "blogfiles.naver.net", "postfiles.pstatic.net", "blogpfthumb",
        "tistory.com", "brunch.co.kr", "screencap", "screen_cap", "youtube_",
    )
    if any(pat in low for pat in extra_bad):
        return True
    # 네이버 기본 뉴스 아이콘/로고 (mimgnews.pstatic.net/image/news/ogtag 등) 차단
    if "pstatic.net" in low and ("/ogtag/" in low or "/office_logo/" in low or "/press/" in low or "default" in low):
        return True
    return False


def _extract_article_and_photo(url: str) -> dict:
    """
    press_photo 모드 전용: 기사 제목·언론사·작성일·본문 텍스트와
    대표 보도사진 후보 URL(og:image / twitter:image / 본문 첫 이미지)을 함께 추출한다.
    """
    import urllib.parse
    import requests
    import trafilatura
    from bs4 import BeautifulSoup

    out = {
        "ok": False,
        "url": url,
        "outlet": _guess_outlet_name(url),
        "title": "",
        "published_at": datetime.date.today().isoformat(),
        "text": "",
        "photo_candidates": [],
        "photo_captions": {},
        "photo_meta_map": {},
    }
    try:
        resp = requests.get(url, headers=PRESS_HEADERS, timeout=12, allow_redirects=True)
        if resp.status_code != 200:
            return out
        out["url"] = resp.url
        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        html = resp.text
    except Exception:
        return out

    if _is_blocked_or_login_html(html):
        return out

    soup = BeautifulSoup(html, "html.parser")

    # 언론사명 추출 (발행사/사이트명 우선, 기자명·직함 메타는 제외)
    meta_outlet = ""
    for sel in [
        ("meta", {"property": "article:publisher"}),
        ("meta", {"name": "publisher"}),
        ("meta", {"property": "og:site_name"}),
        ("meta", {"name": "application-name"}),
        ("meta", {"property": "og:article:author"}),
        ("meta", {"name": "twitter:creator"}),
    ]:
        tag = soup.find(sel[0], attrs=sel[1])
        if tag and tag.get("content"):
            val = tag["content"].strip()
            # Daum | 조선일보 -> 조선일보
            if "|" in val and val.split("|", 1)[0].strip().lower() in ("daum", "다음", "다음뉴스"):
                val = val.split("|", 1)[1].strip()
            if _is_reporter_byline(val):
                cleaned_val = _clean_outlet_name(val)
                if not cleaned_val:
                    continue
                val = cleaned_val
            if val in ("네이버 뉴스", "네이버", "다음뉴스", "Daum", "다음"):
                continue
            meta_outlet = val
            break
    # 네이버 뉴스 언론사 로고 alt
    if not meta_outlet or meta_outlet in ("네이버 뉴스", "네이버", "다음뉴스", "Daum", "다음"):
        logo_img = soup.select_one("img.media_end_head_top_logo_img, .media_end_head_top_logo img")
        if logo_img and logo_img.get("alt"):
            meta_outlet = logo_img["alt"].strip()
    # 다음 뉴스 언론사 링크/이미지 alt
    if not meta_outlet or meta_outlet in ("네이버 뉴스", "네이버", "다음뉴스", "Daum", "다음"):
        cp_img = soup.select_one(".info_cp img, .link_cp img")
        if cp_img and cp_img.get("alt"):
            meta_outlet = cp_img["alt"].strip()
    out["outlet"] = _guess_outlet_name(out["url"], meta_outlet)

    # 제목 추출
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        out["title"] = og_title["content"].strip()
    elif soup.title and soup.title.string:
        out["title"] = soup.title.string.strip()

    # 날짜 추출
    for sel in [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"name": "pubdate"}),
    ]:
        tag = soup.find(sel[0], attrs=sel[1])
        if tag and tag.get("content"):
            out["published_at"] = tag["content"].strip()[:10]
            break

    # 보도사진 후보 추출: 엄격한 본문 컨테이너(#dic_area, #article-body 등) 우선 탐색 -> 관련기사/사이드바 이미지 100% 차단
    cands = []
    strict_body_selectors = [
        "#dic_area",
        "#newsct_article",
        "#articles_detail",
        ".detail_body",
        "#article-view-content-div",
        "#textBody",
        "#article-body",
        ".article-body",
        ".article_body",
        "#articeBody",
        "#articleBody",
        ".news_cnt_detail_wrap",
        ".art_txt",
        ".article_txt",
        ".article-text",
        ".story-news",
        ".news_view",
        ".view_con",
        ".article_view",
        ".view_body",
        "#contentArea",
    ]
    exclude_ancestor_pat = re.compile(
        r"(related|rel[_-]|recommend|recommand|popular|ranking|most|top[-_]?news|"
        r"sidebar|aside|banner|footer|header|comment|reply|cmt|share|sns|ad[-_]|promotion|"
        r"hot[-_]?news|issue[-_]?box|series|more[-_]?news|link[-_]?news|"
        r"thumb[-_]?list|photo[-_]?list|gallery[-_]?list|best[-_]?news|widget|"
        r"journalist|reporter|byline|profile|author|news[-_]?list|art[-_]?list|"
        r"sub[-_]?news|pick[-_]?news|today[-_]?news|click[-_]?news|"
        r"관련기사|추천뉴스|추천글|많이본|인기글|댓글|함께볼만한)",
        re.I,
    )
    exclude_img_attr_pat = re.compile(r"(related|recommend|banner|thumb|promo|ad[-_]|관련기사|추천|많이\s*본)", re.I)
    cur_parsed = urllib.parse.urlparse(out["url"])
    cur_path = cur_parsed.path.rstrip("/")

    def _is_in_excluded_box(el) -> bool:
        img_cls = " ".join(el.get("class") or [])
        img_id = el.get("id") or ""
        img_alt = el.get("alt") or ""
        if exclude_img_attr_pat.search(img_cls) or exclude_img_attr_pat.search(img_id) or exclude_img_attr_pat.search(img_alt):
            return True
        for p in el.parents:
            if p.name in ("aside", "nav", "footer", "header"):
                return True
            if p.name == "a":
                href = (p.get("href") or "").strip()
                if href and not href.startswith("#") and not href.startswith("javascript"):
                    joined = urllib.parse.urljoin(out["url"], href)
                    jp = urllib.parse.urlparse(joined)
                    if "contentImg" in (p.get("class") or []) or "/attach/imageView" in jp.path:
                        continue
                    # 다른 기사/외부 페이지로 연결되는 링크 내부 이미지는 관련기사/광고 썸네일로 간주해 차단
                    if jp.netloc == cur_parsed.netloc and jp.path.rstrip("/") != cur_path and re.search(r"(article|news|view|read|entertain|sports)", jp.path, re.I):
                        return True
                    if jp.netloc != cur_parsed.netloc and not re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", jp.path, re.I) and "pann.com" not in jp.netloc:
                        return True
            cls = " ".join(p.get("class") or [])
            pid = p.get("id") or ""
            if exclude_ancestor_pat.search(cls) or exclude_ancestor_pat.search(pid):
                return True
        return False

    body_imgs = []
    for sel in strict_body_selectors:
        container = soup.select_one(sel)
        if container:
            found = [im for im in container.find_all("img") if not _is_in_excluded_box(im)]
            if found:
                body_imgs = found
                break

    if not body_imgs:
        art_el = soup.select_one("article")
        if art_el:
            body_imgs = [im for im in art_el.find_all("img") if not _is_in_excluded_box(im)]

    photo_captions = {}
    photo_meta_map = {}

    def _clean_snippet(s: str, limit: int = 160) -> str:
        return re.sub(r"\s+", " ", str(s or "")).strip()[:limit]

    def _extract_img_context(img_el) -> dict:
        alt_txt = _clean_snippet(img_el.get("alt") or "", 200)
        img_desc_txt = ""
        # 1) figure > figcaption / em.img_desc
        container = img_el.find_parent(["figure", "span", "div", "p"])
        for _ in range(3):
            if not container:
                break
            desc_el = container.select_one("em.img_desc, figcaption, .img_desc, .photo_desc, .caption, .img_caption, .photo_caption")
            if desc_el:
                cand_d = _clean_snippet(desc_el.get_text(" ", strip=True), 220)
                if cand_d:
                    img_desc_txt = cand_d
                    break
            # 네이버 뉴스 등 span.end_photo_org 바로 뒤 em.img_desc 형제 탐색
            nxt_em = container.find_next_sibling("em", class_="img_desc")
            if nxt_em:
                cand_d = _clean_snippet(nxt_em.get_text(" ", strip=True), 220)
                if cand_d:
                    img_desc_txt = cand_d
                    break
            container = container.parent

        # 2) 직전 / 직후 문단 텍스트 추출
        prev_txt = ""
        next_txt = ""
        anchor_block = img_el.find_parent(["figure", "p", "div"]) or img_el
        for prev_el in anchor_block.find_all_previous(["p", "div", "em", "figcaption", "span"], limit=6):
            t_p = _clean_snippet(prev_el.get_text(" ", strip=True), 140)
            if len(t_p) >= 6 and t_p != img_desc_txt and t_p != alt_txt:
                prev_txt = t_p
                break
        for next_el in anchor_block.find_all_next(["em", "figcaption", "p", "div", "span"], limit=6):
            t_n = _clean_snippet(next_el.get_text(" ", strip=True), 140)
            if len(t_n) >= 6 and t_n != img_desc_txt and t_n != alt_txt:
                next_txt = t_n
                break

        best_cap = img_desc_txt or alt_txt
        if not best_cap and next_txt and any(m in next_txt for m in ("ⓒ", "사진=", "제공", "연합뉴스", "뉴스1", "뉴시스", "공동취재")):
            best_cap = next_txt
        return {
            "alt": alt_txt,
            "img_desc": img_desc_txt,
            "caption": best_cap,
            "prev_text": prev_txt,
            "next_text": next_txt,
        }

    def _add_candidate(raw_url: str, caption: str = "", meta_ctx: dict = None) -> None:
        if not raw_url:
            return
        src_u = urllib.parse.urljoin(out["url"], str(raw_url).strip())
        if _is_bad_press_image_url(src_u):
            return
        if src_u not in cands and len(cands) < 16:
            cands.append(src_u)
        cap_clean = re.sub(r"\s+", " ", str(caption or "")).strip()
        if cap_clean and src_u not in photo_captions:
            photo_captions[src_u] = cap_clean
        if src_u not in photo_meta_map:
            ctx = dict(meta_ctx or {})
            if cap_clean and not ctx.get("caption"):
                ctx["caption"] = cap_clean
            ctx.setdefault("alt", "")
            ctx.setdefault("img_desc", "")
            ctx.setdefault("prev_text", "")
            ctx.setdefault("next_text", "")
            ctx["article_title"] = out.get("title", "")
            ctx["article_url"] = out.get("url", "")
            ctx["outlet"] = out.get("outlet", "")
            photo_meta_map[src_u] = ctx

    for img_el in body_imgs:
        src = (
            img_el.get("data-org-src")
            or img_el.get("data-original")
            or img_el.get("data-lazy-src")
            or img_el.get("data-src")
            or img_el.get("src")
            or ""
        ).strip()
        ctx = _extract_img_context(img_el)
        _add_candidate(src, ctx.get("caption", ""), meta_ctx=ctx)

    # 조선일보(chosun.com) 등 Fusion.globalContent / 내부 스크립트 JSON에서 본문 보도사진 + 캡션 추출
    def _walk_json_images(node):
        if isinstance(node, dict):
            if node.get("type") == "image" and node.get("url"):
                _add_candidate(node.get("url"), node.get("caption") or node.get("subtitle") or "")
            elif node.get("content_type") == "image" and (node.get("url") or node.get("src")):
                _add_candidate(node.get("url") or node.get("src"), node.get("caption") or "")
            elif isinstance(node.get("additional_properties"), dict) and node.get("url"):
                u_val = str(node.get("url"))
                if re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", u_val, re.I):
                    _add_candidate(u_val, node.get("caption") or node.get("subtitle") or "")
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk_json_images(v)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk_json_images(item)

    fusion_match = re.search(r"Fusion\.globalContent\s*=\s*(\{.*?\})\s*;\s*(?:Fusion\.|</script>)", html, re.S)
    if fusion_match:
        try:
            fusion_obj = json.loads(fusion_match.group(1))
            _walk_json_images(fusion_obj)
        except Exception:
            pass

    if not cands:
        for sc_tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_ld = (sc_tag.string or "").strip()
            if not raw_ld:
                continue
            try:
                ld_obj = json.loads(raw_ld)
                items = ld_obj if isinstance(ld_obj, list) else [ld_obj]
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    img_field = it.get("image")
                    if isinstance(img_field, str):
                        _add_candidate(img_field)
                    elif isinstance(img_field, dict) and img_field.get("url"):
                        _add_candidate(img_field["url"], img_field.get("caption") or "")
                    elif isinstance(img_field, list):
                        for entry in img_field:
                            if isinstance(entry, str):
                                _add_candidate(entry)
                            elif isinstance(entry, dict) and entry.get("url"):
                                _add_candidate(entry["url"], entry.get("caption") or "")
            except Exception:
                pass

    # 본문 컨테이너에서 1장도 못 찾았을 때만 og:image / twitter:image 보조 사용
    if not cands:
        for meta_attr in [
            {"property": "og:image"},
            {"name": "twitter:image"},
            {"property": "twitter:image"},
        ]:
            for t in soup.find_all("meta", attrs=meta_attr):
                _add_candidate(t.get("content") or "")
    out["photo_candidates"] = cands
    out["photo_captions"] = photo_captions
    out["photo_meta_map"] = photo_meta_map

    # 본문 텍스트 추출: 1) 엄격한 본문 컨테이너(#dic_area, #contentArea 등)에서 관련기사/추천/댓글 노이즈 제거 후 추출
    # 2) 실패 시 정제된 HTML에 대해 trafilatura(favor_precision=True) 사용
    def _clean_extracted_text(raw_txt: str) -> str:
        t = (raw_txt or "").strip()
        # 본문 하단 꼬리 섹션('관련 기사', '추천 뉴스', '많이 본 뉴스', '인기 글', '함께 볼만한 기사', '댓글') 이후 제거
        tail_pat = re.compile(
            r"(?:^|\n)\s*(?:\[?\s*(?:관련\s*기사|추천\s*(?:뉴스|글|기사)|많이\s*본\s*(?:뉴스|기사)|"
            r"인기\s*(?:글|뉴스|기사)|함께\s*볼\s*만한\s*기사|당신만\s*모르는|댓글\s*\d*|베스트\s*댓글)\s*\]?)\s*(?:\n|$)",
            re.I,
        )
        m_tail = tail_pat.search(t)
        if m_tail and m_tail.start() >= 80:
            t = t[: m_tail.start()].strip()
        return re.sub(r"\s+", " ", t).strip()[:5000]

    def _strip_noise_from_container(node) -> None:
        for bad in list(node.find_all(["script", "style", "noscript", "iframe", "aside", "nav", "footer", "header", "form", "button"])):
            bad.decompose()
        for el in list(node.find_all(True)):
            if getattr(el, "attrs", None) is None:
                continue
            cls = " ".join(el.get("class") or [])
            pid = el.get("id") or ""
            if exclude_ancestor_pat.search(cls) or exclude_ancestor_pat.search(pid):
                el.decompose()

    main_container_text = ""
    for sel in strict_body_selectors + ["article"]:
        c_node = soup.select_one(sel)
        if c_node:
            c_copy = BeautifulSoup(str(c_node), "html.parser")
            _strip_noise_from_container(c_copy)
            cand_txt = _clean_extracted_text(c_copy.get_text("\n", strip=True))
            if len(cand_txt) >= 80:
                main_container_text = cand_txt
                break

    if main_container_text:
        out["text"] = main_container_text
    else:
        try:
            soup_clean = BeautifulSoup(html, "html.parser")
            _strip_noise_from_container(soup_clean)
            ext = trafilatura.extract(
                str(soup_clean),
                url=out["url"],
                output_format="json",
                with_metadata=True,
                include_images=False,
                include_links=False,
                include_comments=False,
                favor_precision=True,
            )
            if ext:
                parsed = json.loads(ext)
                out["text"] = _clean_extracted_text(parsed.get("text") or "")
                if not out["title"] and parsed.get("title"):
                    out["title"] = parsed["title"].strip()
                if parsed.get("date"):
                    out["published_at"] = parsed["date"].strip()[:10]
        except Exception:
            pass

    if len(out["text"]) < 80:
        body_el = soup.select_one("#dic_area, #contentArea, article, .article_body, .news_view, .view_con")
        if body_el:
            b_copy = BeautifulSoup(str(body_el), "html.parser")
            _strip_noise_from_container(b_copy)
            out["text"] = _clean_extracted_text(b_copy.get_text("\n", strip=True))

    out["ok"] = bool(out["title"] and len(out["text"]) >= 60)
    return out


def _compute_dhash(im) -> int:
    """Pillow 이미지의 64비트 dHash(지각적 차이 해시)를 계산합니다."""
    from PIL import Image
    gray = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(gray.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            if px[base + col] > px[base + col + 1]:
                bits |= 1 << (row * 8 + col)
    return bits


def _is_near_duplicate_dhash(dhash_val: int, seen_hashes: set, max_dist: int = 8) -> bool:
    """동일 장면·다른 해상도·재압축 이미지를 dHash 해밍 거리로 판별합니다."""
    for item in seen_hashes:
        if isinstance(item, str) and item.startswith("dhash:"):
            try:
                prev = int(item[6:])
                if bin(dhash_val ^ prev).count("1") <= max_dist:
                    return True
            except Exception:
                pass
    return False


def _expand_highres_image_urls(img_url: str) -> list:
    """네이버엔터(?type=w647 등) 및 언론사 썸네일 파라미터를 제거한 고해상도 원본 URL 후보를 우선순위로 반환."""
    import urllib.parse

    candidates = []
    if not img_url:
        return candidates
    parsed = urllib.parse.urlparse(img_url)
    host = (parsed.netloc or "").lower()
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

    # 1) 네이버 뉴스 이미지 CDN: ?type=w647, ?type=nf... 제거 시 원본 고해상도 반환
    if "pstatic.net" in host and parsed.query:
        if "type" in qs:
            clean_url = urllib.parse.urlunparse(parsed._replace(query="", fragment=""))
            candidates.append(clean_url)
            # 일부 경로에서 query 제거가 403/404일 경우 w2000 시도
            qs_hi = dict(qs)
            qs_hi["type"] = ["w2000"]
            hi_query = urllib.parse.urlencode(qs_hi, doseq=True)
            candidates.append(urllib.parse.urlunparse(parsed._replace(query=hi_query, fragment="")))

    # 2) 일반 언론사 리사이즈 쿼리 (?w=640, ?width=640, ?resize=...) 제거 시도
    resize_keys = {"w", "width", "h", "height", "resize", "thumb", "size"}
    if parsed.query and any(k.lower() in resize_keys for k in qs):
        kept = {k: v for k, v in qs.items() if k.lower() not in resize_keys}
        new_q = urllib.parse.urlencode(kept, doseq=True)
        stripped_url = urllib.parse.urlunparse(parsed._replace(query=new_q, fragment=""))
        if stripped_url not in candidates:
            candidates.append(stripped_url)

    if img_url not in candidates:
        candidates.append(img_url)
    return candidates


def _download_valid_press_photos(candidates: list, save_dir: Path, start_idx: int, seen_hashes: set, seen_urls: set, max_count: int = 9, referer: str = "") -> list:
    """
    후보 이미지 URL을 모두 순서대로 다운로드해 Pillow로 검증:
    - 불량/기본 아이콘·기자 프로필·배너·SNS 버튼·추적 픽셀 제외
    - 가로 500px 미만 / 세로 280px 미만 제외
    - 작은 정사각형 썸네일 아이콘(max(w,h) < 600 & 정사각형 근처) 제외
    - 극단적 배너 비율(3.0 초과 / 0.35 미만) 제외
    - URL 및 SHA-256 중복 이미지 제외
    최대 max_count장까지 유효한 사진 목록을 반환합니다.
    """
    import hashlib
    import io
    import urllib.parse
    import requests
    from PIL import Image

    save_dir.mkdir(parents=True, exist_ok=True)
    headers = dict(PRESS_HEADERS)
    if referer:
        headers["Referer"] = referer

    saved = []
    cur_idx = start_idx
    for img_url in candidates:
        if len(saved) >= max_count:
            break
        if _is_bad_press_image_url(img_url):
            continue
        norm_url = img_url.split("#")[0]
        if norm_url in seen_urls:
            continue
        try:
            r = None
            chosen_url = img_url
            im = None
            for cand_u in _expand_highres_image_urls(img_url):
                try:
                    resp_try = requests.get(cand_u, headers=headers, timeout=10)
                    if resp_try.status_code != 200 or len(resp_try.content) < 8_000:
                        continue
                    ctype = (resp_try.headers.get("Content-Type") or "").lower()
                    if ctype and "image" not in ctype and "octet-stream" not in ctype:
                        continue
                    im_try = Image.open(io.BytesIO(resp_try.content))
                    im_try.load()
                    r = resp_try
                    im = im_try
                    chosen_url = cand_u
                    break
                except Exception:
                    continue
            if r is None or im is None:
                continue
            w, h = im.size
            if w < 600 or h < 280:
                continue
            ratio = w / max(1, h)
            if ratio > 3.0 or ratio < 0.35:
                continue
            # 작은 정사각형 썸네일 아이콘 필터 (고해상도·대용량 정사각형 보도사진은 허용)
            if max(w, h) < 520 and len(r.content) < 25_000 and 0.85 <= ratio <= 1.15:
                continue
            digest = hashlib.sha256(r.content).hexdigest()
            if digest in seen_hashes:
                continue
            dhash_val = _compute_dhash(im)
            if _is_near_duplicate_dhash(dhash_val, seen_hashes, max_dist=8):
                continue
            seen_hashes.add(digest)
            seen_hashes.add(f"dhash:{dhash_val}")
            seen_urls.add(norm_url)

            orig_name = Path(urllib.parse.urlparse(chosen_url).path).name or f"press_{cur_idx:02d}.jpg"
            fname = f"press_{cur_idx:02d}.jpg"
            fpath = save_dir / fname
            im.convert("RGB").save(fpath, "JPEG", quality=92, subsampling=0)
            saved.append({
                "ok": True,
                "source_image_url": img_url,
                "image_url": chosen_url,
                "original_filename": orig_name,
                "local_path": str(fpath),
                "width": w,
                "height": h,
                "sha256": digest,
                "dhash": str(dhash_val),
            })
            cur_idx += 1
        except Exception:
            continue
    return saved


def _search_naver_news_urls(query: str, max_urls: int = 28, sort: int = 1) -> list:
    """네이버 뉴스 검색 결과에서 실제 국내 언론사 기사 URL(중복 도메인 최소화)을 수집."""
    import urllib.parse
    import requests
    from bs4 import BeautifulSoup

    encoded = urllib.parse.quote(query)
    search_url = f"https://search.naver.com/search.naver?where=news&sort={sort}&query={encoded}"
    urls = []
    seen = set()
    blocked_domains = (
        "search.naver.com", "nid.naver.com", "help.naver.com", "blog.naver.com",
        "cafe.naver.com", "kin.naver.com", "dict.naver.com", "shopping.naver.com",
        "media.naver.com", "newsstand.naver.com", "youtube.com", "youtu.be",
        "instagram.com", "facebook.com", "twitter.com", "x.com", "tistory.com",
        "google.com", "daum.net", "kakao.com",
    )
    try:
        resp = requests.get(search_url, headers=PRESS_HEADERS, timeout=12)
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not re.match(r"^https?://", href):
                continue
            dom = _extract_domain(href)
            if not dom or any(dom == b or dom.endswith("." + b) for b in blocked_domains):
                continue
            parsed_u = urllib.parse.urlparse(href)
            if (parsed_u.path or "/") in ("", "/") and not parsed_u.query:
                continue
            is_naver_article = dom in ("n.news.naver.com", "news.naver.com", "m.entertain.naver.com", "entertain.naver.com") and "/article/" in href
            is_press_domain = any(dom == k or dom.endswith("." + k) for k in OUTLET_DOMAIN_MAP if k not in ("n.news.naver.com", "m.entertain.naver.com", "entertain.naver.com", "v.daum.net"))
            is_article_like = bool(re.search(r"/(article|news|view|read|ent|entertain|contents)/|idxno=|art_id=", href, re.I))
            if not (is_naver_article or is_press_domain or is_article_like):
                continue
            clean = href.split("#")[0]
            if clean in seen:
                continue
            seen.add(clean)
            urls.append(clean)
            if len(urls) >= max_urls:
                break
    except Exception as e:
        print(f"  [안내] 네이버 뉴스 검색 실패: {e}")
    return urls


def _detect_editorial_mode_early(category: str, title: str, text: str = "") -> str:
    """기사 성격에 따라 tribute / visual / briefing 에디토리얼 모드를 조기 분류."""
    head = f"{title} {(text or '')[:400]}"
    if any(kw in head for kw in ("별세", "타계", "영면", "사망", "부고", "작고", "ㅅ망", "추모")):
        return "tribute"
    if category in ("entertainment", "culture", "variety") and any(
        kw in head for kw in ("착장", "화보", "코디", "패션", "스타일링", "산타걸", "공항패션", "드레스", "무대 의상")
    ):
        return "visual"
    return "briefing"


def _is_blocked_section_source(category: str, url: str, outlet: str, title: str, seed_title: str = "") -> str:
    """영화·문화·연예 본질 기사 수집 시 스포츠/골프 등 무관한 섹션 출처 자동 차단."""
    if category not in ("culture", "entertainment", "variety"):
        return ""
    seed_low = (seed_title or "").lower()
    if any(k in seed_low for k in ("골프", "야구", "축구", "농구", "배구", "올림픽", "월드컵")):
        return ""
    u_low = (url or "").lower()
    o_low = (outlet or "").lower()
    t_low = (title or "").lower()
    if any(pat in u_low for pat in ("sports.naver.com", "m.sports.naver.com", "/sports/", "/golf/", "/baseball/", "/soccer/")):
        return f"스포츠 섹션 URL 차단({url[:50]})"
    if any(pat in o_low for pat in ("네이버스포츠", "스포티비", "스포츠조선", "스포츠서울", "스포츠동아", "일간스포츠", "osen")):
        # 단, 연예 기사 제목에 스포츠 섹션이 아닌 일반 보도라면 제목 키워드로 재확인
        if any(sk in t_low for sk in ("골프", "타이거 우즈", "pga", "lpga", "스윙", "야구", "축구", "올림픽", "kbo", "mlb")):
            return f"스포츠/골프 기사 차단({outlet})"
    if any(sk in t_low for sk in ("타이거 우즈", "골프", "pga", "lpga", "프로야구", "프로축구", "kbo", "mlb", "올스타전")):
        return f"무관한 스포츠/골프 키워드 차단({title[:30]})"
    return ""


def _search_wikimedia_commons_images(en_query: str, max_imgs: int = 3) -> list:
    """Wikimedia Commons API로 과거 영화 스틸컷·시상식·감독 시절 등 영문 키워드 고화질 이미지를 1초 만에 검색."""
    import urllib.parse
    import requests

    q = (en_query or "").strip()
    if not q:
        return []
    api_url = (
        "https://commons.wikimedia.org/w/api.php?"
        + urllib.parse.urlencode({
            "action": "query",
            "generator": "search",
            "gsrnamespace": "6",
            "gsrsearch": q,
            "gsrlimit": "8",
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "format": "json",
        })
    )
    out = []
    try:
        resp = requests.get(api_url, headers={"User-Agent": "news-studio-v1/2.0 (editorial)"}, timeout=8)
        if resp.status_code != 200:
            return []
        pages = (resp.json().get("query") or {}).get("pages") or {}
        for _, pg in pages.items():
            infos = pg.get("imageinfo") or []
            if not infos:
                continue
            ii = infos[0]
            mime = str(ii.get("mime") or "").lower()
            w = int(ii.get("width") or 0)
            h = int(ii.get("height") or 0)
            u = str(ii.get("url") or "").strip()
            if not u or mime not in ("image/jpeg", "image/png"):
                continue
            if w < 550 or h < 350 or w > 6000:
                continue
            out.append({"image_url": u, "title": str(pg.get("title") or q), "width": w, "height": h})
            if len(out) >= max_imgs:
                break
    except Exception:
        pass
    return out


def _plan_storyboard_queries(topic: str, body_text: str, editorial_mode: str, main_protagonists: list) -> list:
    """Tribute 및 대형 인물·문화 이슈에서 5컷 스토리보드와 컷별 한국어+영문 타깃 검색 키워드를 선기획."""
    if editorial_mode != "tribute" and not main_protagonists:
        return []
    try:
        client = get_gemini_client()
        subj = ", ".join(main_protagonists[:2]) if main_protagonists else topic
        mode_guide = (
            "이 기사는 추모/부고(Tribute) 기사입니다. 반드시 본문 4컷(cut_index 2, 3, 4, 5) 연대기(2: 배우 전성기·서부극, 3: 감독 데뷔·대표작, 4: 아카데미 수상 등 최고 영예, 5: 90대 말년 투혼·마지막 작품)로 기획하세요."
            if editorial_mode == "tribute"
            else "이 기사는 인물·문화 이슈입니다. 본문 4컷(cut_index 2, 3, 4, 5) 스토리보드로 기획하세요."
        )
        prompt = f"""당신은 매거진 수석 에디터입니다. 아래 기사를 바탕으로 본문 4컷(cut_index 2~5) 스토리보드와 각 컷에 맞는 한국어(`query`) + 영문(`en_query`) 사진 검색 키워드를 JSON으로 기획하세요.
{mode_guide}
- `query`: 한국어 언론사에서 해당 장면을 찾기 좋은 키워드.
- `en_query`: 1960~90년대 과거 시절·영화 스틸컷·오스카 수상·감독 시절 등 아카이브 사진을 찾기 위한 영문 키워드 (예: "Clint Eastwood The Good the Bad and the Ugly", "Clint Eastwood Oscars", "Clint Eastwood film director").

[주인공]: {subj}
[기사 제목]: {topic}
[본문 요약]: {(body_text or '')[:1500]}

JSON만 출력:
```json
{{
  "storyboard": [
    {{"cut_index": 2, "headline": "소제목", "context": "핵심 내용 1줄", "query": "한국어 키워드", "en_query": "English archive keyword"}},
    {{"cut_index": 3, "headline": "소제목", "context": "핵심 내용 1줄", "query": "한국어 키워드", "en_query": "English archive keyword"}},
    {{"cut_index": 4, "headline": "소제목", "context": "핵심 내용 1줄", "query": "한국어 키워드", "en_query": "English archive keyword"}},
    {{"cut_index": 5, "headline": "소제목", "context": "핵심 내용 1줄", "query": "한국어 키워드", "en_query": "English archive keyword"}}
  ]
}}
```"""
        resp = _generate_with_retry(client, prompt, models=("gemini-3.5-flash-lite", "gemini-3.5-flash"))
        parsed = _extract_json_block(resp.text or "")
        items = parsed.get("storyboard") or []
        out = []
        for idx_i, it in enumerate(items[:4], start=2):
            q = str(it.get("query") or "").strip()
            eq = str(it.get("en_query") or "").strip()
            if q or eq:
                out.append({
                    "cut_index": int(it.get("cut_index") or idx_i),
                    "headline": str(it.get("headline") or "").strip(),
                    "context": str(it.get("context") or "").strip(),
                    "query": q,
                    "en_query": eq,
                })
        return out
    except Exception:
        return []


def _resolve_dynamic_url_query(url: str) -> str:
    """MSN 슬라이드쇼(ss-...) 등 JS 동적 URL에서 슬러그 키워드를 추출하고 Gemini 검색으로 실제 기사 검색어를 복원."""
    import urllib.parse

    parsed = urllib.parse.urlparse(url)
    decoded_path = urllib.parse.unquote(parsed.path or "")
    segs = [s for s in decoded_path.split("/") if s and not re.match(r"^(?:ko-kr|en-us|entertainment|news|sports|lifestyle|money|ar-|ss-|vi-)", s, re.I)]
    slug_raw = max(segs, key=len) if segs else decoded_path
    slug_clean = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", slug_raw)
    slug_words = [w for w in slug_clean.split() if len(w) >= 2]
    fallback_q = " ".join(slug_words[:6]).strip()
    if not fallback_q:
        return ""
    try:
        from google.genai import types
        client = get_gemini_client()
        prompt = (
            f"다음 뉴스 슬러그/제목 키워드에 해당하는 최신 한국 뉴스 기사의 핵심 인물 이름과 검색 키워드(4~6단어)만 한 줄로 답하세요.\n"
            f"키워드: {fallback_q}\n"
            f"예시 출력: 강타 정유미 결혼설 공식 입장"
        )
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
        )
        raw_lines = [ln.strip() for ln in (resp.text or "").splitlines() if ln.strip()]
        for ln in raw_lines:
            ans = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", ln).strip()
            if len(ans.split()) >= 2 and ans != fallback_q:
                return " ".join(ans.split()[:6])
    except Exception:
        pass
    return fallback_q


def _extract_protagonists_and_other_people(topic: str, query: str, body_text: str) -> tuple:
    """기사 제목·검색어·본문에서 진짜 주인공(main_protagonists)과 함께 언급된 타인(other_mentioned_people)을 분리 추출."""
    try:
        client = get_gemini_client()
        prompt = f"""아래 뉴스 제목, 검색어, 기사 본문을 보고 JSON으로만 답하세요.
1. main_protagonists: 이 기사의 '핵심 주인공' 인물 이름 목록 (예: ["이세영"], 커플 기사면 ["정유미", "강타"])
2. other_mentioned_people: 본문에 함께 언급되었지만 주인공이 아닌 다른 연예인/유명인 이름 목록 (예: 랭킹 1·2위나 비교 언급된 타인 ["김혜윤", "박은빈"], 없으면 [])

[검색어] {query}
[기사 제목] {topic}
[기사 본문]
{(body_text or '')[:2200]}

JSON만 출력:
{{"main_protagonists": ["이름1"], "other_mentioned_people": ["타인1", "타인2"]}}"""
        resp = _generate_with_retry(client, prompt, models=("gemini-3.5-flash-lite", "gemini-3.5-flash"))
        parsed = _extract_json_block(resp.text or "")
        mains = [str(x).strip() for x in (parsed.get("main_protagonists") or []) if str(x).strip()]
        others = [str(x).strip() for x in (parsed.get("other_mentioned_people") or []) if str(x).strip()]
        others = [o for o in others if o not in mains]
        return mains, others
    except Exception:
        return [], []


def _check_unofficial_capture_hard_cut(img_url: str, meta: dict) -> tuple:
    """
    유튜브·블로그·비공식 영상 캡처 이미지 하드 컷:
    - 유튜브/블로그 도메인 URL이나 캡션·alt에 유튜버/블로그/영상 캡처 흔적이 있으면 즉시 탈락.
    """
    low_url = (img_url or "").lower()
    unofficial_domains = ("ytimg.com", "youtube.com", "youtu.be", "blogfiles.naver.net", "postfiles.pstatic.net", "tistory.com", "brunch.co.kr")
    if any(d in low_url for d in unofficial_domains):
        return True, "유튜브·블로그 출처 이미지 차단"

    cap_alt = " ".join([
        str(meta.get("img_desc") or ""),
        str(meta.get("alt") or ""),
        str(meta.get("caption") or ""),
    ]).strip()
    if cap_alt:
        unofficial_kw = (
            "유튜버", "유튜브 캡처", "유튜브 영상", "유튜브 화면", "유튜브 갈무리",
            "블로그 캡처", "블로그 갈무리", "무비띵크", "영상 캡처", "화면 갈무리",
        )
        for kw in unofficial_kw:
            if kw in cap_alt:
                return True, f"비공식 유튜브·블로그 캡처 차단('{kw}' 감지)"
    return False, ""


def _find_other_person_in_caption(cap_alt: str, main_protagonists: list, other_mentioned_people: list) -> list:
    """캡션·alt에 주인공 외 다른 인물 이름이 명시되었는지 검사 (사건명 수식어에 주인공 이름이 함께 있더라도 타인 이름이 있으면 적발)."""
    hits = []
    for op in (other_mentioned_people or []):
        if op and op not in (main_protagonists or []) and op in cap_alt:
            hits.append(op)
    # 직함이 바로 붙은 2~4자 한글 인명 패턴 보조 탐지 (앞 공백/문자열 시작 경계 필수)
    title_pat = re.compile(
        r"(?:^|[\s,·'\"(\[])([가-힣]{2,4})\s+(?:전\s+|현\s+)?(?:대법원장|대법관|헌법재판소장|헌법재판관|재판관|법원행정처장|"
        r"국회의원|의원|위원장|대표|대변인|장관|차관|총리|대통령|변호사|교수|단장|소추위원|판사|검사|시장|지사)(?:이|가|은|는|도|와|과|\s|$)"
    )
    skip_words = {
        "국회", "사법", "헌재", "대법", "정부", "여당", "야당", "법원", "경찰", "검찰", "재판", "당시", "이후", "이번", "관련",
        "민주당", "국민의힘", "혁신당", "개혁신당", "진보당", "무소속", "소속", "동료", "선배", "후배", "현직", "전직",
        "원내", "당내", "초선", "재선", "중진", "다선", "탄핵", "소추", "수석", "상임", "비례", "지역", "해당", "일부",
    }
    for m in title_pat.finditer(cap_alt):
        cand = m.group(1)
        if cand not in (main_protagonists or []) and cand not in skip_words and not cand.endswith(("민주당", "의힘", "혁신당", "진보당", "당", "단", "부", "원")) and cand not in hits:
            hits.append(cand)
    return hits


def _check_caption_hard_cut(
    meta: dict,
    article_title: str,
    main_protagonists: list,
    other_mentioned_people: list,
) -> tuple:
    """
    하드 컷 규칙:
    - 사진의 캡션(img_desc/figcaption)·alt에 타인 이름이 명시되어 있으면(수식어에 주인공 이름이 있더라도) 무조건 즉시 탈락.
    - 캡션·alt에 주인공 이름이 없고 기사 제목에 타인 이름이 있고 주인공 이름이 없으면 즉시 탈락.
    - 캡션·alt가 비어 있고 직전/직후 문단(prev_text/next_text)이 타인 이름표로 보이면 탈락.
    반환: (is_rejected: bool, reason: str)
    """
    if not main_protagonists:
        return False, ""

    cap_alt = " ".join([
        str(meta.get("img_desc") or ""),
        str(meta.get("alt") or ""),
        str(meta.get("caption") or ""),
    ]).strip()
    title_str = str(article_title or "").strip()

    has_main_in_cap = any(mp in cap_alt for mp in main_protagonists)
    hit_other_in_cap = _find_other_person_in_caption(cap_alt, main_protagonists, other_mentioned_people)
    if hit_other_in_cap:
        # 주인공이 캡션에 명시돼 있고 타인이 사건 수식어('OO 탄핵/발의/소추/반대' 등)로만 언급된 경우, AI 비전 판독으로 넘긴다.
        if has_main_in_cap:
            non_event_others = []
            for op in hit_other_in_cap:
                event_pat = re.compile(rf"{re.escape(op)}(?:\s+(?:전\s+|현\s+)?(?:대법원장|대법관|대통령|장관|대표|의원))?\s*(?:탄핵|소추|발의|심판|파면|반대|규탄|사퇴|기소|수사|재판)")
                if not event_pat.search(cap_alt):
                    non_event_others.append(op)
            if non_event_others:
                return True, f"HTML 캡션·alt 타인 명시 차단({', '.join(non_event_others)} 명시 — 주인공과 다른 인물 오보 방지)"
        else:
            return True, f"HTML 캡션·alt 타인 명시 차단({', '.join(hit_other_in_cap)} 명시 — 주인공과 다른 인물 오보 방지)"

    has_main_in_title = any(mp in title_str for mp in main_protagonists)
    hit_other_in_title = [op for op in (other_mentioned_people or []) if op in title_str]
    if hit_other_in_title and not has_main_in_title and not has_main_in_cap:
        return True, f"기사 제목 타인 단독 차단({', '.join(hit_other_in_title)} 명시, 주인공 미포함)"

    # 캡션·alt가 전혀 없을 때는 직전/직후 문단 중 짧은 이름표 형태도 보조 확인
    if not cap_alt:
        near_txt = f"{meta.get('prev_text', '')} {meta.get('next_text', '')}".strip()
        has_main_near = any(mp in near_txt for mp in main_protagonists)
        hit_other_near = [op for op in (other_mentioned_people or []) if op in near_txt]
        if hit_other_near and not has_main_near and not has_main_in_title:
            return True, f"인접 문단 타인 이름표 차단({', '.join(hit_other_near)})"

    return False, ""


def ingest_press_photo(
    category: str,
    query: str = "",
    input_url: str = "",
    work_dir: Path = None,
    max_articles: int = 3,
    seed_only: bool = False,
    append_existing: bool = False,
    fast_single: bool = False,
) -> dict:
    """
    --photo-mode press_photo 전용 수집기:
    1) --seed-only 시 대표 기사 1건만 우선 수집 (속도 최적화)
    2) --append 시 기존 raw_sources.json 및 합격 사진을 유지한 채 새로운 언론사만 추가 수집
    3) 최대 수집 언론사 수는 대표 1곳 + 추가 최대 2곳(max_articles=3)으로 제한
    """
    if work_dir is None:
        work_dir = SKILL_DIR / "work" / f"run_{category}"
    photo_dir = work_dir / "temp_press_photos"
    rejected_dir = work_dir / "rejected_photos"
    ev_dir = work_dir / "evidence"
    photo_dir.mkdir(parents=True, exist_ok=True)
    rejected_dir.mkdir(parents=True, exist_ok=True)
    ev_dir.mkdir(parents=True, exist_ok=True)

    existing_raw_path = work_dir / "raw_sources.json"
    existing_raw = {}
    if append_existing and existing_raw_path.exists():
        try:
            existing_raw = json.loads(existing_raw_path.read_text(encoding="utf-8"))
        except Exception:
            existing_raw = {}

    if not existing_raw:
        # 이전 실행의 임시 보도사진 및 격리 폴더 정리 (새 기사와 섞임 방지)
        for pat in ("press_*.jpg", "split_*.jpg", "split2_*.jpg", "split2v_*.jpg", "clean_*.jpg", "anchor_*.jpg"):
            for old_p in photo_dir.glob(pat):
                try:
                    old_p.unlink()
                except OSError:
                    pass
        for old_r in rejected_dir.glob("*"):
            try:
                if old_r.is_file():
                    old_r.unlink()
            except OSError:
                pass

    today_ymd = datetime.date.today().strftime("%Y%m%d")
    today_iso = datetime.date.today().isoformat()
    candidate_urls = []
    search_q = query.strip()

    prefetched = {}
    if input_url:
        print(f"  [1/4] 대표 기사 URL 분석 중: {input_url}")
        u0 = input_url.strip()
        is_dynamic_portal = any(d in u0.lower() for d in ("msn.com/", "zum.com/"))
        first_art = _extract_article_and_photo(u0)
        t_chk = (first_art.get("title") or "").strip().upper()
        b_chk = (first_art.get("text") or "").strip()
        if is_dynamic_portal or t_chk in ("", "MSN", "NAVER", "DAUM") or len(b_chk) < 120:
            print("  [동적/포털 URL 우회] URL 슬러그 + 검색으로 원본 기사 키워드 복원 중...")
            resolved_q = _resolve_dynamic_url_query(u0)
            if not search_q and resolved_q:
                search_q = resolved_q
        else:
            candidate_urls.append(u0)
            prefetched[u0] = first_art
        if not search_q:
            # 제목에서 핵심 검색어 추출 + 본문 첫 3문장의 주요 인물명/키워드 보강
            raw_t = re.sub(r"\|\s*[^|]+$", " ", first_art.get("title", ""))
            raw_t = re.sub(r"\[[^\]]*\]|\([^)]*\)|\"[^\"]*\"|'[^']*'", " ", raw_t)
            raw_t = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", raw_t)
            toks = [t for t in raw_t.split() if len(t) >= 2 and t not in ("뉴스", "기사", "종합", "포토")][:4]
            # 본문 앞부분에서 출연진/프로그램명 등 핵심 고유명사 보강 (최대 5단어)
            body_head = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", first_art.get("text", "")[:350])
            for bt in body_head.split():
                if len(bt) >= 2 and bt not in toks and bt not in ("오늘", "오는", "이날", "방송", "공개", "출연", "모습", "예정", "기자", "사진"):
                    if any(bt.endswith(sf) for sf in ("진", "나", "규", "석", "호", "수", "민", "희", "영", "준", "원", "우")):
                        toks.append(bt)
                        if len(toks) >= 5:
                            break
            search_q = " ".join(toks[:5])
    if not search_q:
        # 최신 키워드 자동 선택
        rss_defaults = {
            "society": "오늘 사회 뉴스",
            "economy": "오늘 경제 뉴스",
            "politics": "오늘 정치 뉴스",
            "culture": "오늘 문화 뉴스",
            "entertainment": "오늘 연예 뉴스",
            "variety": "오늘 방송 예능",
            "sports": "오늘 스포츠 뉴스",
        }
        rss_seed = _fetch_google_news_rss(rss_defaults.get(category, "오늘 한국 뉴스"), max_items=3)
        if rss_seed:
            t0 = re.sub(r"[-|·].*$", "", rss_seed[0]["title"])
            t0 = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", t0)
            search_q = " ".join([w for w in re.sub(r"[^0-9A-Za-z가-힣\s]", " ", t0).split() if len(w) >= 2][:3])
        else:
            search_q = rss_defaults.get(category, "한국 뉴스")

    # 에디토리얼 모드 조기 판별 (tribute / visual / briefing)
    seed_t0 = (prefetched[candidate_urls[0]].get("title", "") if (candidate_urls and candidate_urls[0] in prefetched) else "")
    seed_b0 = (prefetched[candidate_urls[0]].get("text", "") if (candidate_urls and candidate_urls[0] in prefetched) else "")
    editorial_mode = str(existing_raw.get("editorial_mode") or _detect_editorial_mode_early(category, seed_t0 or search_q, seed_b0))
    storyboard_plan = list(existing_raw.get("storyboard_plan") or []) if existing_raw else []
    url_cut_hint_map: dict = {}

    if seed_only and input_url and candidate_urls:
        print(f"  [2/4] 대표 기사 단독 수집 모드(--seed-only, mode={editorial_mode}) -> 추가 언론사 검색 생략")
        seed_title = prefetched[candidate_urls[0]].get("title", "") if candidate_urls[0] in prefetched else ""
        seed_text = prefetched[candidate_urls[0]].get("text", "") if candidate_urls[0] in prefetched else ""
        main_protagonists, other_mentioned_people = _extract_protagonists_and_other_people(
            seed_title or search_q, search_q, seed_text
        )
        person_locked_in_title = bool(main_protagonists and (not seed_title or any(mp in seed_title for mp in main_protagonists)))
        if main_protagonists and person_locked_in_title:
            print(f"  [인물 잠금] 주인공: {main_protagonists} | 함께 언급된 타인(차단 대상): {other_mentioned_people or ['(없음)']}")
        elif main_protagonists:
            main_protagonists = []
            other_mentioned_people = []
    else:
        print(f"  [2/4] 다중 언론사 기사 검색 중 (키워드: '{search_q}', mode={editorial_mode})...")
        # 주인공 및 타인 목록 사전 추출 (제목 고정 검색 + HTML 캡션 하드 컷용)
        seed_title = str(existing_raw.get("topic") or "") if existing_raw else ""
        seed_text = str(existing_raw.get("source_excerpt") or "") if existing_raw else ""
        if prefetched:
            first_pre = next(iter(prefetched.values()))
            seed_title = first_pre.get("title", "") or seed_title
            seed_text = first_pre.get("text", "") or seed_text
        main_protagonists, other_mentioned_people = _extract_protagonists_and_other_people(
            seed_title or search_q, search_q, seed_text
        )
        person_locked_in_title = bool(main_protagonists and (not seed_title or any(mp in seed_title for mp in main_protagonists)))
        if main_protagonists and person_locked_in_title:
            print(f"  [인물 잠금] 주인공: {main_protagonists} | 함께 언급된 타인(차단 대상): {other_mentioned_people or ['(없음)']}")
            # 검색 키워드에 주인공 이름이 빠져 있으면 강제 고정
            if main_protagonists[0] not in search_q:
                search_q = f"{main_protagonists[0]} {search_q}".strip()
        elif main_protagonists:
            print(f"  [작품·이슈 중심] 대표 제목에 특정 인물 미포함 -> 작품/주제 키워드('{search_q}') 기준 수집 (참고 인물: {main_protagonists})")
            main_protagonists = []
            other_mentioned_people = []

        # Tribute 또는 대형 인물·문화 이슈는 스토리보드 선기획 후 컷별 타깃 키워드 수집 병행
        if not storyboard_plan and (editorial_mode == "tribute" or (category in ("culture", "entertainment") and main_protagonists)):
            storyboard_plan = _plan_storyboard_queries(seed_title or search_q, seed_text, editorial_mode, main_protagonists)
            if storyboard_plan:
                print(f"  [스토리보드 선기획] {len(storyboard_plan)}컷 타깃 키워드 확보: {[s['query'] for s in storyboard_plan]}")

        for sb_item in storyboard_plan:
            sb_q = sb_item["query"]
            for u in _search_naver_news_urls(sb_q, max_urls=4, sort=0):
                if u not in candidate_urls:
                    candidate_urls.append(u)
                    url_cut_hint_map[u] = sb_item

        naver_urls = _search_naver_news_urls(search_q, max_urls=15)
        for u in naver_urls:
            if u not in candidate_urls:
                candidate_urls.append(u)

        # 검색 결과가 6건 미만이면 짧은 3단어 키워드로 2차 확장 검색 (반드시 주인공 이름 고정)
        if len(candidate_urls) < 6 and len(search_q.split()) > 3:
            short_q = " ".join(search_q.split()[:3])
            if main_protagonists and main_protagonists[0] not in short_q:
                short_q = f"{main_protagonists[0]} {short_q}".strip()
            for u in _search_naver_news_urls(short_q, max_urls=10):
                if u not in candidate_urls:
                    candidate_urls.append(u)

        # 2차 확장 검색: 주인공 다양한 구도(기자회견, 국회, 발언, 포토) 확보
        if main_protagonists:
            _lead_p = main_protagonists[0]
            for _ext_q in (
                f"{_lead_p} 기자회견",
                f"{_lead_p} 국회",
                f"{_lead_p} 발언",
                f"{_lead_p} 포토",
            ):
                for u in _search_naver_news_urls(_ext_q, max_urls=6):
                    if u not in candidate_urls:
                        candidate_urls.append(u)

        # 3차 확장 검색: 기사 맥락에 맞는 서브 피사체(관련 인물·기관·장소) 자동 확보
        _sub_queries: list[str] = []
        _body_blob = f"{seed_title or ''} {prefetched_excerpt if 'prefetched_excerpt' in locals() else ''}"
        for _op in other_mentioned_people[:2]:
            if _op and _op not in (main_protagonists or []):
                _sub_queries.append(_op)
        for _ctx_kw in ("국회 본회의장", "헌법재판소", "대법원", "의원총회", "국회 소통관"):
            if _ctx_kw in _body_blob or _ctx_kw.split()[0] in _body_blob:
                _sub_queries.append(_ctx_kw)
        for _sq in _sub_queries[:4]:
            for u in _search_naver_news_urls(_sq, max_urls=5):
                if u not in candidate_urls:
                    candidate_urls.append(u)

        # 네이버 검색 결과가 적으면 Google News RSS 보조
        if len(candidate_urls) < 4:
            try:
                rss_items = _fetch_google_news_rss(search_q, max_items=6)
                for it in rss_items:
                    if it.get("url") and it["url"] not in candidate_urls:
                        candidate_urls.append(it["url"])
            except Exception:
                pass

    print(f"  [3/4] 기사 본문 + 보도사진 추출 및 필터링 중 (후보 {len(candidate_urls)}건, 최대 기사 {max(1, max_articles)}건)...")
    sources = list(existing_raw.get("sources") or []) if existing_raw else []
    visual_rights = []
    photo_meta_records = []
    seen_hashes = set()
    seen_urls = {str(s.get("url") or "") for s in sources if s.get("url")}
    seen_outlets = {str(s.get("outlet") or "").strip() for s in sources if s.get("outlet")}
    seen_titles = {re.sub(r"[^0-9A-Za-z가-힣]+", "", str(s.get("title") or ""))[:28] for s in sources if s.get("title")}
    body_excerpts = [str(existing_raw.get("source_excerpt") or "")] if existing_raw and existing_raw.get("source_excerpt") else []
    existing_press_photos = list(existing_raw.get("press_photos") or []) if existing_raw else []
    for ep in existing_press_photos:
        if ep.get("image_url"):
            seen_urls.add(str(ep["image_url"]))
    existing_max_idx = 0
    for pf in photo_dir.glob("press_*.jpg"):
        m_idx = re.match(r"press_(\d+)", pf.stem)
        if m_idx:
            existing_max_idx = max(existing_max_idx, int(m_idx.group(1)))
    photo_count = max(len(existing_press_photos), existing_max_idx)
    max_total_photos = 14
    min_diverse_photos = 6
    base_max_articles = max(1, max_articles)
    expanded_max_articles = max(base_max_articles, 10)
    if existing_raw:
        print(f"  [누적 수집] 기존 기사 {len(sources)}건 / 기존 사진 {len(existing_press_photos)}장 유지 -> 새 언론사 추가 탐색")

    for u in candidate_urls:
        cur_unique_cnt = len(existing_press_photos) + len(visual_rights)
        if len(sources) >= base_max_articles and cur_unique_cnt >= min_diverse_photos:
            break
        if len(sources) >= expanded_max_articles:
            break
        if len(sources) >= base_max_articles and cur_unique_cnt < min_diverse_photos:
            print(f"    -> [사진 다양성 추가 탐색] 현재 고유 사진 {cur_unique_cnt}장 (< {min_diverse_photos}장) — 교차 검색 기사에서 다른 구도 사진 추가 확보 중...")
        if u in seen_urls:
            continue
        sec_block = _is_blocked_section_source(category, u, "", "", seed_title=seed_title or search_q)
        if sec_block:
            print(f"    -> [섹션 차단] {sec_block}")
            continue
        art = prefetched.get(u) or _extract_article_and_photo(u)
        if not art["ok"]:
            continue
        sec_block2 = _is_blocked_section_source(category, art.get("url", u), art.get("outlet", ""), art.get("title", ""), seed_title=seed_title or search_q)
        if sec_block2:
            print(f"    -> [섹션 차단] {sec_block2}")
            continue
        if existing_raw and art.get("outlet") and art["outlet"].strip() in seen_outlets:
            continue

        # 첫 번째 수집 기사에서 아직 주인공/타인 추출이 안 된 경우 보완 추출 (대표 제목에 인물이 있을 때만 잠금)
        if not main_protagonists and person_locked_in_title and art.get("text"):
            main_protagonists, other_mentioned_people = _extract_protagonists_and_other_people(
                art.get("title", ""), search_q, art.get("text", "")
            )
            if main_protagonists:
                print(f"  [인물 잠금 보완] 주인공: {main_protagonists} | 타인 차단 대상: {other_mentioned_people or ['(없음)']}")

        # 교차 검색 기사 제목 잠금:
        # - 인물 중심 기사: 추가 기사 제목에 주인공 이름 포함 필수
        # - 작품/이슈 중심 기사: 대표 검색어 핵심 토큰(2글자 이상) 중 1개 이상 포함 필수
        is_primary_article = (input_url and u == input_url.strip()) or (len(sources) == 0 and not input_url)
        skip_photos_by_title = False
        if not is_primary_article and main_protagonists:
            title_t = art.get("title", "")
            has_main_t = any(mp in title_t for mp in main_protagonists)
            has_other_t = any(op in title_t for op in other_mentioned_people)
            if not has_main_t:
                print(f"    -> [교차검색 제목 차단·폐기] {art['outlet']} | '{title_t[:36]}' (주인공 이름 미포함)")
                continue
            elif has_other_t and len(main_protagonists) == 1 and "스타랭킹" not in title_t and "랭킹" not in title_t and not title_t.startswith(main_protagonists[0]):
                # 타인과 함께 제목에 걸렸는데 주인공 중심 기사가 아닌 경우 주의 표시(캡션 하드컷으로 정밀 판정)
                pass
        elif not is_primary_article and not main_protagonists:
            title_t = art.get("title", "")
            core_toks = [w for w in re.sub(r"[^0-9A-Za-z가-힣\s]", " ", search_q).split() if len(w) >= 2][:3]
            if core_toks and not any(tok in title_t for tok in core_toks):
                print(f"    -> [교차검색 주제 차단·폐기] {art['outlet']} | '{title_t[:36]}' (핵심 주제어 미포함)")
                continue

        norm_title = re.sub(r"[^0-9A-Za-z가-힣]+", "", art["title"])[:28]
        if norm_title and norm_title in seen_titles:
            continue
        if norm_title:
            seen_titles.add(norm_title)
        if art.get("outlet"):
            seen_outlets.add(art["outlet"].strip())
        seen_urls.add(u)
        saved_list = []
        remaining = max_total_photos - photo_count
        if art["photo_candidates"] and remaining > 0 and not skip_photos_by_title:
            saved_list = _download_valid_press_photos(
                art["photo_candidates"],
                photo_dir,
                start_idx=photo_count + 1,
                seen_hashes=seen_hashes,
                seen_urls=seen_urls,
                max_count=remaining,
                referer=art["url"],
            )
        kept_saved_list = []
        meta_map = art.get("photo_meta_map") or {}
        for p_info in saved_list:
            src_u_key = p_info.get("source_image_url") or p_info["image_url"]
            m_ctx = meta_map.get(src_u_key) or meta_map.get(p_info["image_url"]) or {}
            cap_text = m_ctx.get("caption") or (art.get("photo_captions") or {}).get(src_u_key, "") or (art.get("photo_captions") or {}).get(p_info["image_url"], "")
            hard_cut, hc_reason = _check_unofficial_capture_hard_cut(p_info["image_url"], m_ctx)
            if not hard_cut:
                hard_cut, hc_reason = _check_caption_hard_cut(
                    m_ctx,
                    art.get("title", ""),
                    main_protagonists,
                    other_mentioned_people,
                )
            lp_path = Path(p_info["local_path"])
            sb_hint = url_cut_hint_map.get(u) or {}
            meta_entry = {
                "filename": lp_path.name,
                "local_path": str(lp_path),
                "outlet": art["outlet"],
                "article_title": art["title"],
                "article_url": art["url"],
                "image_url": p_info["image_url"],
                "alt": m_ctx.get("alt", ""),
                "img_desc": m_ctx.get("img_desc", ""),
                "caption": cap_text,
                "prev_text": m_ctx.get("prev_text", ""),
                "next_text": m_ctx.get("next_text", ""),
                "target_cut_index": sb_hint.get("cut_index", 0),
                "cut_context": f"{sb_hint.get('headline', '')} — {sb_hint.get('context', '')}".strip(" —") if sb_hint else "",
                "caption_hard_cut": hard_cut,
                "caption_rejection_reason": hc_reason,
            }
            if hard_cut:
                import shutil
                rej_dst = rejected_dir / lp_path.name
                if lp_path.exists():
                    shutil.move(str(lp_path), str(rej_dst))
                meta_entry["quarantine_path"] = str(rej_dst)
                photo_meta_records.append(meta_entry)
                print(f"    -> [캡션 하드컷 탈락] {lp_path.name} | {hc_reason} | 캡션='{cap_text[:40]}'")
                continue

            photo_meta_records.append(meta_entry)
            kept_saved_list.append(p_info)
            photo_count += 1
            visual_rights.append({
                "photo_index": photo_count,
                "outlet": art["outlet"],
                "article_title": art["title"],
                "article_url": art["url"],
                "image_url": p_info["image_url"],
                "original_filename": p_info["original_filename"],
                "local_path": p_info["local_path"],
                "caption": cap_text,
                "alt": m_ctx.get("alt", ""),
                "img_desc": m_ctx.get("img_desc", ""),
                "target_cut_index": sb_hint.get("cut_index", 0),
                "cut_context": f"{sb_hint.get('headline', '')} — {sb_hint.get('context', '')}".strip(" —") if sb_hint else "",
                "width": p_info["width"],
                "height": p_info["height"],
                "sha256": p_info["sha256"],
                "rights_note": "Press photo for editorial news commentary (outlet attribution required, no commercial ad use).",
            })
        saved_list = kept_saved_list
        first_photo = saved_list[0] if saved_list else {}
        sources.append({
            "outlet": art["outlet"],
            "title": art["title"],
            "url": art["url"],
            "published_at": art["published_at"] or today_iso,
            "body_text": art["text"][:8000] if len(sources) == 0 else art["text"][:2000],
            "image_url": first_photo.get("image_url", ""),
            "local_photo_path": first_photo.get("local_path", ""),
            "original_filename": first_photo.get("original_filename", ""),
            "photo_count": len(saved_list),
        })
        if art["text"]:
            cap_len = 5500 if len(sources) == 1 else 700
            body_excerpts.append(f"[{art['outlet']}] {art['title']}: {art['text'][:cap_len]}")
        tag = f"사진 {len(saved_list)}장 OK" if saved_list else "사진 제외/없음"
        print(f"    -> [{len(sources):02d}] {art['outlet']} | {art['title'][:36]} | {tag}")

    # 스토리보드 컷별 타깃 이미지 검색 실제 실행 (max_articles 제한과 별도로 각 컷별 전용 이미지 확보)
    if storyboard_plan and not seed_only:
        existing_cut_indices = {int(r.get("target_cut_index") or 0) for r in photo_meta_records if not r.get("caption_hard_cut")}
        for sb_item in storyboard_plan:
            c_idx = int(sb_item.get("cut_index") or 0)
            sb_q = str(sb_item.get("query") or "").strip()
            if not sb_q or c_idx in existing_cut_indices:
                continue
            cut_urls = _search_naver_news_urls(sb_q, max_urls=5, sort=0)
            cut_saved_cnt = 0
            for cu in cut_urls:
                if cu in seen_urls:
                    continue
                if _is_blocked_section_source(category, cu, "", "", seed_title=seed_title or search_q):
                    continue
                cart = _extract_article_and_photo(cu)
                if not cart["ok"] or not cart.get("photo_candidates"):
                    continue
                if _is_blocked_section_source(category, cart.get("url", cu), cart.get("outlet", ""), cart.get("title", ""), seed_title=seed_title or search_q):
                    continue
                if main_protagonists and not any(mp in cart.get("title", "") or mp in cart.get("text", "")[:400] for mp in main_protagonists):
                    continue
                seen_urls.add(cu)
                c_saved = _download_valid_press_photos(
                    cart["photo_candidates"],
                    photo_dir,
                    start_idx=photo_count + 1,
                    seen_hashes=seen_hashes,
                    seen_urls=seen_urls,
                    max_count=2,
                    referer=cart["url"],
                )
                c_meta_map = cart.get("photo_meta_map") or {}
                for p_info in c_saved:
                    src_u_key = p_info.get("source_image_url") or p_info["image_url"]
                    m_ctx = c_meta_map.get(src_u_key) or c_meta_map.get(p_info["image_url"]) or {}
                    cap_text = m_ctx.get("caption") or (cart.get("photo_captions") or {}).get(src_u_key, "")
                    hard_cut, _ = _check_unofficial_capture_hard_cut(p_info["image_url"], m_ctx)
                    if not hard_cut:
                        hard_cut, _ = _check_caption_hard_cut(m_ctx, cart.get("title", ""), main_protagonists, other_mentioned_people)
                    lp_path = Path(p_info["local_path"])
                    if hard_cut:
                        if lp_path.exists():
                            import shutil
                            shutil.move(str(lp_path), str(rejected_dir / lp_path.name))
                        continue
                    photo_count += 1
                    cut_saved_cnt += 1
                    c_ctx_str = f"{sb_item.get('headline', '')} — {sb_item.get('context', '')}".strip(" —")
                    photo_meta_records.append({
                        "filename": lp_path.name,
                        "local_path": str(lp_path),
                        "outlet": cart["outlet"],
                        "article_title": cart["title"],
                        "article_url": cart["url"],
                        "image_url": p_info["image_url"],
                        "alt": m_ctx.get("alt", ""),
                        "img_desc": m_ctx.get("img_desc", ""),
                        "caption": cap_text,
                        "prev_text": m_ctx.get("prev_text", ""),
                        "next_text": m_ctx.get("next_text", ""),
                        "target_cut_index": c_idx,
                        "cut_context": c_ctx_str,
                        "caption_hard_cut": False,
                        "caption_rejection_reason": "",
                    })
                    visual_rights.append({
                        "photo_index": photo_count,
                        "outlet": cart["outlet"],
                        "article_title": cart["title"],
                        "article_url": cart["url"],
                        "image_url": p_info["image_url"],
                        "original_filename": p_info["original_filename"],
                        "local_path": p_info["local_path"],
                        "caption": cap_text,
                        "alt": m_ctx.get("alt", ""),
                        "img_desc": m_ctx.get("img_desc", ""),
                        "target_cut_index": c_idx,
                        "cut_context": c_ctx_str,
                        "width": p_info["width"],
                        "height": p_info["height"],
                        "sha256": p_info["sha256"],
                        "rights_note": "Press photo for editorial news commentary (outlet attribution required, no commercial ad use).",
                    })
                if cut_saved_cnt >= 1:
                    break
            # 영문 키워드(en_query)로 Wikimedia Commons 과거/대표작 아카이브 이미지 보강 검색
            en_q = str(sb_item.get("en_query") or "").strip()
            if en_q and cut_saved_cnt == 0:
                wm_imgs = _search_wikimedia_commons_images(en_q, max_imgs=3)
                if wm_imgs:
                    wm_saved = _download_valid_press_photos(
                        [wi["image_url"] for wi in wm_imgs],
                        photo_dir,
                        start_idx=photo_count + 1,
                        seen_hashes=seen_hashes,
                        seen_urls=seen_urls,
                        max_count=1,
                        referer="https://commons.wikimedia.org/",
                    )
                    for p_info in wm_saved:
                        lp_path = Path(p_info["local_path"])
                        photo_count += 1
                        cut_saved_cnt += 1
                        c_ctx_str = f"{sb_item.get('headline', '')} — {sb_item.get('context', '')}".strip(" —")
                        photo_meta_records.append({
                            "filename": lp_path.name,
                            "local_path": str(lp_path),
                            "outlet": "Wikimedia Commons",
                            "article_title": en_q,
                            "article_url": "https://commons.wikimedia.org/",
                            "image_url": p_info["image_url"],
                            "alt": en_q,
                            "img_desc": "",
                            "caption": en_q,
                            "prev_text": "",
                            "next_text": "",
                            "target_cut_index": c_idx,
                            "cut_context": c_ctx_str,
                            "caption_hard_cut": False,
                            "caption_rejection_reason": "",
                        })
                        visual_rights.append({
                            "photo_index": photo_count,
                            "outlet": "Wikimedia Commons",
                            "article_title": en_q,
                            "article_url": "https://commons.wikimedia.org/",
                            "image_url": p_info["image_url"],
                            "original_filename": p_info["original_filename"],
                            "local_path": p_info["local_path"],
                            "caption": en_q,
                            "alt": en_q,
                            "img_desc": "",
                            "target_cut_index": c_idx,
                            "cut_context": c_ctx_str,
                            "width": p_info["width"],
                            "height": p_info["height"],
                            "sha256": p_info["sha256"],
                            "rights_note": "Wikimedia Commons archive photo (editorial use).",
                        })
            print(f"    -> [Cut {c_idx} 검색어: '{sb_q}' / '{en_q}' -> 확보 완료 ({cut_saved_cnt}장)]")

    # 3) 주인공 사진 미확보 시 타깃 재검색 ("{주인공} {직함}") — 복수 주인공(2명)이면 각 인물별로 각각 1장 이상 확보
    def _has_verified_person_photo(records: list, person_name: str) -> bool:
        for r in records:
            if r.get("caption_hard_cut"):
                continue
            c_txt = " ".join([str(r.get("caption") or ""), str(r.get("alt") or ""), str(r.get("img_desc") or "")])
            if person_name in c_txt:
                return True
        return False

    all_meta_so_far = [r for r in photo_meta_records if not r.get("caption_hard_cut")]
    if existing_press_photos:
        all_meta_so_far = list(existing_press_photos) + all_meta_so_far

    missing_protagonists = [
        mp for mp in (main_protagonists[:2] if main_protagonists else [])
        if not _has_verified_person_photo(all_meta_so_far, mp)
    ]
    if missing_protagonists:
        full_ctx = f"{sources[0].get('title', '') if sources else ''} {' '.join(body_excerpts)}"
        for primary_p in missing_protagonists:
            role_kw = ""
            for rk in ("대법원장", "전 대통령", "대통령", "헌법재판소장", "국무총리", "총리", "대표", "원내대표", "장관", "위원장", "의원", "감독", "배우", "선수"):
                if f"{primary_p} {rk}" in full_ctx:
                    role_kw = rk
                    break
            target_person_q = f"{primary_p} {role_kw}".strip()
            print(f"  [타깃 재검색] 원본 기사 내 '{primary_p}' 캡션 확인 사진 0장 -> '{target_person_q}' 타깃 검색 실행")
            target_urls: list = []
            # 동명이인 오보 방지: 영화·드라마·공연 등 작품명이 본문에 있으면 공식 포스터·스틸컷·출연진 쿼리 최우선 투입
            work_title_match = re.search(r"[‘'《<]([^’'》>\n]{2,20})[’'》>]\s*(?:스틸|포스터|영화|드라마|개봉|흥행|관객|연출|제작|감독|주연)", full_ctx)
            work_queries = []
            if work_title_match:
                wt = work_title_match.group(1).strip()
                work_queries = [f"{wt} 영화 포스터", f"{wt} 스틸컷", f"{wt} 감독 주연"]
            # 동명이인 차단: 이름 단독 검색 금지! 반드시 "{이름} {직함/소속}" 또는 "{이름} {작품명/핵심키워드}"로 맥락 결합
            context_kw = ""
            if work_title_match:
                context_kw = work_title_match.group(1).strip()
            else:
                cat_kw_map = {
                    "entertainment": "영화 인터뷰",
                    "politics": "국회",
                    "economy": "기업",
                    "sports": "선수",
                    "culture": "인터뷰",
                    "variety": "방송",
                }
                context_kw = cat_kw_map.get(str(category or "").strip().lower(), "")
            targeted_queries = [q for q in (
                *work_queries,
                f"{target_person_q} {context_kw}".strip() if context_kw else "",
                f"{target_person_q} 인터뷰".strip() if role_kw else "",
                f"{target_person_q} 포토".strip() if role_kw else "",
                f"{primary_p} {context_kw} 인터뷰".strip() if context_kw else "",
                target_person_q if role_kw else f"{primary_p} {context_kw}".strip(),
            ) if q and q != primary_p]
            for tq in dict.fromkeys(targeted_queries):
                for tu in _search_naver_news_urls(tq, max_urls=10):
                    if tu not in target_urls and tu not in seen_urls:
                        target_urls.append(tu)
            extra_verified = 0
            protest_kw = ("대학생", "시위", "집회", "행진", "피켓", "규탄", "학생총회", "체포단", "촛불행동", "AI 이미지")
            max_per_person = 2 if len(main_protagonists) >= 2 else (3 if fast_single else 4)
            for tu in target_urls:
                if extra_verified >= max_per_person:
                    break
                tart = _extract_article_and_photo(tu)
                t_cands = tart.get("photo_candidates") or []
                if not tart.get("ok") or not t_cands:
                    continue
                t_meta_map = tart.get("photo_meta_map") or {}
                # 캡션에 해당 주인공 이름이 직접 주어로 명시되고 타인·시위 군중이 아닌 이미지 URL만 선별
                matched_urls = []
                for iu in t_cands:
                    m_c = t_meta_map.get(iu) or {}
                    c_s = " ".join([str(m_c.get("caption") or ""), str(m_c.get("alt") or ""), str(m_c.get("img_desc") or "")]).strip()
                    if (
                        primary_p in c_s
                        and not _find_other_person_in_caption(c_s, main_protagonists, other_mentioned_people)
                        and not any(pk in c_s for pk in protest_kw)
                    ):
                        matched_urls.append(iu)
                if not matched_urls:
                    continue
                # 파일명 덮어쓰기(press_02.jpg 충돌) 방지: 현재 디렉터리 내 최대 인덱스 + 1 사용
                existing_nums = [
                    int(m.group(1)) for fp in photo_dir.glob("press_*.jpg")
                    if (m := re.match(r"press_(\d+)\.jpg$", fp.name))
                ]
                next_start_idx = max([photo_count] + existing_nums) + 1
                t_saved = _download_valid_press_photos(
                    matched_urls,
                    photo_dir,
                    start_idx=next_start_idx,
                    seen_hashes=seen_hashes,
                    seen_urls=seen_urls,
                    max_count=1 if len(main_protagonists) >= 2 else 2,
                    referer=tart["url"],
                )
                for p_info in t_saved:
                    src_u_key = p_info.get("source_image_url") or p_info["image_url"]
                    m_ctx = t_meta_map.get(src_u_key) or t_meta_map.get(p_info["image_url"]) or {}
                    cap_text = m_ctx.get("caption") or (tart.get("photo_captions") or {}).get(src_u_key, "")
                    lp_path = Path(p_info["local_path"])
                    photo_count += 1
                    extra_verified += 1
                    print(f"    -> [타깃 확보 OK] {lp_path.name} ({tart['outlet']}) | 캡션='{cap_text[:55]}'")
                    photo_meta_records.append({
                        "filename": lp_path.name,
                        "local_path": str(lp_path),
                        "outlet": tart["outlet"],
                        "article_title": tart["title"],
                        "article_url": tart["url"],
                        "image_url": p_info["image_url"],
                        "alt": m_ctx.get("alt", ""),
                        "img_desc": m_ctx.get("img_desc", ""),
                        "caption": cap_text,
                        "prev_text": m_ctx.get("prev_text", ""),
                        "next_text": m_ctx.get("next_text", ""),
                        "target_cut_index": 0,
                        "cut_context": "",
                        "caption_hard_cut": False,
                        "caption_rejection_reason": "",
                    })
                    visual_rights.append({
                        "photo_index": photo_count,
                        "outlet": tart["outlet"],
                        "article_title": tart["title"],
                        "article_url": tart["url"],
                        "image_url": p_info["image_url"],
                        "original_filename": p_info["original_filename"],
                        "local_path": p_info["local_path"],
                        "caption": cap_text,
                        "alt": m_ctx.get("alt", ""),
                        "img_desc": m_ctx.get("img_desc", ""),
                        "target_cut_index": 0,
                        "cut_context": "",
                        "width": p_info["width"],
                        "height": p_info["height"],
                        "sha256": p_info["sha256"],
                        "rights_note": "Press photo for editorial news commentary (outlet attribution required, no commercial ad use).",
                    })

        # 확보된 사진 풀(인물+기관)이 서로 다른 3장 이상 모이도록 관련 기관 전경("헌법재판소 전경", "대법원 전경" 등) 항상 보강 수집
        # (단, 1장 카드뉴스 Fast Track 모드에서는 생략해 시간 단축)
        inst_existing = sum(1 for r in photo_meta_records if r.get("is_institution_exterior") and not r.get("caption_hard_cut"))
        if inst_existing < 2 and not fast_single:
            inst_queries = []
            for ik in ("헌법재판소", "대법원", "국회", "검찰", "경찰청", "대통령실", "청와대"):
                if ik in full_ctx:
                    inst_queries.append(ik)
            if inst_queries:
                print(f"  [기관 전경 보강] 서로 다른 사진 3장↑ 확보를 위해 {[f'{q} 전경' for q in inst_queries[:2]]} 검색 실행")
                inst_added = 0
                for inst_kw in inst_queries[:2]:
                    if inst_added >= 3:
                        break
                    cand_inst_urls: list = []
                    for iq in (f"{inst_kw} 전경", f"{inst_kw} 청사", inst_kw):
                        for iu_url in _search_naver_news_urls(iq, max_urls=10):
                            if iu_url not in seen_urls and iu_url not in cand_inst_urls:
                                cand_inst_urls.append(iu_url)
                    # n.news.naver.com(imgnews.pstatic.net CDN) 우선 정렬
                    cand_inst_urls.sort(key=lambda x: 0 if "news.naver.com" in x else 1)
                    for iu_url in cand_inst_urls:
                        if iu_url in seen_urls:
                            continue
                        iart = _extract_article_and_photo(iu_url)
                        i_cands = iart.get("photo_candidates") or []
                        if not iart.get("ok") or not i_cands:
                            continue
                        i_meta_map = iart.get("photo_meta_map") or {}
                        ext_urls = []
                        for iu in i_cands:
                            m_c = i_meta_map.get(iu) or {}
                            c_s = " ".join([str(m_c.get("caption") or ""), str(m_c.get("alt") or ""), str(m_c.get("img_desc") or "")]).strip()
                            if inst_kw in c_s and not _find_other_person_in_caption(c_s, main_protagonists, other_mentioned_people):
                                ext_urls.append(iu)
                        if not ext_urls:
                            continue
                        i_saved = _download_valid_press_photos(
                            ext_urls,
                            photo_dir,
                            start_idx=photo_count + 1,
                            seen_hashes=seen_hashes,
                            seen_urls=seen_urls,
                            max_count=2,
                            referer=iart["url"],
                        )
                        for p_info in i_saved:
                            src_u_key = p_info.get("source_image_url") or p_info["image_url"]
                            m_ctx = i_meta_map.get(src_u_key) or i_meta_map.get(p_info["image_url"]) or {}
                            cap_text = m_ctx.get("caption") or (iart.get("photo_captions") or {}).get(src_u_key, "")
                            lp_path = Path(p_info["local_path"])
                            photo_count += 1
                            inst_added += 1
                            print(f"    -> [기관 전경 확보] {lp_path.name} ({iart['outlet']}) | 캡션='{cap_text[:55]}'")
                            photo_meta_records.append({
                                "filename": lp_path.name,
                                "local_path": str(lp_path),
                                "outlet": iart["outlet"],
                                "article_title": iart["title"],
                                "article_url": iart["url"],
                                "image_url": p_info["image_url"],
                                "alt": m_ctx.get("alt", ""),
                                "img_desc": m_ctx.get("img_desc", ""),
                                "caption": cap_text,
                                "prev_text": m_ctx.get("prev_text", ""),
                                "next_text": m_ctx.get("next_text", ""),
                                "target_cut_index": 0,
                                "cut_context": "",
                                "is_institution_exterior": True,
                                "caption_hard_cut": False,
                                "caption_rejection_reason": "",
                            })
                            visual_rights.append({
                                "photo_index": photo_count,
                                "outlet": iart["outlet"],
                                "article_title": iart["title"],
                                "article_url": iart["url"],
                                "image_url": p_info["image_url"],
                                "original_filename": p_info["original_filename"],
                                "local_path": p_info["local_path"],
                                "caption": cap_text,
                                "alt": m_ctx.get("alt", ""),
                                "img_desc": m_ctx.get("img_desc", ""),
                                "is_institution_exterior": True,
                                "target_cut_index": 0,
                                "cut_context": "",
                                "width": p_info["width"],
                                "height": p_info["height"],
                                "sha256": p_info["sha256"],
                                "rights_note": "Press photo for editorial news commentary (outlet attribution required, no commercial ad use).",
                            })
                        if inst_added >= 3:
                            break

    if not sources:
        raise RuntimeError(
            f"'{search_q}' 키워드로 유효한 국내 언론사 기사를 수집하지 못했습니다. 다른 키워드나 --input-url을 입력해 주세요."
        )

    # photo_meta.json 저장 (HTML 캡션·alt·직전/직후 문단·기사 제목·하드컷 이력)
    photo_meta_path = work_dir / "photo_meta.json"
    if existing_raw and photo_meta_path.exists():
        try:
            old_pm = json.loads(photo_meta_path.read_text(encoding="utf-8"))
            old_records = old_pm.get("photos") or []
            seen_pm_names = {r.get("filename") for r in photo_meta_records}
            photo_meta_records = [r for r in old_records if r.get("filename") not in seen_pm_names] + photo_meta_records
        except Exception:
            pass
    photo_meta_doc = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "query": search_q,
        "main_protagonists": main_protagonists,
        "other_mentioned_people": other_mentioned_people,
        "photos": photo_meta_records,
    }
    photo_meta_path.write_text(json.dumps(photo_meta_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # evidence/visual_rights.json 즉시 저장
    vr_path = ev_dir / "visual_rights.json"
    if existing_raw and vr_path.exists():
        try:
            old_vr = json.loads(vr_path.read_text(encoding="utf-8"))
            old_vr_photos = old_vr.get("photos") or []
            seen_vr_paths = {r.get("local_path") for r in visual_rights}
            visual_rights = [r for r in old_vr_photos if r.get("local_path") not in seen_vr_paths] + visual_rights
        except Exception:
            pass
    new_press_photos = [
        {
            "outlet": p["outlet"],
            "article_title": p.get("article_title", ""),
            "url": p["article_url"],
            "image_url": p["image_url"],
            "local_photo_path": p["local_path"],
            "original_filename": p["original_filename"],
            "caption": p.get("caption", ""),
            "alt": p.get("alt", ""),
            "img_desc": p.get("img_desc", ""),
            "is_institution_exterior": bool(p.get("is_institution_exterior", False)),
            "target_cut_index": p.get("target_cut_index", 0),
            "cut_context": p.get("cut_context", ""),
            "width": p["width"],
            "height": p["height"],
        }
        for p in visual_rights
        if not any(ep.get("local_photo_path") == p.get("local_path") for ep in existing_press_photos)
    ]
    all_press_photos = existing_press_photos + new_press_photos
    # 정치·사회·경제 또는 인물 기사에서는 캡션이 아예 없는 정체불명 사진의 우선순위를 최하위로 내림
    if category in ("politics", "society", "economy") or main_protagonists:
        all_press_photos.sort(key=lambda x: 0 if str(x.get("caption") or "").strip() else 1)
    total_valid_cnt = len(all_press_photos)
    vr_doc = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "photo_mode": "press_photo",
        "query": search_q,
        "total_articles": len(sources),
        "total_valid_photos": total_valid_cnt,
        "filter_rules": {
            "min_width_px": 500,
            "min_height_px": 280,
            "blocked_patterns": ["naver default icon", "daum logo", "watermark", "banner", "logo", "icon"],
        },
        "photos": visual_rights,
    }
    recommended_cards = 1 if total_valid_cnt <= 1 else min(9, total_valid_cnt + 1)
    vr_path.write_text(json.dumps(vr_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [4/4] 고유 보도사진 {total_valid_cnt}장 저장 완료 (중복 제외) -> 추천 카드 장수: {recommended_cards}장")
    print(f"        저장 경로: {photo_dir} | 시각 권리 증빙: {vr_path}")

    return {
        "topic": sources[0]["title"] if sources else search_q,
        "category": category,
        "editorial_mode": editorial_mode,
        "storyboard_plan": storyboard_plan,
        "date": today_ymd,
        "ingest_mode": "press_photo",
        "photo_mode": "press_photo",
        "unique_photo_count": total_valid_cnt,
        "recommended_cards": recommended_cards,
        "search_keywords": search_q,
        "primary_url": input_url or sources[0].get("url", ""),
        "source_excerpt": "\n".join(body_excerpts)[:8000],
        "facts": [s["title"] for s in sources[:8]],
        "sources": sources,
        "press_photos": all_press_photos,
        "main_protagonists": main_protagonists,
        "other_mentioned_people": other_mentioned_people,
        "photo_meta_path": str(photo_meta_path),
        "visual_rights_path": str(vr_path),
        "temp_photo_dir": str(photo_dir),
    }


def ingest_url(category: str, url: str) -> dict:
    """
    URL 기반 최신 기사 수집:
      1) trafilatura로 기사 텍스트(제목/작성일/본문) 추출 (보도사진·언론사 이미지 절대 미수집)
      2) Gemini API url_context 도구로 웹페이지 내용 보강 추출 및 핵심 사실·검색 키워드 생성
      3) google_search 그라운딩으로 동일 이슈의 다른 언론사 기사 1~2건 추가 검색 -> raw_sources.json 병합
    """
    from google.genai import types

    url = url.strip()
    if not re.match(r"^https?://", url, flags=re.I):
        raise RuntimeError(
            "올바른 인터넷 주소(URL) 형식이 아닙니다. 'https://' 또는 'http://'로 시작하는 기사 주소를 입력해 주세요."
        )

    client = get_gemini_client()
    today_iso = datetime.date.today().isoformat()

    # 1) trafilatura 추출
    print(f"  [1/3] 기사 본문 텍스트 추출 중 (trafilatura, 이미지 미수집)...")
    traf = _fetch_article_with_trafilatura(url)
    if traf["ok"]:
        print(f"    -> trafilatura 추출 성공: '{traf['title'][:50]}' ({len(traf['text'])}자)")
    else:
        print(f"    -> trafilatura 추출 제한: {traf['blocked_reason']}")

    # 2) Gemini url_context 도구 병행 추출
    print(f"  [2/3] Gemini url_context 도구로 기사 내용 확인 및 핵심 사실·키워드 추출 중...")
    traf_block = ""
    if traf["ok"]:
        traf_block = (
            f"\n[trafilatura로 추출한 기사 텍스트 참고]\n"
            f"- 제목: {traf['title']}\n"
            f"- 언론사: {traf['outlet']}\n"
            f"- 작성일: {traf['published_at'] or today_iso}\n"
            f"- 본문:\n{traf['text'][:6500]}\n"
        )

    extract_prompt = f"""다음 기사 URL의 내용을 확인해 아래 JSON 형식으로만 답하세요.
중요 규칙:
- 기사 웹페이지의 이미지/사진 URL은 절대 추출하거나 사용하지 마세요.
- 기자의 감정·논평·추측은 빼고 확인된 육하원칙·수치·공식 입장만 객관적으로 정리하세요.
- 만약 로그인이 필요하거나 유료 구독·봇 차단으로 내용을 읽을 수 없다면 "access_blocked": true 와 "block_reason"을 적으세요.
- 같은 사건을 다른 언론사에서 검색할 수 있도록 핵심 사건 키워드 2~3개("search_keywords")를 함께 뽑으세요.

[기사 URL]: {url}
{traf_block}

```json
{{
  "access_blocked": false,
  "block_reason": "",
  "topic": "이슈 한 줄 제목",
  "category": "{category}",
  "date": "{datetime.date.today().strftime('%Y%m%d')}",
  "outlet": "언론사명",
  "title": "기사 원제목",
  "published_at": "{today_iso}",
  "search_keywords": "핵심 사건 검색 키워드 2~3개",
  "source_excerpt": "확인된 핵심 사실 중립 요약(2~3문장)",
  "facts": ["사실 1 (수치·날짜 포함)", "사실 2", "사실 3", "사실 4"]
}}
```"""

    url_ctx_ok = False
    parsed_ai = None
    url_ctx_err = ""
    try:
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=extract_prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(url_context=types.UrlContext())],
                temperature=0.1,
            ),
        )
        parsed_ai = _extract_json_block(resp.text or "")
        url_ctx_ok = not bool(parsed_ai.get("access_blocked", False))
        if not url_ctx_ok:
            url_ctx_err = parsed_ai.get("block_reason") or "로그인·차단 등으로 URL 본문에 접근할 수 없습니다."
    except Exception as e:
        url_ctx_err = str(e)[:120]
        print(f"    -> url_context 호출 실패/제한: {url_ctx_err}")
        # trafilatura가 성공했다면 텍스트만으로 팩트·키워드 정리 (이미지 미사용)
        if traf["ok"]:
            try:
                fallback_resp = client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=extract_prompt,
                    config=types.GenerateContentConfig(temperature=0.1),
                )
                parsed_ai = _extract_json_block(fallback_resp.text or "")
            except Exception as e2:
                print(f"    -> 텍스트 보조 분석 오류: {str(e2)[:120]}")

    # 둘 다 실패하거나 차단된 페이지인 경우 친절한 한국어 안내
    if not traf["ok"] and (not parsed_ai or not url_ctx_ok):
        reason = url_ctx_err or traf["blocked_reason"] or "원인 불명"
        raise RuntimeError(
            "기사 페이지를 읽을 수 없습니다. 로그인이 필요하거나 유료·차단된 페이지일 수 있습니다.\n"
            f"  - 상세 사유: {reason}\n"
            "  - 해결 방법: 기사 본문을 복사해 `--input-text`로 넣거나, 캡처 이미지를 `--capture-img`로 전달해 주세요."
        )

    if not parsed_ai:
        parsed_ai = {
            "topic": traf["title"] or "최신 뉴스",
            "outlet": traf["outlet"],
            "title": traf["title"],
            "published_at": traf["published_at"] or today_iso,
            "search_keywords": traf["title"],
            "source_excerpt": traf["text"][:400],
            "facts": [line.strip() for line in traf["text"].splitlines() if len(line.strip()) > 20][:4],
        }

    # 메타데이터 병합 (trafilatura 우선 + Gemini 보완)
    topic = (parsed_ai.get("topic") or traf["title"] or "최신 뉴스").strip()
    primary_source = {
        "outlet": (traf["outlet"] or parsed_ai.get("outlet") or _extract_domain(url) or "언론사").strip(),
        "title": (traf["title"] or parsed_ai.get("title") or topic).strip(),
        "url": url,
        "published_at": (traf["published_at"] or parsed_ai.get("published_at") or today_iso).strip(),
    }
    raw_kw = parsed_ai.get("search_keywords") or topic
    if isinstance(raw_kw, list):
        search_keywords = " ".join(str(x).strip() for x in raw_kw if str(x).strip()) or topic
    else:
        search_keywords = str(raw_kw).strip() or topic

    # 3) 저작권 안전 교차 검증: 다른 언론사 1~2건 추가 검색
    print(f"  [3/3] 다른 언론사 기사 1~2건 추가 검색 중 (키워드: '{search_keywords}')...")
    related_sources = _search_other_outlets(client, topic, search_keywords, url, max_add=2)
    print(f"    -> 추가 언론사 출처 {len(related_sources)}건 확보")

    sources = [primary_source] + related_sources
    method = (
        "trafilatura+url_context" if (traf["ok"] and url_ctx_ok)
        else ("trafilatura" if traf["ok"] else "url_context")
    )

    return {
        "topic": topic,
        "category": category,
        "date": datetime.date.today().strftime("%Y%m%d"),
        "ingest_mode": "input_url",
        "extraction_method": method,
        "primary_url": url,
        "search_keywords": search_keywords,
        "source_excerpt": (parsed_ai.get("source_excerpt") or "").strip(),
        "facts": parsed_ai.get("facts") or [],
        "sources": sources,
    }


def ingest_viral_remake(category: str, text_or_path: str = "", img_path: str = "") -> dict:
    """
    해외 바이럴 게시물(외국어 텍스트 또는 캡처 이미지)을
    원문 문장 직역·원본 사진 재사용 없이 핵심 줄거리/분위기/등장 대상만 담은
    story_concept JSON으로 추출한다.
    """
    client = get_gemini_client()
    today_iso = datetime.date.today().isoformat()
    today_ymd = datetime.date.today().strftime("%Y%m%d")

    base_instruction = f"""당신은 해외 온라인 커뮤니티 사연을 저작권 안전하게 재구성하기 위한 스토리 기획자입니다.
아래 입력 자료를 읽되 **절대 원문 문장을 그대로 직역하거나 옮겨 적지 마세요.**
저작권 보호 대상인 구체적 문장 표현과 특정 인물 신원은 버리고, 오직 사건의 **핵심 줄거리·분위기·등장 대상(일반화된 묘사)·배경·감정선**만 추려서 `story_concept` JSON으로 추출하세요.

중요 규칙:
- 원본 사진/이미지 자체를 재사용하거나 구도를 그대로 묘사하지 마세요 (참고 파악 후 폐기).
- 등장인물은 실명/특정 얼굴 특징 대신 일반적 대상(예: "주인을 기다리는 골든리트리버", "동네 제빵사")으로 적으세요.
- `story_type`은 반드시 `"animal"`, `"heartwarming"`, `"trivia_humor"` 중 가장 어울리는 하나를 고르세요.
- `art_direction`은 `"warm 3D illustration"`, `"storybook watercolor illustration"`, `"cinematic stylized illustration"` 중 어울리는 하나를 고르세요.

아래 JSON만 출력하세요:
```json
{{
  "topic": "사연의 핵심 아이디어를 담은 짧은 한국어 제목",
  "category": "{category}",
  "date": "{today_ymd}",
  "story_concept": {{
    "story_type": "animal",
    "core_plot": "원문 표현 없이 핵심 줄거리만 1~2문장으로 중립 요약",
    "mood": "따뜻하고 뭉클한 분위기",
    "subjects": ["일반화된 등장 대상 1", "일반화된 등장 대상 2"],
    "setting": "사건이 벌어지는 배경/장소",
    "emotional_arc": "기(호기심)-승(전개)-전(반전/감동)-결(여운)",
    "art_direction": "warm 3D illustration",
    "key_beats": ["장면 아이디어 1", "장면 아이디어 2", "장면 아이디어 3", "장면 아이디어 4"]
  }},
  "source_excerpt": "원문 직역 없는 1문장 개념 요약",
  "facts": ["상황 요소 1", "상황 요소 2", "상황 요소 3"],
  "sources": [
    {{"outlet": "해외 온라인 커뮤니티 사연 (재구성 참고용)", "title": "사연 컨셉 메모", "url": "", "published_at": "{today_iso}"}}
  ]
}}
```"""

    if img_path:
        from PIL import Image
        im = Image.open(img_path).convert("RGB")
        # 원본 이미지는 메모리에서만 Vision 분석용으로 읽고 어디에도 복사/저장하지 않음
        prompt = f"이 해외 게시글 캡처 이미지는 상황 파악용 참고 자료로만 읽고 폐기합니다.\n\n{base_instruction}"
        resp = _generate_with_retry(client, [prompt, im])
        im.close()
        input_kind = "capture_img"
    elif text_or_path:
        p = Path(text_or_path)
        raw_text = p.read_text(encoding="utf-8") if p.exists() and p.is_file() else text_or_path
        prompt = f"[참고용 외국어 게시글 원문 — 직역 금지]\n{raw_text[:8000]}\n\n{base_instruction}"
        resp = _generate_with_retry(client, prompt)
        input_kind = "input_text"
    else:
        raise RuntimeError("--viral-remake 모드에서는 --input-text 또는 --capture-img 중 하나가 필요합니다.")

    data = _extract_json_block(resp.text or "")
    data["ingest_mode"] = "viral_remake"
    data["input_kind"] = input_kind
    data["original_media_discarded"] = True
    # story_type 정규화
    sc = data.setdefault("story_concept", {})
    if sc.get("story_type") not in ("animal", "heartwarming", "trivia_humor"):
        sc["story_type"] = "heartwarming"
    return data


def main():
    ap = argparse.ArgumentParser(description="news-carousel-v1 뉴스 소스 수집기")
    ap.add_argument("--category", choices=list(CATEGORY_DESC.keys()), default="")
    ap.add_argument("--photo-mode", choices=["press_photo", "ai_editorial"], default="press_photo", help="press_photo(기본, 실제 보도사진 수집) 또는 ai_editorial(AI 일러스트)")
    ap.add_argument("--viral-remake", action="store_true", help="해외 바이럴 사연을 원본 복제 없이 새 스토리·AI 일러스트로 재구성")
    ap.add_argument("--auto-trend", action="store_true")
    ap.add_argument("--query", default="")
    ap.add_argument("--input-url", default="")
    ap.add_argument("--input-text", default="")
    ap.add_argument("--capture-img", default="")
    ap.add_argument("--seed-only", action="store_true", help="대표 기사 1건만 우선 수집 (속도 최적화)")
    ap.add_argument("--append", action="store_true", help="기존 raw_sources.json·보도사진에 새 언론사만 누적 수집")
    ap.add_argument("--max-articles", type=int, default=3, help="최대 수집 기사 수 (기본 3: 대표 1 + 추가 최대 2곳)")
    ap.add_argument("--fast-single", action="store_true", help="1장 카드뉴스 전용 고속 수집 모드 (인물당 최대 3장, 기관 전경 보강 생략)")
    ap.add_argument("--out", default="raw_sources.json")
    args = ap.parse_args()

    category = args.category or ("culture" if args.viral_remake else "")
    if not category:
        ap.error("--category는 필수입니다 (단, --viral-remake 모드에서는 생략 시 culture로 자동 지정).")

    out_p = Path(args.out).resolve()
    try:
        if args.photo_mode == "press_photo":
            data = ingest_press_photo(
                category,
                query=args.query,
                input_url=args.input_url,
                work_dir=out_p.parent,
                max_articles=args.max_articles,
                seed_only=args.seed_only,
                append_existing=args.append,
                fast_single=args.fast_single,
            )
        elif args.viral_remake:
            data = ingest_viral_remake(category, text_or_path=args.input_text, img_path=args.capture_img)
        elif args.input_url:
            data = ingest_url(category, args.input_url)
        elif args.capture_img:
            data = ingest_image(category, args.capture_img)
        elif args.input_text:
            data = ingest_text(category, args.input_text)
        else:
            data = ingest_auto_trend(category, query=args.query)
    except Exception as e:
        print(f"[수집 오류] {e}", file=sys.stderr)
        sys.exit(2)

    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[수집 완료] '{data.get('topic', '')}' (출처 {len(data.get('sources', []))}건) -> {out_p}")


if __name__ == "__main__":
    main()
