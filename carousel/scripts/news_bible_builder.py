#!/usr/bin/env python3
"""
news_bible_builder.py — news-carousel-v1 팩트 추출 & 백지 재집필기
1) raw_sources.json에서 객관적 사실만 fact_sheet.verified_facts로 분리
2) 6대 카테고리별 문체 규칙으로 7~8장 카드뉴스 대본을 백지에서 새로 작성
3) 민감어 초성 검열 필터 + 5-gram 일치율 20% 초과 시 자동 재작성
4) ai_editorial의 영어 프롬프트(prompt_en / ai_prompt)에 실존 인물·얼굴 금지 강제
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import Optional, Set, Tuple

from dotenv import load_dotenv
from profile_loader import load_local_profile

SKILL_DIR = Path(__file__).resolve().parent.parent
load_dotenv(SKILL_DIR / ".env")

TONE_RULES = {
    "politics": "건조한 관찰자 시점('-했다'), 양측 입장을 균형 있게 배치. 단정적 명예훼손 표현 금지.",
    "economy": "친절한 설명체('-했습니다'), 수치 중심(typo_data_card 적극 활용). 투자 권유 문구('매수 추천', '무조건 오른다') 절대 금지.",
    "society": "차분하고 객관적인 제3자 설명체('-했습니다'), 육하원칙·수치·공식 발언 중심.",
    "culture": "차분한 서정 평서체('-있다').",
    "entertainment": "담백한 관찰자 시점('-했다'), 확인된 공식 입장만 서술.",
    "variety": "경쾌한 요약 설명체('-했습니다').",
    "sports": "역동적 기록 전달체('-했다'), 경기 스코어·기록 중심(typo_data_card 적극 활용).",
}

VIRAL_TONE_RULES = {
    "animal": "귀엽고 따뜻한 관찰자 설명체('-했습니다'). 과하지 않은 포인트 이모지(🐾, 💛 등)를 카드당 0~1개 소량만 활용하세요.",
    "heartwarming": "담담하고 진정성 있는 서술체('-했습니다'). 마지막 장은 잔잔한 여운이 남도록 마무리하세요.",
    "trivia_humor": "흥미로운 질문으로 시작하는 친근하고 유쾌한 설명체('-했습니다').",
}

VIRAL_DISCLAIMER = "해외 온라인 커뮤니티에서 화제가 된 사연을 바탕으로 새롭게 재구성한 콘텐츠입니다."

SENSITIVE_MAP = {
    "학대": "ㅎ대",
    "마약": "ㅁ약",
    "살인": "ㅅ인",
    "성폭행": "ㅅ폭행",
    "자살": "ㅈ살",
    "흉기": "ㅎ기",
    "필로폰": "필ㄹ폰",
    "사망": "ㅅ망",
    "폭행": "ㅍ행",
    "성추행": "ㅅ추행",
}


def get_gemini_client():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "여기에_키_입력":
        raise RuntimeError(
            f"GEMINI_API_KEY가 설정되지 않았습니다. '{SKILL_DIR / '.env'}' 파일을 확인해 주세요."
        )
    from google import genai
    return genai.Client(api_key=api_key)


def _generate_with_retry(client, prompt: str, models=("gemini-3.5-flash-lite", "gemini-3.5-flash")):
    import time
    from google.genai import types
    fast_flash_cfg = types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_budget=0),
    )
    last_err = None
    for model_name in models:
        for wait_s in (0, 1):
            if wait_s:
                print(f"  [재시도] {model_name} 일시 혼잡 -> {wait_s}초 후 다시 요청합니다...", flush=True)
                time.sleep(wait_s)
            try:
                print(f"  [AI 호출] {model_name} 요청 중...", flush=True)
                if "lite" in model_name:
                    return client.models.generate_content(model=model_name, contents=prompt)
                return client.models.generate_content(model=model_name, contents=prompt, config=fast_flash_cfg)
            except Exception as e:
                last_err = e
                msg = str(e).upper()
                print(f"  [AI 안내] {model_name} 오류: {str(e)[:90]}", flush=True)
                if "503" in msg or "UNAVAILABLE" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg or "TIMEOUT" in msg:
                    continue
                break
    raise last_err


def _extract_json_block(text: str) -> dict:
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    raw = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1]
    return json.loads(raw)


def _ngrams(text: str, n: int = 5) -> Set[Tuple[str, ...]]:
    clean = re.sub(r"[^0-9A-Za-z가-힣\s]+", " ", text or "")
    toks = clean.split()
    return {tuple(toks[i:i + n]) for i in range(len(toks) - n + 1)} if len(toks) >= n else set()


def _overlap_pct(src: str, bible: dict) -> float:
    parts = [bible.get("title", ""), bible.get("caption", "")]
    for sl in bible.get("slides", []):
        for k in ("headline", "subtext", "quote_text"):
            if sl.get(k):
                parts.append(sl[k])
    card_txt = re.sub(r"\{(?:[rgb]:)?([^}]+)\}", r"\1", " ".join(parts))
    g_src = _ngrams(src, 5)
    g_card = _ngrams(card_txt, 5)
    if not g_src or not g_card:
        return 0.0
    return len(g_src & g_card) / len(g_card) * 100.0


def _censor_recursive(obj):
    if isinstance(obj, str):
        out = obj
        for k, v in SENSITIVE_MAP.items():
            if k in out:
                out = out.replace(k, v)
        return out
    if isinstance(obj, list):
        return [_censor_recursive(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _censor_recursive(v) for k, v in obj.items()}
    return obj


def _make_slug(text: str) -> str:
    ascii_only = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(ascii_only) >= 3:
        return ascii_only[:32]
    return f"news-{datetime.datetime.now().strftime('%H%M%S')}"


def _compute_image_dhash(path_str: str) -> int:
    """로컬 이미지 파일의 64비트 dHash를 계산합니다. 실패 시 -1."""
    try:
        from PIL import Image
        with Image.open(path_str) as im:
            gray = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            px = list(gray.getdata())
        bits = 0
        for row in range(8):
            base = row * 9
            for col in range(8):
                if px[base + col] > px[base + col + 1]:
                    bits |= 1 << (row * 8 + col)
        return bits
    except Exception:
        return -1


def _deduplicate_photo_items(items: list, max_dist: int = 8) -> list:
    """동일 경로·동일 장면(dHash 해밍 거리 <= 8) 중복 사진을 완전히 제외합니다."""
    unique = []
    seen_paths = set()
    seen_dhashes = []
    for item in items:
        lp = str(item.get("local_photo_path") or "").strip()
        if not lp or not Path(lp).exists():
            continue
        norm_p = str(Path(lp).resolve())
        if norm_p in seen_paths:
            continue
        dh = _compute_image_dhash(lp)
        if dh >= 0 and any(bin(dh ^ prev).count("1") <= max_dist for prev in seen_dhashes):
            continue
        seen_paths.add(norm_p)
        if dh >= 0:
            seen_dhashes.append(dh)
        unique.append(item)
    return unique


def _select_press_photos_diverse(sources: list, needed: int = 7) -> list:
    """
    [1카드 1고유 사진 원칙]
    슬라이드마다 서로 다른 고유 사진만 배정하며, 이미 사용한 사진을 절대 재사용하지 않습니다.
    1차: 언론사 중복 없이 1장씩 선택
    2차: 부족하면 나머지 미사용 고유 사진으로 보충 (순환 재사용 금지)
    """
    valid = _deduplicate_photo_items(sources)
    if not valid:
        return []
    picked = []
    used_paths = set()
    used_outlets = set()
    for s in valid:
        outlet = s.get("outlet") or "언론사"
        lp = s["local_photo_path"]
        if outlet not in used_outlets and lp not in used_paths:
            picked.append(s)
            used_outlets.add(outlet)
            used_paths.add(lp)
            if len(picked) >= needed:
                return picked
    for s in valid:
        lp = s["local_photo_path"]
        if lp not in used_paths:
            picked.append(s)
            used_paths.add(lp)
            if len(picked) >= needed:
                return picked
    return picked


def _load_default_theme() -> str:
    """channel_config.json의 default_theme을 읽으며 항상 magazine_fullbleed를 기본값으로 반환합니다."""
    cfg_path = Path(__file__).resolve().parent.parent / "channel_config.json"
    if cfg_path.exists():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            val = str(data.get("default_theme") or "").strip()
            if val == "magazine_fullbleed":
                return val
        except Exception:
            pass
    return "magazine_fullbleed"


_VALID_COVER_TYPES = ("type_a", "type_b", "type_c", "type_d")


def _normalize_cover_type(raw_ct: Optional[str]) -> str:
    ct = str(raw_ct or "type_a").strip().lower()
    return ct if ct in _VALID_COVER_TYPES else "type_a"


def select_auto_cover_type(raw: dict) -> str:
    """
    기사 성격을 분석해 1장 단독 카드뉴스에 가장 임팩트 있는 표지 타입 자동 선정:
    - 핵심 인물의 강렬한 직접 인용 발언 중심 → type_c
    - 속보성 사건, 판결, 지지율·금리·주가 등 핵심 수치 중심 → type_d
    - 복합적인 시사·사건 요약 → type_b
    - 짧고 강렬한 단발 이슈 → type_a
    """
    title = str(raw.get("topic") or "").strip()
    excerpt = str(raw.get("source_excerpt") or "")[:1200]
    combined = f"{title} {excerpt}"

    # 1) 속보/판결/수치 중심 → type_d
    if any(k in title for k in ("속보", "단독", "긴급", "확정", "선고", "기각", "인용", "금리", "지지율", "주가", "환율", "코스피", "코스닥")):
        return "type_d"
    if re.search(r"\d+(?:\.\d+)?\s*(?:%|%p|bp|조|억|만|명|원|달러)", title):
        return "type_d"

    # 2) 강렬한 직접 인용 발언 중심 → type_c
    quote_hits = re.findall(r'["“]([^"”]{6,45})["”]', f"{title} {excerpt}")
    if re.search(r'["“][^"”]{6,35}["”]', title) or len(quote_hits) >= 2:
        if any(k in combined for k in ("말했다", "밝혔다", "요구했다", "촉구했다", "선언했다", "외쳤다", "주장했다", "강조했다", "반박했다", "호소했다")):
            return "type_c"

    # 3) 복합 시사/사건 요약 → type_b
    if len(excerpt) >= 400 or any(k in combined for k in ("쟁점", "논란", "배경", "이유", "파장", "분석", "종합", "전망", "법리")):
        return "type_b"

    # 4) 짧고 강렬한 단발 이슈 → type_a
    return "type_a"


def enforce_quote_speaker_photo(
    bible: dict,
    photo_slots: list[dict],
    lead_outlet: str = "",
) -> str:
    """
    C타입(type_c) 실전 안전장치:
    - 표지 사진 인물이 반드시 발언자(quote_speaker) 본인인지 검증·강제 매칭
    - 발언자 본인 사진 확보가 불가능하면 인물 오해 방지를 위해 자동으로 type_b로 전환
    """
    slides = bible.get("slides") or []
    if not slides:
        return str((bible.get("render") or {}).get("cover_type") or "type_a")
    cover = slides[0]
    ct = str(cover.get("cover_type") or (bible.get("render") or {}).get("cover_type") or "type_a").strip().lower()
    if ct != "type_c":
        return ct

    speaker_full = str(cover.get("quote_speaker") or bible.get("quote_speaker") or "").strip()
    speaker_name = speaker_full.split()[0].strip() if speaker_full else ""

    matched_ph = None
    if speaker_name and len(speaker_name) >= 2:
        for ph in photo_slots:
            fp_list = [str(x).strip() for x in (ph.get("featured_people") or [])]
            blob = " ".join([
                " ".join(fp_list),
                str(ph.get("caption") or ""),
                str(ph.get("scene_desc") or ""),
            ])
            if speaker_name in blob:
                matched_ph = ph
                break

    if matched_ph is not None:
        outlet = _sanitize_outlet_label(matched_ph.get("outlet") or "") or lead_outlet or "언론사"
        cover["visual_mode"] = "press_photo"
        cover["photo_id"] = matched_ph.get("photo_id", cover.get("photo_id", ""))
        cover["scene_desc"] = matched_ph.get("scene_desc", cover.get("scene_desc", ""))
        cover["cover_score"] = int(matched_ph.get("cover_score", cover.get("cover_score", 0)))
        cover["image_path"] = matched_ph["local_photo_path"]
        cover["photo_outlet"] = outlet
        cover["photo_credit"] = f"사진 {outlet}"
        cover["photo_url"] = matched_ph.get("image_url", "")
        cover["photo_source_url"] = matched_ph.get("url", "")
        cover["original_filename"] = matched_ph.get("original_filename", "")
        cover["image_license"] = f"Press photo editorial use — credit: {outlet}"
        print(f"  [TYPE_C 안전장치] 발언자('{speaker_name}') 본인 사진 매칭 확인 완료 -> {matched_ph.get('original_filename', '')}")
        return "type_c"

    # 발언자 본인 사진 미확보 -> type_b 자동 전환으로 인물 오해 원천 차단
    bible.setdefault("render", {})["cover_type"] = "type_b"
    cover["cover_type"] = "type_b"
    print(f"  [TYPE_C 안전장치] 발언자('{speaker_name or '미상'}') 본인 사진 미확보 -> 인물 오해 방지를 위해 'type_b'로 자동 전환")
    return "type_b"


def _enforce_magazine_structure(
    bible: dict,
    cards: int,
    default_handle: str = "",
    default_brand: str = "",
    cover_type: Optional[str] = None,
) -> None:
    """
    모든 장수(1~9장)와 모든 모드(URL/본문/보도사진/해외사연)에 대해
    단일 기본 테마 magazine_fullbleed 및 (표지 + 본문 + 엔딩) 구조를 강제합니다.
    """
    prof = load_local_profile()
    if not default_handle:
        default_handle = prof.get("channel_handle", "@your_instagram_id")
    if not default_brand:
        default_brand = prof.get("brand_label", "your_brand_name")
    theme_name = _load_default_theme()
    render_cfg = bible.setdefault("render", {})
    render_cfg["style_preset"] = theme_name
    render_cfg["show_page_badge"] = False
    render_cfg.setdefault("bottom_scrim", True)
    render_cfg.setdefault("output_root", r"E:\인스타 카드뉴스\완성본" if os.name == "nt" else str(Path(__file__).resolve().parent.parent / "완성본"))
    render_cfg["channel_handle"] = default_handle
    render_cfg["brand_label"] = default_brand
    resolved_cover_type = cover_type or render_cfg.get("cover_type") or "type_a"
    resolved_cover_type = _normalize_cover_type(resolved_cover_type)
    render_cfg["cover_type"] = resolved_cover_type

    slides = (bible.get("slides") or [])[:max(1, min(9, cards))]
    bible["slides"] = slides
    tot = len(slides)
    for idx_0, sl in enumerate(slides):
        sl["index"] = idx_0 + 1
        if idx_0 == 0:
            sl["layout"] = "magazine_cover"
            sl["cover_type"] = resolved_cover_type
            sl["is_ending"] = False
            # A타입 표지는 절대 3줄이 되지 않도록 JSON 단계에서도 무조건 2줄로 정리
            if resolved_cover_type == "type_a":
                raw_hl = str(sl.get("headline") or "").strip()
                hl_lines = [ln.strip() for ln in raw_hl.splitlines() if ln.strip()]
                if len(hl_lines) > 2:
                    sl["headline"] = f"{hl_lines[0]}\n{' '.join(hl_lines[1:])}"
        elif tot >= 2 and idx_0 == tot - 1:
            sl["layout"] = "magazine_ending"
            sl["is_ending"] = True
        else:
            sl["layout"] = "magazine_body"
            sl["is_ending"] = False


ALT_TEXT_FORBIDDEN_PATTERNS = [
    "옆모습",
    "응시하",
    "바라보",
    "쪼그려",
    "턱에 괴",
    "턱을 괴",
    "웃고 있",
    "고개를 숙여",
    "미소 짓",
    "정면을 보",
    "어딘가를",
    "포즈를 취하",
    "재킷을 입은",
    "드레스를 입은",
]


def _extract_mandatory_facts(client, raw: dict, fact_sheet: dict) -> dict:
    """기사 원문 전체에서 독자가 반드시 알아야 할 4대 필수 팩트(원인, 물증, 직접 인용구, 시점/수치)를 추출한다."""
    excerpt = str(raw.get("source_excerpt") or "")[:3800]
    topic = str(raw.get("topic") or fact_sheet.get("topic") or "")
    prompt = f"""당신은 시사 매거진의 데스크(편집국장)입니다.
먼저 [기사 제목/주제]를 기준으로 이번 콘텐츠의 **단일 핵심 주제(주인공 인물, 작품명, 사건)**를 하나로 확정하세요.
수집된 원문 발췌에 핵심 주제와 무관한 다른 인물, 다른 작품, 다른 사건(예: 페이지 하단 관련 기사, 추천 글, 타인 인터뷰 등)이 섞여 있더라도 **절대 추출하지 말고 과감히 폐기**하세요.
오직 확정된 단일 핵심 주제에 해당하는 **반드시 들어가야 할 핵심 팩트 4가지**만 추출해 JSON으로 출력하세요.

[기사 제목/주제]: {topic}
[팩트 시트]: {json.dumps(fact_sheet, ensure_ascii=False)}
[기사 원문 발췌]:
{excerpt}

[추출 항목]
1. cause_and_event: 핵심 사건과 구체적 원인 (Why & What, 1문장)
2. key_detail_evidence: 결정적 디테일·물증 (어디에 무엇이 있었는지, 1문장)
3. direct_quotes: 실제 인물·소속사·관계자가 직접 입으로 말하거나 공식 입장문으로 밝힌 직접 발언 1~2개 (원문 핵심 발언을 큰따옴표 없이 순수 문장 배열로). **주의: 기자의 서술 문장(예: "이세영은 3위를 차지했다"며, "~로 집계됐다" 등)은 절대 인용구로 넣지 말고, 실제 직접 발언이 기사에 없으면 빈 배열 []을 반환하세요.**
3-1. speaker_quotes: 기사 원문에 등장하는 실제 인물·소속사·관계자의 직접 발언 `발언자 + 원문 대사` 쌍 목록 (최대 5개, 기자 서술문 제외, 발언자가 뒤바뀌지 않도록 정확히 매칭)
4. key_dates_numbers: 핵심 시점·일정·수치 (예: 날짜, 연도, 경과 기간)
5. required_keywords: 본문 카드에 반드시 포함되어야 할 핵심 키워드 3~5개 (짧은 명사/어구)

아래 JSON만 출력하세요:
```json
{{
  "cause_and_event": "...",
  "key_detail_evidence": "...",
  "direct_quotes": ["..."],
  "speaker_quotes": [{{"speaker": "이서진", "quote": "..."}}],
  "key_dates_numbers": "...",
  "required_keywords": ["...", "...", "..."]
}}
```"""
    try:
        resp = _generate_with_retry(client, prompt)
        parsed = _extract_json_block(resp.text or "")
        sq_list = []
        for sq in (parsed.get("speaker_quotes") or []):
            if isinstance(sq, dict) and str(sq.get("speaker") or "").strip() and str(sq.get("quote") or "").strip():
                sq_list.append({"speaker": str(sq["speaker"]).strip(), "quote": str(sq["quote"]).strip()})
        return {
            "cause_and_event": str(parsed.get("cause_and_event") or "").strip(),
            "key_detail_evidence": str(parsed.get("key_detail_evidence") or "").strip(),
            "direct_quotes": [str(q).strip() for q in (parsed.get("direct_quotes") or []) if str(q).strip()][:2],
            "speaker_quotes": sq_list[:5],
            "key_dates_numbers": str(parsed.get("key_dates_numbers") or "").strip(),
            "required_keywords": [str(k).strip() for k in (parsed.get("required_keywords") or []) if str(k).strip()][:5],
        }
    except Exception:
        return {
            "cause_and_event": str(fact_sheet.get("core_event") or topic),
            "key_detail_evidence": "",
            "direct_quotes": [],
            "speaker_quotes": [],
            "key_dates_numbers": "",
            "required_keywords": [],
        }


_OUTLET_REPORTER_RE = re.compile(
    r"(?:선임|수석|책임|전문|객원|인턴|논설|편집|보도|취재|영상|사진)?"
    r"(?:기자|특파원|편집인|편집장|편집국장|논설위원|대기자|리포터|에디터|PD|아나운서|앵커)"
)


def _sanitize_outlet_label(raw_name: str) -> str:
    """언론사명 자리에서 기자 이름·직함(예: '이창석 선임기자(편집인)')을 제거한다."""
    s = (raw_name or "").strip()
    if not s:
        return ""
    if _OUTLET_REPORTER_RE.search(s):
        cleaned = re.sub(
            r"[가-힣A-Za-z·\s]{0,14}\s*" + _OUTLET_REPORTER_RE.pattern + r"(?:\s*\([^)]*\))?",
            "",
            s,
        ).strip(" ·|-/,()")
        if len(cleaned) < 2 or _OUTLET_REPORTER_RE.search(cleaned):
            return ""
        return cleaned
    return s


def _measure_body_lines_for_audit(text: str) -> list[str]:
    """렌더러(35px Pretendard Regular, max_w=940px) 기준으로 본문 줄바꿈 결과를 계산한다."""
    clean = " ".join(re.sub(r"\[\[([^\]]+)\]\]|\{\{([^\}]+)\}\}", lambda m: m.group(1) or m.group(2), text or "").split())
    if not clean:
        return []
    try:
        from PIL import Image, ImageDraw, ImageFont
        font_candidates = [
            Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Pretendard-Regular.ttf",
            Path(r"C:\Windows\Fonts\malgun.ttf"),
        ]
        font_path = next((p for p in font_candidates if p.exists()), None)
        if font_path is not None:
            font = ImageFont.truetype(str(font_path), 35)
            draw = ImageDraw.Draw(Image.new("RGB", (1080, 200)))
            max_w = 940
            lines: list[str] = []
            cur = ""
            for w in clean.split(" "):
                cand = f"{cur} {w}".strip() if cur else w
                if draw.textlength(cand, font=font) <= max_w:
                    cur = cand
                else:
                    if cur:
                        lines.append(cur)
                    cur = w
            if cur:
                lines.append(cur)
            return lines
    except Exception:
        pass
    # 폰트 미가용 시 폭 가중치 기반 폴백 (한 줄 ≈ 28.0 한글 단위)
    def _w_units(s: str) -> float:
        u = 0.0
        for ch in s:
            if ch == " ":
                u += 0.32
            elif ord(ch) < 128:
                u += 0.58
            else:
                u += 1.0
        return u

    lines = []
    cur = ""
    for w in clean.split(" "):
        cand = f"{cur} {w}".strip() if cur else w
        if _w_units(cand) <= 28.0:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


_DESK_LINE1_PREDICATES = (
    "난항", "표류", "급제동", "파국", "돌파", "반전", "충돌", "뒤집혀", "뒤집혔다",
    "철회", "제동", "확정", "반등", "종영", "위기", "급부상", "점화", "격화", "확산",
    "무산", "가결", "부결", "기각", "인용", "선고", "기소", "체포", "사퇴", "은퇴",
    "복귀", "중단", "연기", "재개", "개시", "돌입", "추락", "급등", "급락", "회복",
    "논란", "폭발", "촉구", "요구", "발표", "선언", "공개", "폭로", "반박", "경고",
    "제기", "수상", "별세", "타계", "영면", "혼전", "결혼", "이혼", "파경", "흥행",
    "논의", "검토", "추진", "착수", "협의",
    "공습", "감행", "강행", "타격", "공격", "폭격", "제재", "단행", "발령",
    "꺾여", "터져", "갈려", "막혀", "멈춰", "열려", "뜨거워", "커져", "달아",
)
_DESK_BARE_NOUN_ENDINGS = (
    "소추안", "개정안", "법안", "대법원장", "대통령", "국회의원", "의원", "대표",
    "후보", "장관", "총리", "시장", "지사", "검사", "판사", "변호사", "감독", "배우",
)
_DESK_AWKWARD_ABBREVS = ("대법 ", "민주 ", "국힘 ", "헌재 ")


_DESK_FILLER_LINE_PATTERNS = (
    r"인터뷰서\s*(?:직접\s*)?(?:밝|전|공개)",
    r"기자회견서\s*(?:직접\s*)?(?:밝|전|공개)",
    r"언론\s*통해\s*(?:전해|밝혀)",
    r"관심이\s*쏠리",
    r"이목이\s*집중",
    r"계획\s*공개",
    r"밝힌\s*계획",
    r"눈길을\s*끌",
    r"귀추가\s*주목",
)


def sanitize_external_exclusive_badge(badge_text: str, orig_title: str = "") -> str:
    """
    타 매체 [단독] 기사 인용 시 우리 채널 배지에 '단독'을 그대로 쓰지 않고,
    기사 성격에 맞는 키워드 배지(차기작, 인터뷰, 화제 등)로 자동 치환한다.
    """
    btxt = (badge_text or "").strip()
    if btxt != "단독":
        return btxt
    if "차기작" in orig_title:
        return "차기작"
    if "인터뷰" in orig_title:
        return "인터뷰"
    if any(k in orig_title for k in ("속보", "긴급")):
        return "속보"
    return "화제"


_DESK_AMBIGUOUS_SUBJECT_PATTERNS = (
    # 예: "트럼프, 쿠바 공습에 정면 충돌" -> A가 B를 때린 건지 B가 때린 건지 주객이 뒤바뀌어 읽히는 구문 차단
    r"^[^,]{1,12},\s*[^,]{1,18}(?:공습|공격|타격|폭격|제재|기소|탄핵|침공|제지)(?:에|으로|로)\s+",
)
_DESK_MUTUAL_CONFLICT_TERMS = ("정면 충돌", "정면충돌", "맞서")


def _check_headline_subject_clarity(line1: str) -> str:
    """
    1번째 줄 헤드라인만 단독으로 읽었을 때 행위 주체(가해자/결정자)와 대상(피해자/상대방)이
    반대 의미로 오독될 여지가 있으면 오류 사유 문자열을 반환한다.
    """
    l1 = (line1 or "").strip()
    if not l1:
        return ""
    for pat in _DESK_AMBIGUOUS_SUBJECT_PATTERNS:
        if re.search(pat, l1):
            return (
                f"[Desk QA / 주객 오독 차단] 1번째 줄('{l1}')의 조사('~에/~으로')가 행위 주체와 대상을 혼동시킵니다. "
                f"능동형으로 명확히 재작성하세요 (예: '트럼프, 쿠바 아바나 전격 공습' 또는 '트럼프 쿠바 공습에 마가 반발')."
            )
    if any(t in l1 for t in _DESK_MUTUAL_CONFLICT_TERMS) and "," in l1:
        # "A, B ...에 정면 충돌" 형태는 상호 대립 양측 주체가 불명확함
        if re.search(r"(?:에|으로|로)\s*(?:정면\s*충돌|맞서)", l1):
            return (
                f"[Desk QA / 대립 주체 불명확] 1번째 줄('{l1}')에 상호 대립 표현이 쓰였으나 충돌 양측 주체가 모호합니다. "
                f"주체와 대상을 한 줄 안에서 분명한 능동형으로 다시 작성하세요."
            )
    return ""


def run_desk_qa(bible: dict) -> list[str]:
    """
    언론사 편집국장(데스크) 자체 교열 2단계 검증:
    1) type_b 1번째 줄에 서술어/상태어가 빠져 단순 명사 나열로 끝났는가?
    2) 배경지식 없는 독자가 3줄만 보고 사건의 인과관계를 이해할 수 있는가? (3줄 독립 구조)
    3) 오른쪽 공간이 비는 짧은 줄(13자 미만)이나 어색한 단어 축약이 있는가?
    4) 캡션 본문이 개조식 나열이 아닌 자연스러운 기승전결 기사 문체인가?
    """
    issues: list[str] = []
    slides = sorted(bible.get("slides", []), key=lambda s: s.get("index", 0))
    if not slides:
        return issues

    cover = slides[0]
    cover_type = str(
        cover.get("cover_type")
        or (bible.get("render") or {}).get("cover_type")
        or "type_a"
    ).strip().lower()
    if cover_type in ("type_b", "type_d"):
        cover_hl = str(cover.get("headline") or "").strip()
        lines = [ln.strip() for ln in cover_hl.splitlines() if ln.strip()]
        if len(lines) != 3:
            issues.append(f"[Desk QA] {cover_type} 표지는 정확히 독립된 3줄이어야 합니다 (현재 {len(lines)}줄).")
        else:
            l1 = lines[0]
            has_pred = any(kw in l1 for kw in _DESK_LINE1_PREDICATES)
            bare_end = any(l1.endswith(sfx) for sfx in _DESK_BARE_NOUN_ENDINGS)
            if not has_pred or bare_end:
                issues.append(
                    f"[Desk QA] 1번째 줄('{l1}')이 단순 명사 나열로 끝났습니다. "
                    f"강한 서술어/상태어(난항, 급제동, 급부상, 충돌, 공습, 확정, 철회 요구 등)를 포함한 완결형 훅 헤드라인으로 재작성하세요."
                )
            clarity_err = _check_headline_subject_clarity(l1)
            if clarity_err:
                issues.append(clarity_err)
            for idx_ln, ln in enumerate(lines, 1):
                if len(ln) < 13:
                    issues.append(
                        f"[Desk QA] {idx_ln}번째 줄('{ln}', {len(ln)}자)이 너무 짧아 오른쪽 공간이 빕니다. 공백 포함 15~17자로 충실히 채우세요."
                    )
                if any(ab in ln for ab in _DESK_AWKWARD_ABBREVS):
                    issues.append(
                        f"[Desk QA] {idx_ln}번째 줄('{ln}')에 어색한 단어 축약이 감지되었습니다. 온전한 어절로 작성하세요."
                    )
                if idx_ln >= 2 and any(re.search(pat, ln) for pat in _DESK_FILLER_LINE_PATTERNS):
                    issues.append(
                        f"[Desk QA / 껍데기 문장 차단] {idx_ln}번째 줄('{ln}')이 새 팩트 없는 메타·전달 형식 문장입니다. "
                        f"실제 발언 핵심, 구체적 조건·일정·수치, 배경·이유, 향후 파장으로 재작성하세요."
                    )
        if cover_type == "type_d":
            btxt = str(cover.get("badge_text") or bible.get("badge_text") or "").strip()
            if not btxt or len(btxt) > 8:
                issues.append(f"[Desk QA] type_d 배지 텍스트('{btxt}')는 6자 이내 핵심 키워드/수치여야 합니다.")
    elif cover_type == "type_c":
        cover_hl = str(cover.get("headline") or "").strip()
        lines = [ln.strip() for ln in cover_hl.splitlines() if ln.strip()]
        if not (2 <= len(lines) <= 3):
            issues.append(f"[Desk QA] type_c 인용구 표지는 2~3줄이어야 합니다 (현재 {len(lines)}줄).")
        sp = str(cover.get("quote_speaker") or bible.get("quote_speaker") or "").strip()
        if not sp:
            issues.append("[Desk QA] type_c 인용구 표지에는 `quote_speaker`(발언자 이름 · 직함)가 필수입니다.")

    cap = str(bible.get("caption") or "")
    if re.search(r"[①②③④⑤⑥⑦⑧⑨⑩]", cap):
        issues.append("[Desk QA] 캡션에 개조식 원문자(①②③ 등) 나열이 포함되었습니다. 자연스러운 기승전결 문장으로 재작성하세요.")
    if re.search(r"^\s*[-•*]\s+", cap, flags=re.M):
        issues.append("[Desk QA] 캡션에 보고서식 불릿(-/•/*) 나열이 포함되었습니다. 자연스러운 기사 문체로 재작성하세요.")
    pc = str(bible.get("pinned_comment") or "")
    if any(bad_q in pc for bad_q in ("여러분은 어떻게 보시나요", "여러분은 어떻게 생각하시나요", "어떻게 생각하시나요?")):
        issues.append("[Desk QA] 고정댓글에 뻔한 질문('어떻게 보시나요?' 등) 금지 — A vs B 투표형 또는 1번 vs 2번 선택형으로 작성하세요.")

    # [정통 취재 원칙: News Hook Lock] 1줄 헤드라인이 원본 기사 제목의 핵심 뉴스(새 소식)와 일치하는지 최우선 검증
    orig_title = str(bible.get("_source_title") or (bible.get("sources") or [{}])[0].get("title") or "").strip()
    if orig_title and cover_type in ("type_b", "type_d") and slides:
        l1_now = (str(cover.get("headline") or "").splitlines() or [""])[0].strip()
        hook_terms = [
            ht for ht in ("차기작", "단독", "공식 발표", "신작", "컴백", "결혼", "열애", "이혼", "은퇴", "사퇴", "선고", "생중계", "탄핵", "철회", "취소", "출연", "확정", "계약", "재계약")
            if ht in orig_title
        ]
        # 제목에 있는 핵심 뉴스 훅 키워드(예: '차기작')가 1줄에 전혀 없으면 과거 배경/전작 실적으로 빗나간 오보로 판정
        content_hooks = [ht for ht in hook_terms if ht not in ("단독",)]
        if content_hooks and not any(ht in l1_now for ht in content_hooks):
            issues.append(
                f"[Desk QA / News Hook Lock] 1번째 줄('{l1_now}')이 원본 기사 제목('{orig_title}')의 핵심 새 소식({', '.join(content_hooks)})을 놓치고 있습니다. "
                f"과거 배경/전작 실적이 아닌 오늘의 새로운 소식을 1번째 줄 메인 주제로 고정하세요."
            )
        if ("단독" in orig_title or "[단독]" in orig_title) and cover_type == "type_d":
            btxt_now = str(cover.get("badge_text") or bible.get("badge_text") or "").strip()
            if btxt_now == "단독":
                suggested = sanitize_external_exclusive_badge(btxt_now, orig_title)
                issues.append(
                    f"[Desk QA / 타 매체 단독 안전장치] 타 매체 [단독] 기사를 인용할 때 우리 배지에 '단독'을 그대로 쓰면 안 됩니다. '{suggested}' 등 기사 성격에 맞는 키워드 배지로 치환하세요."
                )
            elif btxt_now and btxt_now not in ("차기작", "인터뷰", "화제", "속보", "신작"):
                issues.append(
                    f"[Desk QA / News Hook Lock] 원본 기사 제목에 '[단독]'이 있는데 과거 실적 배지('{btxt_now}')를 사용했습니다. 배지를 '차기작' 또는 '인터뷰'로 수정하세요."
                )
    return issues


def audit_editorial_quality(bible: dict) -> list[str]:
    """편집국장 최종 팩트 검수: (0) Desk QA 2단계 교열, (1) 필수 팩트/키워드 누락, (2) 2번 카드 떡밥 회수, (3) Alt-Text 사진 묘사 금지 검사."""
    issues: list[str] = list(run_desk_qa(bible))
    slides = sorted(bible.get("slides", []), key=lambda s: s.get("index", 0))
    if len(slides) < 3:
        return issues

    body_slides = slides[1:-1]
    body_text = " ".join(
        f"{sl.get('headline', '')} {sl.get('subtext', '')}" for sl in body_slides
    )
    slide2_text = f"{body_slides[0].get('headline', '')} {body_slides[0].get('subtext', '')}"

    # 1) 금지된 사진 묘사(Alt-Text) 검사
    alt_hits = []
    for sl in slides[:-1]:
        txt = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
        for pat in ALT_TEXT_FORBIDDEN_PATTERNS:
            if pat in txt:
                alt_hits.append(f"카드 {sl.get('index')}('{pat}')")
    if alt_hits:
        issues.append(f"사진 묘사(Alt-Text) 금지 표현 발견: {', '.join(alt_hits)}")

    # 2) 필수 팩트 키워드 및 직접 인용구 포함 검사
    mf = bible.get("mandatory_facts") or {}
    req_kws = [str(k).strip() for k in (mf.get("required_keywords") or []) if len(str(k).strip()) >= 2]
    if req_kws:
        missing_kws = [kw for kw in req_kws if kw not in body_text]
        # 핵심 키워드 중 절반 이상 누락 시 실패
        if len(missing_kws) > max(1, len(req_kws) // 2):
            issues.append(f"필수 팩트 키워드 본문 누락: {', '.join(missing_kws)}")

    quotes = [str(q).strip() for q in (mf.get("direct_quotes") or []) if len(str(q).strip()) >= 4]
    if quotes and ('"' not in body_text and "“" not in body_text and "‘" not in body_text):
        issues.append("당사자·관계자 직접 인용구(\"...\")가 본문 카드에 포함되지 않음")

    # 3) 2번 카드 떡밥 회수(원인/핵심 디테일 포함) 검사
    cause_tokens = [
        t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", f"{mf.get('cause_and_event', '')} {mf.get('key_detail_evidence', '')}")
        if t not in ("있는", "했다", "했습니다", "대한", "위해", "통해", "것으로", "이유", "사건", "모습")
    ]
    if cause_tokens and not any(tok in slide2_text for tok in cause_tokens[:8]):
        issues.append("2번 카드에서 표지 질문에 대한 핵심 원인/정답(Hook-Payoff)이 즉시 회수되지 않음")

    # 4) 속 빈 AI 상투어(클리셰) 및 사족 감상 카드 전면 금지
    ai_cliche_phrases = (
        "시선을 사로잡",
        "빛나는 존재감",
        "존재감 증명",
        "존재감을 증명",
        "특색 있는",
        "완성도 높은 무대",
        "뜨거운 호응",
        "앞으로의 행보",
        "기대됩니다",
        "면모 입증",
        "면모를 입증",
        "대세 아이돌",
        "독보적인 분위기",
        "독보적인 비주얼",
        "매력을 발산",
        "감탄을 자아내",
        "고스란히 전달",
        "열기를 고스란히",
        "긴장감을 생생하게",
        "공감을 자아낼",
        "큰 웃음을 선사",
        "재미를 선사",
        "이목이 쏠립니다",
        "기대감을 높",
        "궁금증을 자아",
    )
    for sl in body_slides:
        txt = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
        hit_cliches = [cp for cp in ai_cliche_phrases if cp in txt]
        if hit_cliches:
            issues.append(
                f"카드 {sl.get('index')}번 속 빈 AI 상투어(클리셰) 금지('{', '.join(hit_cliches)}') — 구체적 팩트나 의상·소품·무대 디테일로 교체하세요"
            )

    # 5) 인용구 발언자 100% 팩트체크 (발언자 뒤바뀜 차단)
    sp_quotes = mf.get("speaker_quotes") or []
    all_speakers = list({str(sq.get("speaker") or "").strip() for sq in sp_quotes if str(sq.get("speaker") or "").strip()})
    for sl in body_slides:
        txt = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
        found_qs = re.findall(r'["“]([^"”]{4,})["”]', txt)
        for fq in found_qs:
            fq_clean = re.sub(r"\s+", "", fq)
            for sq in sp_quotes:
                sp_name = str(sq.get("speaker") or "").strip()
                sq_text = re.sub(r"\s+", "", str(sq.get("quote") or ""))
                if not sp_name or len(sq_text) < 4:
                    continue
                if fq_clean in sq_text or sq_text in fq_clean:
                    other_speakers = [o for o in all_speakers if o != sp_name and o in txt]
                    if other_speakers and sp_name not in txt:
                        issues.append(
                            f"카드 {sl.get('index')}번 인용구 발언자 오보: \"{fq}\"의 실제 발언자는 '{sp_name}'이나 본문에 '{', '.join(other_speakers)}'만 언급됨"
                        )

    # 5-1) 가짜 인용구 금지: 기자의 서술 문장을 큰따옴표로 묶는 어색한 표현 차단
    narrative_quote_pat = re.compile(
        r'(?:차지했다|기록했다|오르며|이름을\s*올렸다|집계됐다|밝혀졌다|선정됐다|매겨졌다|나타났다|전해졌다|알려졌다|랭킹\s*\d+위)'
    )
    for sl in body_slides:
        txt = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
        for fq in re.findall(r'["“]([^"”]{6,})["”]', txt):
            if narrative_quote_pat.search(fq):
                issues.append(
                    f"카드 {sl.get('index')}번 가짜 인용구 금지: 기자의 서술 문장(\"{fq}\")을 큰따옴표로 묶지 마세요. 큰따옴표는 실제 인물·소속사·관계자의 직접 발언에만 사용하세요."
                )
                break

    # 6) 방송 일시·발매일 안내 1회 제한 (마지막 본문 카드에만 허용)
    sched_pat = re.compile(r"(?:\d{1,2}일\s*(?:금요일|토요일|일요일|월요일|화요일|수요일|목요일|밤|오후|오전)?\s*\d{0,2}시|\d{1,2}시\s*\d{1,2}분|금요일\s*밤|토요일\s*밤|일요일\s*밤|방송됩니다|공개됩니다|발매됩니다|개봉합니다)")
    sched_indices = [sl.get("index") for sl in body_slides if sched_pat.search(f"{sl.get('headline', '')} {sl.get('subtext', '')}")]
    if len(sched_indices) > 1:
        issues.append(f"방송·발매 일시 안내가 본문 여러 카드({sched_indices})에 중복됨 — 마지막 본문 카드에 딱 1번만 작성하세요")
    elif len(sched_indices) == 1 and len(body_slides) >= 2 and sched_indices[0] != body_slides[-1].get("index"):
        issues.append(f"방송·발매 일시 안내({sched_indices[0]}번)는 마지막 본문 카드({body_slides[-1].get('index')}번)에만 배치하세요")

    # 7) 표지 핵심 주어+사건 필수 포함 & 스포일러 금지 & 카피 길이 압축 검사
    cover_hl = str(slides[0].get("headline") or "")
    for sp_w in ("사실무근", "전면 부인", "단순 해프닝", "해프닝으로", "결혼설 부인", "열애설 부인", "결국 해프닝"):
        if sp_w in cover_hl:
            issues.append(
                f"1번 표지 제목에 결론 스포일러('{sp_w}')가 포함됨 — 사건 발단과 궁금증 훅(Curiosity Gap)으로 바꾸고 결론은 2번 카드에서 밝히세요"
            )
            break

    # 표지에 핵심 주어(인물명·그룹명·브랜드명·작품명) 필수 포함 및 커뮤니티 추상 드립 단독 사용 차단
    cover_banned_drips = ("미녀의 축복", "레전드 갱신", "끊이지 않는 순간", "비주얼 폭발", "미모 실화")
    if any(bd in cover_hl for bd in cover_banned_drips):
        issues.append(
            f"1번 표지 제목('{cover_hl}')에 추상적 감탄사·커뮤니티 드립이 사용됨 — 반드시 '핵심 고유명사(인물·그룹명) + 핵심 사건'으로 작성하세요"
        )
    subject_candidates = [
        str(k).strip() for k in (bible.get("_subject_candidates") or mf.get("required_keywords") or [])
        if len(str(k).strip()) >= 2
    ]
    if subject_candidates and not any(sc in cover_hl for sc in subject_candidates):
        issues.append(
            f"1번 표지 제목('{cover_hl}')에 핵심 주어({', '.join(subject_candidates[:3])})가 누락됨 — 표지에 반드시 인물/그룹/작품명과 핵심 사건을 넣으세요"
        )

    cover_lines = [ln.strip() for ln in cover_hl.splitlines() if ln.strip()]
    cover_type = str(
        slides[0].get("cover_type")
        or (bible.get("render") or {}).get("cover_type")
        or "type_a"
    ).strip().lower()
    if cover_type in ("type_b", "type_d"):
        if len(cover_lines) != 3 or any(len(ln) < 13 or len(ln) > 18 for ln in cover_lines):
            issues.append(
                f"1번 표지({cover_type} 3줄 단독 완결형 브리핑) 제목 규격 위반({cover_lines}) — 정확히 3줄(\\n으로 줄바꿈), 한 줄당 공백 포함 15~17자(총 45~51자)로 오른쪽 공간이 비지 않게 꽉 채워 작성하세요(1줄 기·핵심 주체/사건 · 2줄 승·결정적 내용 · 3줄 전/결·파장/쟁점)"
            )
    elif cover_type == "type_c":
        if not (2 <= len(cover_lines) <= 3):
            issues.append(
                f"1번 표지(type_c 인용구/발언형) 제목 규격 위반({cover_lines}) — 핵심 실제 발언을 2~3줄(줄당 14~16자)로 압축하세요"
            )
    elif cover_type == "type_a":
        if len(cover_lines) > 2 or any(len(ln) > 13 for ln in cover_lines):
            issues.append(
                f"1번 표지(type_a) 제목 규격 위반({cover_lines}) — 무조건 2줄(\\n 1회, 3줄 금지), 줄당 공백 포함 9~12자(총 20~24자 이내)로 작성하세요"
            )
    elif len(cover_lines) > 3 or any(len(ln) > 16 for ln in cover_lines):
        issues.append(
            f"1번 표지 제목이 너무 깁니다({cover_lines}) — 수식어·직함을 덜어내고 한 줄당 공백 포함 10~12자 이내로 압축하세요"
        )

    # 8) 본문(subtext) 3줄 완결 및 마지막 줄 단어 1~2개 고립(Orphan) 방지 검사
    for sl in body_slides:
        sub_raw = str(sl.get("subtext") or "").strip()
        if not sub_raw:
            continue
        sub_clean = " ".join(sub_raw.split())
        wrapped = _measure_body_lines_for_audit(sub_clean)
        if len(wrapped) > 3:
            last_ln = wrapped[-1].strip()
            last_words = len(last_ln.split())
            if last_words <= 2 or len(last_ln) <= 10:
                issues.append(
                    f"카드 {sl.get('index')}번 본문 마지막 줄 고립('{last_ln}') 발생 — 현재 {len(sub_clean)}자({len(wrapped)}줄)입니다. 공백 포함 65~75자 이내 3줄로 문장을 다듬어 완결하세요"
                )
            else:
                issues.append(
                    f"카드 {sl.get('index')}번 본문이 {len(wrapped)}줄({len(sub_clean)}자)로 너무 깁니다 — 공백 포함 65~75자 이내 3줄로 압축하세요"
                )

    # 8-1) 표지-2번 컷 동어반복 금지 & 모든 본문 컷 구체적 고유명사/팩트 최소 1개 필수 포함
    if str(bible.get("editorial_mode") or "").lower() == "tribute" and body_slides:
        s2_hl = str(body_slides[0].get("headline") or "")
        s1_hl = str(slides[0].get("headline") or "")
        if any(w in s2_hl and w in s1_hl for w in ("별세", "타계", "영면", "사망", "96세")):
            issues.append(
                f"2번 카드 소제목('{s2_hl}')이 1번 표지 제목과 동어반복됨 — 2번 컷부터 바로 구체적 서사(대표작·업적 등)로 시작하세요"
            )
    proper_noun_pat = re.compile(r"(?:\d{2,4}년|\d+회|\d+세|\d+억|\d+만|['‘《\"][^'’》\"]{2,}['’》\"]|아카데미|오스카|칸|베니스|골든글로브|그래미|빌보드)")
    for sl in body_slides:
        txt = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
        if not proper_noun_pat.search(txt):
            issues.append(
                f"카드 {sl.get('index')}번에 구체적 고유명사(작품명 '...', 연도, 수상 횟수 등 팩트)가 누락됨 — 최소 1개 이상 포함하세요"
            )

    # 8-2) 본문 슬라이드 소제목·본문 핵심 키워드 일치 검사 (불일치 차단)
    _hl_stop = {"대한", "통해", "위한", "관련", "이후", "이번", "오늘", "최근", "전면", "공개", "직접", "전격", "긴급", "최종", "공식", "핵심", "논란", "이슈"}
    for sl in body_slides:
        hl_s = str(sl.get("headline") or "").strip()
        sub_s = str(sl.get("subtext") or "").strip()
        if not hl_s or not sub_s:
            continue
        hl_toks = [
            t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", hl_s)
            if t not in _hl_stop
        ]
        # 조사(은/는/이/가/을/를/에/의/로/와/과/도) 제거한 어근 비교
        if hl_toks:
            def _stem(w: str) -> str:
                return re.sub(r"(?:은|는|이|가|을|를|에|의|로|와|과|도|만|서|며|고)$", "", w) if len(w) >= 3 else w
            sub_norm = re.sub(r"\s+", "", sub_s)
            matched = any((_stem(t) in sub_norm or t[:2] in sub_norm) for t in hl_toks if len(_stem(t)) >= 2)
            if not matched:
                issues.append(
                    f"카드 {sl.get('index')}번 소제목('{hl_s}')과 본문 핵심 내용이 불일치합니다 — 소제목과 본문이 100% 같은 팩트를 말하도록 수정하세요"
                )

    if str(bible.get("editorial_mode") or "").lower() == "tribute" and len(body_slides) >= 2:
        last_body = body_slides[-1]
        lb_txt = f"{last_body.get('headline', '')} {last_body.get('subtext', '')}"
        if any(dw in lb_txt for dw in ("대변인", "사망 사실을", "영면 소식을", "ㅅ망 소식을", "확인했다")):
            issues.append(
                f"Tribute 마지막 본문 카드({last_body.get('index')}번)에 건조한 유족/대변인 발표 문구 금지 — 고인의 90대 말년 작품·열정 서사로 마무리하세요"
            )
        # 연대기(시간 순서) 엄수 검사: 앞선 컷의 연도가 뒤쪽 컷의 연도보다 늦으면 역전 차단
        prev_max_yr = None
        prev_idx = None
        for sl in body_slides:
            t_sl = f"{sl.get('headline', '')} {sl.get('subtext', '')}"
            yrs = [int(y) for y in re.findall(r"(19\d{2}|20\d{2})년", t_sl)]
            if yrs:
                cur_min_yr = min(yrs)
                cur_max_yr = max(yrs)
                if prev_max_yr is not None and cur_max_yr < prev_max_yr - 2:
                    issues.append(
                        f"Tribute 연대기 시간 순서 역전({prev_idx}번 카드 {prev_max_yr}년 -> {sl.get('index')}번 카드 {cur_min_yr}년) — 반드시 데뷔/전성기 -> 대표작/수상 -> 말년 투혼 순서로 배치하세요"
                    )
                    break
                prev_max_yr = cur_max_yr
                prev_idx = sl.get("index")

    return issues


def build_bible(
    raw_sources_path: Path,
    cards: int = 7,
    lang: str = "ko",
    theme: str = "magazine_fullbleed",
    viral_remake: bool = False,
    photo_mode: str = "press_photo",
    cover_type: str = "type_a",
) -> dict:
    raw = json.loads(raw_sources_path.read_text(encoding="utf-8"))
    raw_ct = str(cover_type or "type_a").strip().lower()
    if raw_ct == "auto":
        cover_type = select_auto_cover_type(raw)
        print(f"  [AUTO 표지 모드] 기사 성격 분석 결과 -> '{cover_type}' 자동 선정")
    else:
        cover_type = _normalize_cover_type(raw_ct)
    effective_photo_mode = "press_photo" if (photo_mode == "press_photo" or raw.get("photo_mode") == "press_photo") else "ai_editorial"
    is_press = (effective_photo_mode == "press_photo")
    is_viral = (not is_press) and (viral_remake or (raw.get("ingest_mode") == "viral_remake") or bool(raw.get("story_concept")))
    cat = raw.get("category", "culture" if is_viral else "economy")
    tone = TONE_RULES.get(cat, TONE_RULES["economy"])
    client = get_gemini_client()

    # 단일 기본 테마 영구 고정: 항상 magazine_fullbleed 사용
    theme = _load_default_theme()
    is_split = False
    cat_ko_map = {
        "politics": "정치",
        "economy": "경제",
        "society": "사회",
        "culture": "문화",
        "entertainment": "연예",
        "variety": "예능",
        "sports": "스포츠",
    }
    cat_ko = "스토리" if is_viral else cat_ko_map.get(cat, "뉴스")
    n_numbered = max(1, cards - 3)

    if is_viral:
        story_concept = raw.get("story_concept") or {
            "story_type": "heartwarming",
            "core_plot": raw.get("source_excerpt") or raw.get("topic", ""),
            "mood": "따뜻하고 흥미로운 분위기",
            "subjects": [],
            "setting": "",
            "emotional_arc": "기-승-전-결",
            "art_direction": "warm 3D illustration",
            "key_beats": raw.get("facts") or [],
        }
        story_type = story_concept.get("story_type", "heartwarming")
        if story_type not in VIRAL_TONE_RULES:
            story_type = "heartwarming"
        tone = VIRAL_TONE_RULES[story_type]
        art_dir = story_concept.get("art_direction") or "warm 3D illustration"
        fact_sheet = {
            "verified_facts": story_concept.get("key_beats") or raw.get("facts") or [story_concept.get("core_plot", "")],
            "key_numbers": [],
        }
        badge_map = {"animal": "반려이야기", "heartwarming": "따뜻한 사연", "trivia_humor": "해외 화제"}
        viral_badge = badge_map.get(story_type, "해외 사연")

        _prof = load_local_profile()
        _prof_brand = _prof.get("brand_label", "your_brand_name")
        _prof_handle = _prof.get("channel_handle", "@your_instagram_id")
        bible = {}
        for attempt in range(1, 3):
            if is_split:
                write_prompt = f"""당신은 한국 인스타그램 감성에 특화된 해외 사연 스토리 카드뉴스 수석 에디터입니다.
아래 `story_concept`만을 재료로 원문 표현·사진을 전혀 베끼지 않고 **백지에서 완전히 새로운 한국어 스토리** {cards}장을 재창작하세요.

[사연 유형]: {story_type}
[문체 규칙]: {tone}
[스토리 컨셉]: {json.dumps(story_concept, ensure_ascii=False)}

[editorial_split {cards}장 구성 규칙]
- 1장 (index 1): `"layout": "cover_box_highlight"`, `"visual_mode": "ai_editorial"`, `"badge": "{viral_badge}"`, headline에 핵심 단어 1곳을 `[[핵심단어]]` 주황 박스 강조 (줄바꿈 `\n` 1회 포함), subtext 1줄.
- 2장 ~ {cards - 2}장 ({n_numbered}장): `"layout": "split_numbered"`, `"number": "01"`~`"{n_numbered:02d}"`, `"visual_mode": "ai_editorial"`, 이야기가 기-승-전-결로 자연스럽게 이어지도록 headline 2~3줄 작성 (필요시 `{{단어}}` 골드 강조 1곳).
- {cards - 1}장: `"layout": "issue_vertical_bar"`, `"visual_mode": "typo_data_card"`, `"kicker": "이야기의 여운"`, headline 1~2줄, subtext 4~5줄(따뜻한 시선과 질문으로 마무리).
- {cards}장: `"layout": "reaction_boxes"`, `"visual_mode": "typo_data_card"`, `"kicker": "공감 포인트"`, `"headline": "이런 점이 와닿았어요"`, `"reactions": ["공감 문구1", "공감 문구2", "공감 문구3", "공감 문구4"]`, `"is_ending": true`.

[필수 AI 일러스트·안전 규칙]
1. `ai_editorial` 카드의 `ai_prompt`(영어)는 원본 사진의 구도나 특정 인물 얼굴을 베끼지 말고, **`{art_dir}`** (또는 storybook watercolor / cinematic art) 스타일로 새롭게 작성하세요.
2. **`ai_prompt`에 절대 금지 단어**: `portrait`, `face`, `celebrity`, `photorealistic person`, `real person`, `politician`, `actor`, `actress`, `idol`, `athlete` — 이 단어들은 부정문(`no ...`) 형태로도 절대 쓰지 말고, 동물·사물·풍경·뒷모습·실루엣 중심으로 따뜻하게 묘사한 뒤 끝에 `no text, no watermark`만 붙이세요.
3. `render.style_preset`은 `"editorial_split"`, `render.show_page_badge`는 반드시 `false`로 두세요.
4. `slug`는 소문자 영문+숫자+하이픈(`a-z0-9-`)으로 작성하세요.
5. `caption` 하단에 반드시 다음 문장을 그대로 포함하세요:
   `{VIRAL_DISCLAIMER}`

아래 JSON만 출력하세요:
```json
{{
  "date": "{raw.get('date', datetime.date.today().strftime('%Y%m%d'))}",
  "category": "{cat}",
  "slug": "english-short-slug",
  "title": "카드뉴스 대표 제목",
  "caption": "인스타 본문 캡션\\n\\n{VIRAL_DISCLAIMER}",
  "pinned_comment": "고정 댓글 문구",
  "hashtags": ["해외사연", "반려동물", "카드뉴스", "따뜻한이야기", "공감"],
  "render": {{
    "style_preset": "editorial_split",
    "show_page_badge": false,
    "bottom_scrim": true,
    "output_root": "E:\\\\인스타 카드뉴스\\\\완성본",
    "brand_label": "{_prof_brand}",
    "channel_handle": "{_prof_handle}",
    "footer_source_label": "AI 일러스트 재구성"
  }},
  "slides": [
    {{
      "index": 1,
      "layout": "cover_box_highlight",
      "visual_mode": "ai_editorial",
      "badge": "{viral_badge}",
      "headline": "첫 줄 제목\\n[[핵심단어]] 이야기",
      "subtext": "부제 한 줄",
      "ai_prompt": "{art_dir}, cozy warm golden hour lighting, adorable golden retriever silhouette waiting by wooden station bench, storybook atmosphere, no text, no watermark"
    }}
  ]
}}
```"""
            else:
                write_prompt = f"""당신은 한국 인스타그램 감성에 특화된 해외 사연 스토리 카드뉴스 수석 에디터입니다.
아래 `story_concept`만을 재료로 원문 표현·사진을 전혀 베끼지 않고 **백지에서 완전히 새로운 한국어 스토리** {cards}장을 재창작하세요.

[사연 유형]: {story_type}
[문체 규칙]: {tone}
[스토리 컨셉]: {json.dumps(story_concept, ensure_ascii=False)}

[필수 AI 일러스트·안전 규칙]
1. 강조는 `{{단어}}`(골드), `{{r:단어}}`(레드), `{{b:단어}}`(블루) 중괄호만 사용하세요.
2. `ai_editorial` 카드의 `ai_prompt`(영어)는 **`{art_dir}`** 스타일로 작성하고, `portrait`, `face`, `celebrity`, `photorealistic person`, `real person`을 절대 넣지 마세요.
3. `render.show_page_badge`는 반드시 `false`, 마지막 {cards}번째 카드는 `"is_ending": true`.
4. `caption` 하단에 반드시 `{VIRAL_DISCLAIMER}` 문구를 포함하세요.

아래 JSON만 출력하세요:
```json
{{
  "date": "{raw.get('date', datetime.date.today().strftime('%Y%m%d'))}",
  "category": "{cat}",
  "slug": "english-short-slug",
  "title": "카드뉴스 대표 제목",
  "caption": "인스타 본문 캡션\\n\\n{VIRAL_DISCLAIMER}",
  "pinned_comment": "고정 댓글 문구",
  "hashtags": ["해외사연", "카드뉴스", "따뜻한이야기", "공감", "스토리"],
  "render": {{
    "show_page_badge": false,
    "bottom_scrim": true,
    "output_root": "E:\\\\인스타 카드뉴스\\\\완성본",
    "brand_label": "스토리 브리핑"
  }},
  "slides": [
    {{
      "index": 1,
      "visual_mode": "ai_editorial",
      "theme": "warm_paper",
      "kicker": "{viral_badge}",
      "headline": "제목 {{강조}}",
      "subtext": "부제 한 줄",
      "ai_prompt": "{art_dir}, cozy warm lighting, symbolic storybook scene, no text, no watermark"
    }}
  ]
}}
```"""
            w_resp = _generate_with_retry(client, write_prompt)
            bible = _extract_json_block(w_resp.text or "")
            bible["sources"] = raw.get("sources", [])
            bible["source_excerpt"] = raw.get("source_excerpt", "")
            bible["fact_sheet"] = fact_sheet
            bible["story_concept"] = story_concept
            bible["story_tone"] = story_type
            bible["slug"] = _make_slug(bible.get("slug", ""))

            # 필수 고지 문구 강제 보장
            cap = (bible.get("caption") or "").strip()
            if VIRAL_DISCLAIMER not in cap:
                bible["caption"] = f"{cap}\n\n{VIRAL_DISCLAIMER}".strip()

            if main_protagonists:
                bible["_subject_candidates"] = list(main_protagonists)
            bible["editorial_mode"] = editorial_mode
            if editorial_mode == "tribute":
                # 추모 모드: 토론형·가벼운 댓글 유도 문구 강제 제거 및 정중 추모 문구 보정
                cap_str = str(bible.get("caption") or "")
                for bad_q in (
                    "이번 소식에 대해 어떻게 생각하시나요?",
                    "여러분은 어떻게 생각하시나요?",
                    "여러분은 어떻게 보시나요?",
                    "의견은 댓글로 남겨주세요.",
                    "이 소식 궁금해할 사람에게도 보내주고요.",
                ):
                    cap_str = cap_str.replace(bad_q, "")
                cap_str = re.sub(r"\n{3,}", "\n\n", cap_str).strip()
                if "명복을 빕니다" not in cap_str:
                    cap_str = f"{cap_str}\n\n삼가 고인의 명복을 빕니다."
                bible["caption"] = cap_str
                pc_str = str(bible.get("pinned_comment") or "")
                if any(k in pc_str for k in ("어떻게", "의견", "댓글", "보시나요", "생각하시나요")) or not pc_str:
                    bible["pinned_comment"] = "스크린과 연출로 시대를 빛낸 거장의 발자취를 기억하며, 삼가 고인의 명복을 빕니다."
                if bible.get("slides"):
                    last_sl = bible["slides"][-1]
                    last_sl["headline"] = "삼가 고인의 명복을 빕니다"
            _enforce_magazine_structure(bible, cards=cards, cover_type=cover_type)
            render_cfg = bible["render"]
            render_cfg["footer_source_label"] = "AI 일러스트 재구성"

            # 민감어 초성 자동 검열
            bible = _censor_recursive(bible)
            # Gate 04 오탐 방지: 부정문 형태("no real person" 등) 자동 정리
            for sl in bible.get("slides", []):
                if sl.get("ai_prompt"):
                    sl["ai_prompt"] = re.sub(
                        r",?\s*\bno\s+(?:real\s+person|photorealistic\s+person|portrait|face|celebrity|politician|actor|actress|idol|athlete)s?\b",
                        "",
                        sl["ai_prompt"],
                        flags=re.I,
                    ).strip(" ,")
            # 허용 테마 정규화
            allowed_themes = {"dark", "navy", "warm_paper", "crimson_accent"}
            for sl in bible.get("slides", []):
                if sl.get("theme") not in allowed_themes:
                    sl["theme"] = "warm_paper" if sl.get("index", 1) == 1 else "dark"

            ov = _overlap_pct(bible["source_excerpt"], bible)
            print(f"  [재창작 {attempt}차 | 톤: {story_type}] 컨셉 대비 5-gram 일치율: {ov:.1f}%")
            if ov <= 20.0:
                break
        return bible

    # 1단계: 객관적 fact_sheet 추출
    fact_prompt = f"""아래 수집 자료에서 기자의 논평·수식어·추측을 완전히 배제하고, 육하원칙·수치·공식 발언 인용구만 뽑아 JSON으로 정리하세요.

[자료]
{json.dumps(raw, ensure_ascii=False)[:14000]}

```json
{{
  "verified_facts": ["팩트1", "팩트2", "팩트3", "팩트4", "팩트5", "팩트6"],
  "key_numbers": ["수치1", "수치2"],
  "official_quotes": ["공식 발언 인용구1"]
}}
```"""
    f_resp = _generate_with_retry(client, fact_prompt)
    fact_sheet = _extract_json_block(f_resp.text or "")

    # 1.5단계: press_photo 전용 1~9장 가변 @news100.society 스타일 작성
    if is_press:
        cards = max(1, min(9, int(cards)))
        sources_list = raw.get("sources", [])
        unique_outlets = []
        for s in sources_list:
            ol = _sanitize_outlet_label(s.get("outlet") or "")
            if ol:
                s["outlet"] = ol
                if ol not in unique_outlets:
                    unique_outlets.append(ol)
            else:
                s["outlet"] = "언론사"
        lead_outlet = unique_outlets[0] if unique_outlets else "언론사"
        other_cnt = max(0, len(unique_outlets) - 1)
        ref_line = f"참고: {lead_outlet} 외 {other_cnt}곳 보도" if other_cnt > 0 else f"참고: {lead_outlet} 보도"
        needed_photos = max(1, cards)
        manifest_path_str = str(raw.get("photo_manifest_path") or "").strip()
        if manifest_path_str:
            manifest_path = Path(manifest_path_str)
        elif (raw_sources_path.parent / "photo_manifest.json").exists():
            manifest_path = raw_sources_path.parent / "photo_manifest.json"
        else:
            manifest_path = SKILL_DIR / "work" / "photo_manifest.json"
        manifest = None
        main_protagonists: List[str] = []
        supporting_people: List[str] = []
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            main_protagonists = manifest.get("main_protagonists") or []
            supporting_people = manifest.get("supporting_people") or []
            raw_slots = manifest.get("approved") or []
            # 캡션 기반 이중 안전장치: 타인 이름이 캡션에 명시된 사진은 대본 배정에서 원천 제외
            # (단, 주인공 이름이 캡션에 있고 타인이 'OO 탄핵/소추/발의' 등 사건 수식어로만 언급된 경우는 이미 AI 비전·Anchor 검증을 통과했으므로 유지)
            if main_protagonists:
                def _caption_safe(p_obj: dict) -> bool:
                    cap_s = str(p_obj.get("caption") or "")
                    has_main = any(mp in cap_s for mp in main_protagonists)
                    for sp in supporting_people:
                        if sp and sp not in main_protagonists and sp in cap_s:
                            if has_main:
                                ev_pat = re.compile(
                                    rf"{re.escape(sp)}(?:\s+(?:전\s+|현\s+)?(?:대법원장|대법관|대통령|장관|대표|의원))?\s*"
                                    r"(?:탄핵|소추|발의|심판|파면|반대|규탄|사퇴|기소|수사|재판)"
                                )
                                if ev_pat.search(cap_s):
                                    continue
                            return False
                    return True
                photo_slots = [p for p in raw_slots if _caption_safe(p)]
            else:
                photo_slots = raw_slots
            cover_qualified = [
                p for p in photo_slots
                if p.get("cover_eligible", True)
                and not p.get("is_supporting_only", False)
                and p.get("can_fullbleed_4x5", True)
                and int(p.get("cover_score", 0)) >= 8
                and (
                    not main_protagonists
                    or p.get("is_institution_exterior", False)
                    or any(mp in str(p.get("caption") or "") for mp in main_protagonists)
                )
            ]
            if len(cover_qualified) == 0:
                cover_qualified = [
                    p for p in photo_slots
                    if not p.get("is_supporting_only", False)
                    and int(p.get("cover_score", 0)) >= 6
                ]
                if cover_qualified:
                    print(
                        "  [안내] 4:5 풀블리드(8점↑) 표지 사진이 없어 최고 점수 공식 보도사진("
                        f"{cover_qualified[0].get('photo_id', 'P01')}, score={cover_qualified[0].get('cover_score')})으로 표지를 구성합니다."
                    )
                else:
                    raise RuntimeError(
                        "[제작 중단] 진짜 주인공이 선명하게 나온 표지 자격(cover_eligible=true, cover_score >= 8, 1.8배 이하 확대) 보도사진이 0장입니다. "
                        "조연 단독 컷·고개 숙인 정수리·저해상도 캡처로는 표지를 제작할 수 없으므로, 주인공이 선명한 고화질 기사를 추가해 주세요."
                    )
            min_needed = 1
            if len(photo_slots) < min_needed:
                raise RuntimeError(
                    f"[제작 중단] 사진 감별사(photo_auditor)를 통과한 고유 사진이 {len(photo_slots)}장뿐입니다 (최소 {min_needed}장 필요). "
                    "불량·중복 카드를 억지로 만들지 않도록 제작을 중단합니다. 사진이 풍부한 기사를 추가해 주세요."
                )
        else:
            raw_press_photos = raw.get("press_photos") or []
            if raw_press_photos:
                photo_slots = _deduplicate_photo_items(raw_press_photos)[:max(1, needed_photos)]
            else:
                photo_slots = _select_press_photos_diverse(sources_list, needed=max(1, needed_photos))
            cover_qualified = photo_slots

        # [에디토리얼 모드 자동 분기: tribute / visual / briefing]
        raw_topic_str = str(raw.get("topic") or "")
        raw_exc_str = str(raw.get("source_excerpt") or "")[:500]
        if cards < 4 and cards != 1:
            cards = 4
        editorial_mode = str(raw.get("editorial_mode") or "").strip().lower()
        if editorial_mode not in ("tribute", "visual", "briefing"):
            if any(k in f"{raw_topic_str} {raw_exc_str}" for k in ("별세", "타계", "영면", "사망", "부고", "작고", "ㅅ망", "추모")):
                editorial_mode = "tribute"
            elif cat in ("entertainment", "culture", "variety") and any(
                k in f"{raw_topic_str} {raw_exc_str}" for k in ("착장", "화보", "코디", "패션", "스타일링", "산타걸", "공항패션", "드레스")
            ):
                editorial_mode = "visual"
            else:
                editorial_mode = "briefing"
        print(f"  [에디토리얼 모드] {editorial_mode.upper()}")

        if editorial_mode == "tribute":
            mode_instruction = (
                "\n[Tribute(추모/부고) 모드 전용 규칙 — 최우선 준수]\n"
                "- **총 6컷 이상 강제**: 표지(1) + 본문(최소 4컷: 2~5번) + 엔딩(1) = 총 6컷 이상 연대기 구성으로 작성하세요.\n"
                "- **표지-2번 컷 동어반복 금지**: 2번 컷에 표지 제목('향년 96세 별세' 등)을 그대로 반복하지 마세요! 2번 컷부터 바로 구체적 서사(2컷 배우 전성기·서부극 '황야의 무법자' → 3컷 감독 변신과 '용서받지 못한 자' → 4컷 아카데미 수상 업적 → 5컷 90대 말년 투혼과 마지막 작품)로 들어가세요.\n"
                "- **연대기(시간 순서) 엄수**: 본문 컷은 반드시 **시간 순서(데뷔/전성기 → 대표작/최고 영예·수상 → 말년 투혼/최근 행보 → 추모 엔딩)**대로 배치하세요. 90대 말년 활동 컷이 1990~2000년대 수상 컷보다 먼저 나오는 등 시간 순서가 뒤집히면 즉시 불합격 처리됩니다.\n"
                "- **5번 컷(마지막 본문) 건조한 부고 발표 금지**: '유족 측 대변인이 영면 소식을 전했다' 같은 스트레이트 문구를 절대 넣지 말고, 90세 '크라이 마초' 감독·주연 또는 94세 마지막 연출작 등 **고인의 말년 투혼과 작품 열정**을 담아 추모 엔딩의 여운을 극대화하세요.\n"
                "- **모든 본문 컷 고유명사·팩트 필수**: 모든 본문 컷(2~5번)에는 반드시 구체적 고유명사(작품명 '...', 연도, 수상 횟수 등 팩트)를 최소 1개 이상 포함하세요.\n"
                "- **사진-대본 짝짓기**: 아카데미 트로피 사진은 반드시 '아카데미 수상' 컷(4번 등)에 배정하고, 1번 표지에는 차분한 단독 포트레이트를 배정하세요.\n"
                "- 엔딩 슬라이드 headline, caption, pinned_comment 어디에도 '여러분은 어떻게 보시나요?', '의견은 댓글로 남겨주세요', '궁금해할 사람에게도 보내주고요' 같은 토론형·가벼운 문구를 **절대 금지**합니다.\n"
                "- 대신 반드시 **\"삼가 고인의 명복을 빕니다.\"**와 함께 고인의 대표작과 업적을 회고하는 정중한 추모 문구로 마무리하세요.\n"
            )
            caption_rule_text = (
                f"- **인스타그램 캡션 (`caption`, 추모 모드)**:\n"
                f"  (1) 별세 소식 2문장 → (2) 대표작·수상 등 핵심 업적 회고 2문장 → (3) \"삼가 고인의 명복을 빕니다.\" 및 고인을 기리는 정중한 추모 문구 → (4) `{ref_line}`"
            )
        elif editorial_mode == "visual":
            mode_instruction = (
                "\n[Visual(화보/트렌드) 모드 전용 규칙]\n"
                "- 패션·무대 착장·화보 기사입니다. 억지 평론이나 상투어 없이 의상 색상·소재·소품·스타일링 디테일과 구체적 반응 중심으로 간결하게 작성하세요.\n"
            )
            caption_rule_text = (
                f"- **인스타그램 캡션 (`caption`, 시사 매거진 편집장급 4단 기승전결 스토리텔링 — 최우선 준수)**:\n"
                f"  - `① ~: ~함` 같은 딱딱한 보고서식·개조식 나열과 설명 없는 전문 용어(예: '형사소송법 준용', '재적 과반' 등) 사용을 **절대 금지**합니다.\n"
                f"  - 기사 원문을 보지 않은 일반 독자도 맥락을 100% 이해할 수 있도록 자연스러운 문장의 **4단 기승전결**로 작성하세요(문단 간 빈 줄 `\\n\\n`):\n"
                f"    1) **[기 · 도입]** 지금 가장 뜨거운 핵심 사건을 한눈에 들어오는 1~2문장으로 제시\n"
                f"    2) **[승 · 배경/맥락]** 왜 이 일이 벌어졌는지, 왜 이례적이거나 중요한지 배경 설명\n"
                f"    3) **[전 · 핵심 쟁점 쉬운 풀이]** 찬반 논리나 핵심 수치·법리 쟁점을 고등학생도 단번에 이해할 수 있는 일상어로 풀어서 설명 (전문 용어가 나오면 반드시 바로 옆에서 쉽게 풀이)\n"
                f"    4) **[결 · 향후 일정 및 질문]** 앞으로 예정된 일정/전망을 짚어주고, 독자가 생각을 남기기 쉬운 구체적 질문으로 마무리\n"
                f"  - 마지막 줄 전후에 `의견은 댓글로 남겨주세요. 이 소식 궁금해할 사람에게도 보내주고요.` → `{ref_line}` 순서로 마무리하세요."
            )
        else:
            mode_instruction = (
                "\n[Briefing(이슈/속보) 모드 전용 규칙]\n"
                "- 정치·경제·사회·연예 일반 뉴스입니다. 확인된 팩트·수치·공식 입장을 시사 매거진 편집장 톤의 **기 → 승 → 전 → 결** 자연스러운 스토리텔링으로 풀어쓰세요.\n"
                "- 개조식(`① ~: ~함`) 나열과 설명 없는 법률/전문 용어 사용을 금지합니다.\n"
            )
            caption_rule_text = (
                f"- **인스타그램 캡션 (`caption`, 시사 매거진 편집장급 4단 기승전결 스토리텔링 — 최우선 준수)**:\n"
                f"  - `① ~: ~함` 같은 딱딱한 보고서식·개조식 나열과 설명 없는 전문 용어(예: '형사소송법 준용', '재적 과반' 등) 사용을 **절대 금지**합니다.\n"
                f"  - 기사 원문을 보지 않은 일반 독자도 맥락을 100% 이해할 수 있도록 자연스러운 문장의 **4단 기승전결**로 작성하세요(문단 간 빈 줄 `\\n\\n`):\n"
                f"    1) **[기 · 도입]** 지금 가장 뜨거운 핵심 사건을 한눈에 들어오는 1~2문장으로 제시\n"
                f"    2) **[승 · 배경/맥락]** 왜 이 일이 벌어졌는지, 왜 이례적이거나 중요한지 배경 설명\n"
                f"    3) **[전 · 핵심 쟁점 쉬운 풀이]** 찬반 논리나 핵심 수치·법리 쟁점을 고등학생도 단번에 이해할 수 있는 일상어로 풀어서 설명 (전문 용어가 나오면 반드시 바로 옆에서 쉽게 풀이)\n"
                f"    4) **[결 · 향후 일정 및 질문]** 앞으로 예정된 일정/전망을 짚어주고, 독자가 생각을 남기기 쉬운 구체적 질문으로 마무리\n"
                f"  - 마지막 줄 전후에 `의견은 댓글로 남겨주세요. 이 소식 궁금해할 사람에게도 보내주고요.` → `{ref_line}` 순서로 마무리하세요."
            )

        sb_plan = raw.get("storyboard_plan") or []
        sb_block = (
            f"\n[선기획 스토리보드 참고 (컷별 주제 일치 유지)]:\n{json.dumps(sb_plan, ensure_ascii=False, indent=2)}\n"
            if sb_plan else ""
        )

        # [다장 카드뉴스 본문 슬라이드 증발 방지]
        # --cards 1이 명시되지 않은 일반 카드뉴스는 최소 5장(표지1 + 본문3 + 엔딩1)을 보장
        unique_cnt = len(photo_slots)
        if cards != 1:
            if cards < 5:
                print(
                    f"[다장 복구] 일반 카드뉴스 최소 5장 보장을 위해 {cards}장 -> 5장으로 상향합니다."
                )
                cards = 5
            elif unique_cnt >= 1:
                max_cards_by_photos = max(5, min(7, unique_cnt + 1))
                if cards > max_cards_by_photos:
                    print(
                        f"[유연 분량 조정] 감별사 통과 고유 사진 {unique_cnt}장에 맞춰 "
                        f"카드 장수를 {cards}장 -> {max_cards_by_photos}장으로 조정합니다 (최소 5장 보장)."
                    )
                    cards = max_cards_by_photos

        photo_catalog = [
            {
                "photo_id": p.get("photo_id", f"P{i:02d}"),
                "outlet": p.get("outlet", lead_outlet),
                "cover_eligible": bool(p.get("cover_eligible", True)),
                "cover_score": int(p.get("cover_score", 5)),
                "evidence_score": int(p.get("evidence_score", 5)),
                "featured_people": p.get("featured_people", []),
                "has_main_protagonist": bool(p.get("has_main_protagonist", True)),
                "is_supporting_only": bool(p.get("is_supporting_only", False)),
                "can_fullbleed_4x5": bool(p.get("can_fullbleed_4x5", True)),
                "gaze_direction": p.get("gaze_direction", "front"),
                "identity_confidence": int(p.get("identity_confidence", 9)),
                "scene_desc": p.get("scene_desc", ""),
                "orientation": "landscape" if int(p.get("width", 0)) >= int(p.get("height", 0)) else "portrait",
            }
            for i, p in enumerate(photo_slots, 1)
        ]

        mandatory_facts = _extract_mandatory_facts(client, raw, fact_sheet)
        print(
            f"  [팩트 잠금] 원인: {mandatory_facts.get('cause_and_event', '')[:45]}... | "
            f"키워드 {len(mandatory_facts.get('required_keywords', []))}개 추출"
        )

        if cards == 1:
            if cover_type == "type_b":
                role_desc = (
                    f"- **1장 (index 1, 단독 1장 3단 미디어 헤드라인 카드 / type_b)**: `\"layout\": \"magazine_cover\"`, `\"cover_type\": \"type_b\"`, "
                    f"`\"badge\": \"{cat_ko}\"`, `\"is_ending\": false`. headline은 2줄이 아닌 **정확히 3줄(`\\n`으로 줄바꿈 2회)**로 작성하세요. "
                    f"**1번째 줄 명사 나열 절대 금지**: `'조희대 대법원장 탄핵소추안'`처럼 주어/명사만 놓고 끝나는 제목을 금지합니다. "
                    f"1번째 줄은 단독으로 읽어도 기사의 방향과 결론이 1초 만에 파악되도록 **강한 미디어 서술어/상태어**(`난항`, `표류`, `급제동`, `파국`, `돌파`, `반전`, `충돌`, `뒤집혀`, `급부상`, `철회 요구` 등)를 반드시 포함하세요. "
                    f"한 문장을 억지로 3줄로 자르지 말고 **독립된 3단 미디어 구조**로 작성하세요(각 줄 공백 포함 **15~17자**, 총 45~51자, 13자 미만 짧은 줄 금지): "
                    f"1줄(완결 훅 헤드라인: 핵심 주어 + 강한 서술어/상태어) · 2줄(구체적 근거·인물·발언) · 3줄(핵심 파장·쟁점·향후 전망). "
                    f"맥락 없는 숫자·추상어(`'쟁점 셋'`, `'151명 vs 76명 갈려'` 등)만 단독 배치 금지, 어색한 단어 축약 금지."
                )
                sample_slides_json = (
                    f'[{{"index": 1, "layout": "magazine_cover", "cover_type": "type_b", "visual_mode": "press_photo", "photo_id": "P01", "badge": "{cat_ko}", '
                    f'"headline": "조희대 탄핵 철회 요구 급부상\\n여당 곽상언 의원 취소 공개 촉구\\n전례·법 규정 없어 정족수 충돌", '
                    f'"highlight_phrase": "정족수 충돌", "is_ending": false}}]'
                )
            elif cover_type == "type_c":
                role_desc = (
                    f"- **1장 (index 1, 단독 1장 인용구/발언형 카드 / type_c)**: `\"layout\": \"magazine_cover\"`, `\"cover_type\": \"type_c\"`, "
                    f"`\"badge\": \"{cat_ko}\"`, `\"is_ending\": false`. "
                    f"headline에는 기사 속 가장 파급력 있는 **실제 직접 발언**을 **2~3줄(`\\n` 줄바꿈, 줄당 공백 포함 14~16자)**로 압축해 담고(따옴표 기호는 제외), "
                    f"`\"quote_speaker\"` 필드에 발언자 이름과 직함(예: `\"곽상언 더불어민주당 의원\"`)을 반드시 함께 작성하세요."
                )
                sample_slides_json = (
                    f'[{{"index": 1, "layout": "magazine_cover", "cover_type": "type_c", "visual_mode": "press_photo", "photo_id": "P01", "badge": "{cat_ko}", '
                    f'"headline": "조희대 대법원장 탄핵소추\\n지금이라도 취소해야 한다", "quote_speaker": "곽상언 더불어민주당 의원", "is_ending": false}}]'
                )
            elif cover_type == "type_d":
                role_desc = (
                    f"- **1장 (index 1, 단독 1장 속보/수치 배지형 카드 / type_d)**: `\"layout\": \"magazine_cover\"`, `\"cover_type\": \"type_d\"`, "
                    f"`\"badge\": \"{cat_ko}\"`, `\"is_ending\": false`. "
                    f"B타입과 동일한 독립된 3단 미디어 구조(1줄 완결 훅 헤드라인 · 2줄 근거/인물/발언 · 3줄 파장/쟁점, 줄당 15~17자, 총 45~51자)로 `headline`을 작성하고, "
                    f"좌상단 미니 배지용 `\"badge_text\"` 필드에 **`속보`, `단독`, `지지율 31.6%`, `금리 동결` 등 6자 이내 핵심 키워드/수치**를 함께 작성하세요."
                )
                sample_slides_json = (
                    f'[{{"index": 1, "layout": "magazine_cover", "cover_type": "type_d", "visual_mode": "press_photo", "photo_id": "P01", "badge": "{cat_ko}", '
                    f'"badge_text": "속보", "headline": "조희대 탄핵 철회 요구 급부상\\n여당 곽상언 의원 취소 공개 촉구\\n전례·법 규정 없어 정족수 충돌", '
                    f'"highlight_phrase": "정족수 충돌", "is_ending": false}}]'
                )
            else:
                role_desc = (
                    f"- **1장 (index 1, 단독 1장 뉴스 카드)**: `\"layout\": \"single_card\"`, `\"badge\": \"{cat_ko}\"`, "
                    f"`\"is_ending\": true`. headline 2줄(`\\n` 1회, 핵심 단어 1곳 `[[핵심단어]]` 강조), "
                    f"subtext는 핵심 요약 **2~3줄**(줄바꿈 포함 가능, 제3자 설명체 `-했습니다`)."
                )
                sample_slides_json = (
                    f'[{{"index": 1, "layout": "single_card", "visual_mode": "press_photo", "badge": "{cat_ko}", '
                    f'"headline": "첫 줄 제목\\n[[핵심단어]] 요약", "subtext": "핵심 사실을 2~3줄로 간결하게 요약했습니다.", "is_ending": true}}]'
                )
        else:
            n_mid = max(0, cards - 2)
            mid_desc = (
                f"- **2~{cards - 1}장 ({n_mid}장, 본문 보도사진 카드 — 기→승→전→결 서사 흐름 필수)**: `\"layout\": \"magazine_body\"`, `\"number\": \"01\"`~`\"{n_mid:02d}\"`, "
                f"`\"editorial_label\"`(예: `\"01 · ISSUE\"`, `\"02 · CRISIS\"`, `\"03 · CHEMISTRY\"`, `\"04 · POINT\"`), "
                f"단순 팩트 나열이 아니라 카드 간 흐름이 **기(도입 사건) → 승(배경/맥락) → 전(핵심 쟁점 쉬운 풀이) → 결(향후 일정/전망)**으로 자연스럽게 이어지게 작성하세요. "
                f"headline(18자 내외 뉴스 포인트 소제목) + subtext(**반드시 3줄 이내 완결, 공백 포함 65~75자 이내**, 구체적 팩트 + 쉬운 일상어 설명, `-했습니다`, 4줄째에 단어 1~2개만 남지 않도록 문장을 다듬어 3줄로 끝낼 것). "
                f"사진 묘사(옷·자세·표정·옆모습·응시 등)는 절대 금지합니다.\n"
                if n_mid > 0 else ""
            )
            if cover_type in ("type_b", "type_d"):
                cover_hl_rule = (
                    f"headline은 2줄이 아닌 **정확히 3줄(`\\n` 2회)**로 작성하세요. **1번째 줄 명사 나열 절대 금지** — "
                    f"강한 미디어 서술어/상태어(`난항`, `표류`, `급제동`, `파국`, `돌파`, `반전`, `충돌`, `급부상`, `철회 요구` 등)를 반드시 포함해 단독으로 결론이 1초 만에 읽히게 하세요. "
                    f"한 문장 억지 줄바꿈 금지, **독립된 3단 미디어 구조**(1줄 완결 훅 헤드라인 · 2줄 구체적 근거/인물/발언 · 3줄 핵심 파장/쟁점/향후 전망)로 각 줄 **공백 포함 15~17자(총 45~51자)**를 채우세요. "
                )
                sample_cov_hl = "조희대 탄핵 철회 요구 급부상\\n여당 곽상언 의원 취소 공개 촉구\\n전례·법 규정 없어 정족수 충돌"
            elif cover_type == "type_c":
                cover_hl_rule = (
                    f"headline은 기사 속 가장 파급력 있는 **실제 직접 발언**을 **2~3줄(`\\n` 줄바꿈, 줄당 공백 포함 14~16자)**로 압축해 담고(따옴표 기호는 제외), "
                    f"`\"quote_speaker\"` 필드에 발언자 이름과 직함을 반드시 함께 작성하세요. "
                )
                sample_cov_hl = "조희대 대법원장 탄핵소추\\n지금이라도 취소해야 한다"
            else:
                cover_hl_rule = (
                    f"headline은 **무조건 정확히 2줄(`\\n` 1회, 절대 3줄 금지!)**, "
                    f"**한 줄당 공백 포함 9~12자 이내(총 20~24자 이내)**의 강렬한 매거진 헤드라인으로만 작성하세요. "
                )
                sample_cov_hl = "곽상언 탄핵 취소 촉구\\n당 지도부에 공개 경고"
            role_desc = (
                f"- **1장 (index 1, 표지)**: `\"layout\": \"magazine_cover\"`, `\"cover_type\": \"{cover_type}\"`, `\"badge\": \"{cat_ko}\"`, "
                f"{cover_hl_rule}"
                f"반드시 `cover_score >= 8`인 `photo_id` 중 하나를 선택하세요.\n"
                f"{mid_desc}"
                f"- **{cards}장 (index {cards}, 엔딩)**: `\"layout\": \"magazine_ending\"`, `\"is_ending\": true` (표지 사진과 동일한 최고 `cover_score` 단일 컷을 실루엣 배경으로 사용)."
            )
            sample_list = [
                f'{{"index": 1, "layout": "magazine_cover", "cover_type": "{cover_type}", "visual_mode": "press_photo", "photo_id": "P01", "badge": "{cat_ko}", "headline": "{sample_cov_hl}"}}'
            ]
            for j in range(1, n_mid + 1):
                sample_list.append(
                    f'{{"index": {j + 1}, "layout": "magazine_body", "number": "{j:02d}", "visual_mode": "press_photo", "photo_id": "P{j+1:02d}", "headline": "사진 장면에 맞는 소제목", "subtext": "해당 사진의 인물과 장면에 정확히 일치하는 2~3줄 요약입니다."}}'
                )
            sample_list.append(
                f'{{"index": {cards}, "layout": "magazine_ending", "visual_mode": "press_photo", "photo_id": "P01", "headline": "새로운 소식", "is_ending": true}}'
            )
            sample_slides_json = "[\n    " + ",\n    ".join(sample_list) + "\n  ]"

        extra_warn = ""
        _prof = load_local_profile()
        _prof_brand = _prof.get("brand_label", "your_brand_name")
        _prof_handle = _prof.get("channel_handle", "@your_instagram_id")
        bible = {}
        for attempt in range(1, 4):
            press_prompt = f"""당신은 대한민국 1등 시사·엔터 매거진 `{_prof_handle}`의 수석 에디터입니다.
아래 `mandatory_facts`(필수 팩트)와 `fact_sheet`만을 재료로 **원문 문장을 베끼지 않고 완전히 새로운 제3자 설명체(`-했습니다`)**로 **정확히 {cards}장**짜리 카드뉴스를 작성하세요.
{extra_warn}

[카테고리]: {cat} ({cat_ko}) | [에디토리얼 모드]: {editorial_mode}
[관련 언론사 수]: {len(unique_outlets)}곳 ({', '.join(unique_outlets[:8])})
{mode_instruction}{sb_block}[필수 팩트 잠금 (mandatory_facts — 본문에 100% 반영 필수)]:
{json.dumps(mandatory_facts, ensure_ascii=False, indent=2)}
[검증 통과 보도사진 목록 (photo_manifest)]:
{json.dumps(photo_catalog, ensure_ascii=False, indent=2)}
[팩트 시트]: {json.dumps(fact_sheet, ensure_ascii=False)}

[프로 에디터 절대 원칙]
-1. **정통 취재 원칙 (News Hook Lock — 최우선 준수)**:
   - **원본 기사 제목(Headline) · 첫 2문단(Lead) 중심축 고정**: 기사를 요약할 때 반드시 **원본 기사의 제목과 리드문(첫 1~2문단)이 말하는 '오늘의 새로운 소식(단독·발표·논의·결정)'**을 1번째 줄 메인 헤드라인의 주제로 고정하세요.
   - 제목에 `[단독]`, `차기작`, `공식 발표` 같은 핵심 훅이 있다면 절대 놓치지 말고 1번째 줄에 최우선 반영하세요.
   - **'오늘의 새 소식' vs '과거 배경/전작 실적' 엄격 분리**: 본문 중간에 배경 설명으로 등장하는 과거 기록·전작 흥행 수치(예: 1693만, 1633억 등)·이미 알려진 사실이 메인 제목(1줄)이나 배지를 가로채지 못하게 막으세요. 과거 실적은 필요할 때만 2~3줄에 보조 맥락(예: `1693만 '왕사남' 이을 신작`)으로 짧게 곁들이세요.
   - **타입에 맞추려 기사 주제 왜곡 금지 & 타 매체 `[단독]` 배지 안전장치**: `type_d`를 쓰더라도 숫자에 집착해 과거 실적 배지(`흥행 1위` 등)를 억지로 만들지 마세요. 또한 타 매체 `[단독]` 기사를 인용할 때 우리 채널 배지에 `단독`을 그대로 달지 말고 `차기작`, `인터뷰`, `화제` 등 기사 성격에 맞는 키워드로 표기하세요.
   - **메타·껍데기 문장(Filler Line) 전면 금지**: B/D타입 2~3줄에 `"~인터뷰서 직접 밝혀"`, `"~기자회견서 밝힌 계획"`, `"~언론 통해 전해져"`, `"~관심이 쏠리고 있다"`, `"~이목이 집중된다"`처럼 새 팩트 없이 전달 형식이나 추상적 반응만 읊는 문장을 **절대 금지**합니다. 반드시 본문 속 **구체적인 내용(실제 발언 핵심, 구체적 조건·일정·수치, 배경·이유, 향후 파장)**으로만 채우세요.
0. **단일 주제 잠금 & 이질적 내용 폐기 & 유연한 분량 유지 (Single-Topic & No-Padding Rule)**:
   - 대본을 쓰기 전에 먼저 `[기사 제목]`({raw.get('topic', '')})을 기준으로 이번 콘텐츠의 **핵심 주제(주인공 인물, 작품명, 사건)**를 하나로 확정하세요.
   - 수집된 원문이나 팩트 시트에 핵심 주제와 무관한 다른 인물·다른 작품·다른 사건(관련 기사, 추천 글, 타인 인터뷰 등)이 포함되어 있더라도 **어느 슬라이드에도 절대 넣지 말고 과감히 버리세요.**
   - 모든 슬라이드는 반드시 하나의 핵심 주제와 배정된 사진 속 인물에 일치하는 내용으로만 작성하세요.
   - **분량 채우기용 억지 늘리기 금지**: 메인 기사 본문이 짧거나 구체적 팩트가 적을 경우, 슬라이드 장수를 억지로 채우기 위해 무관한 텍스트나 관련 기사 내용을 끌어오지 마세요. 내용이 적으면 실제 팩트가 완결되는 **3~4장(표지+본문+엔딩)** 등 짧고 깔끔하게 마무리하세요.
1. **사진 묘사(기계적 Alt-Text) 금지 & 사진 위주 게시글(네이트 판 등) 작성 규칙**:
   - `"어딘가를 응시하는 옆모습"`, `"고개를 숙여"`, `"턱에 괸 채"` 같은 기계적 Alt-Text 사진 묘사는 금지합니다.
   - **사진 위주 짧은 게시글(네이트 판·포토 기사 등) 규칙**: 원문 텍스트가 짧은 경우 억지로 그럴듯한 평론이나 추상적 문장을 지어내지 마세요. 대신 원문에 나온 구체적 팩트(무대명, 곡명, 니트·퍼·머리띠 등 팬 반응)나 **실제 사진(`scene_desc`) 속 구체적 의상·소품·스타일링 디테일**을 짚어주며 간결하게 작성하세요. 쓸 구체적 내용이 부족하면 문장을 길게 늘리지 말고 **핵심 1줄(20~45자)**로 깔끔하게 끝내세요.
2. **표지 '핵심 주어 + 핵심 사건' 필수 포함 & 카피 길이 압축 (Curiosity Gap -> Hook-Payoff)**:
   - **표지 필수 규칙**: 표지 제목에는 반드시 기사의 **핵심 고유명사(인물명, 그룹명, 브랜드명, 작품명 등)**와 **핵심 내용(무엇을 했는지)**이 명확히 들어가야 합니다. 커뮤니티 특유의 추상적 드립이나 감탄사(`"미녀의 축복이 끊이지 않는 순간"`, `"레전드 갱신"`)만으로 표지를 구성하는 것을 절대 금지합니다.
   - **표지 예시**: `"미녀의 축복이 끊이지 않는 순간"` (X) → `"르세라핌 산타걸 변신\n연말 무대 착장 화제"` (O)
   - **표지 제목 카피 압축 (타입별 엄격 분리)**: `type_a`는 **무조건 정확히 2줄(`\\n` 1회, 3줄 절대 금지!)**, 줄당 공백 포함 **9~12자(총 20~24자 이내)**로 압축하세요. B/D타입의 3줄 규칙(줄당 15~17자)은 오직 `type_b`, `type_d`일 때만 적용됩니다.
   - 1번 표지 제목에는 `"사실무근"`, `"부인"`, `"해프닝"` 같은 최종 결론 스포일러를 피하고, 2번 카드에서 핵심 원인·공식 입장을 즉시 회수하세요.
3. **필수 팩트 & 직접 인용구 100% 수록**:
   - `mandatory_facts`의 사건 원인(`cause_and_event`), 결정적 디테일(`key_detail_evidence`), 당사자 직접 인용구(`"..."`), 핵심 시점·수치를 본문(2~{cards-1}장)에 담으세요.
   - 모든 소제목은 텅 빈 미사여구가 아닌 **구체적 팩트·스타일링 포인트**로 뽑으세요. (예: `"빨간 니트와 퍼 디테일"`, `"루돌프 머리띠 포인트"`)
4. **속 빈 AI 상투어(클리셰) 전면 금지 & 방송 일시 1회 제한 & 인용구 발언자 잠금**:
   - 어느 기사에나 붙일 수 있는 추상적이고 텅 빈 상투어를 소제목과 본문에서 **전면 금지**합니다: *"시선을 사로잡는 매력"*, *"빛나는 존재감 증명"*, *"특색 있는 스타일"*, *"완성도 높은 무대"*, *"뜨거운 호응"*, *"앞으로의 행보가 기대됩니다"*, *"대세 아이돌의 면모 입증"*, *"독보적인 분위기/비주얼"*, *"매력을 발산"*, *"감탄을 자아내"*, *"고스란히 전달"* 등은 절대 사용하지 마세요.
   - **인용구 발언자 100% 팩트체크 & 가짜 인용구 금지**: 아래 `speaker_quotes`를 확인해 `발언자 + 대사`가 절대 뒤바뀌지 않게 작성하세요. 큰따옴표("...", “...”)는 **실제 인물·소속사·관계자의 직접 발언에만 사용**하며, 기자의 서술 문장(예: `"이세영은 스타랭킹 여자 랭킹 3위를 차지했다"며`)을 마치 당사자 발언처럼 큰따옴표로 묶는 가짜 인용구는 절대 금지합니다. (직접 발언이 없으면 큰따옴표 없이 담백한 서술체로 작성하세요.)
   - **방송 일시·발매일 안내 1회 제한**: 방송 일시·채널/발매일 안내는 여러 카드에 반복하지 말고 **마지막 본문 카드({cards-1}번)에 딱 1번만** 넣으세요.
   - 표지 주제와 흐름이 동떨어진 과거 사생활·결혼 TMI 등으로 억지 장수를 채우지 마세요.
5. **1사진 1사용 & 진짜 주인공 잠금 & 매거진 3종 비주얼 리듬**:
   - 이 기사의 진짜 주인공(`main_protagonists`): {main_protagonists or ['기사 핵심 인물']} | 게스트/조연(`supporting_people`): {supporting_people or ['없음']}
   - **1번 표지·마지막 엔딩 절대 규칙**: 반드시 `is_supporting_only: false`이고 `cover_eligible: true` (`cover_score >= 8`, `can_fullbleed_4x5: true`)인 **진짜 주인공** 사진만 배정하세요. 게스트/조연 단독 사진은 표지·엔딩 사용 절대 금지입니다.
   - **조연 비중 제한 & 마지막 본문 규칙**: `is_supporting_only: true`인 게스트/조연 중심 사진은 전체 카드뉴스에서 **최대 1장(많아도 2장 이하)**으로 제한하며, **마지막 본문 카드({cards-1}번)는 절대 조연 단독 클로즈업으로 끝내지 말고 주인공 또는 전체 현장 컷으로 마무리**하세요.
   - 각 슬라이드(1~{cards-1}장)에는 서로 다른 미사용 `photo_id`만 배정하세요.
   - `featured_people`을 확인하여 특정 인물이 중심인 카드(예: 김광규, 장한나)에는 반드시 그 인물이 등장하는 `photo_id`를 매칭하세요.
   - `can_fullbleed_4x5: false`인 가로 16:9 스틸컷은 단독 4:5 풀블리드로 억지 확대하지 말고, 반드시 `"layout_mode": "split_v"`(상하 2단 시네마 컷) + `"photo_ids": ["P0X", "P0Y"]`로 2장을 조합해 선명하게 배치하세요. (`split_v` 아래 칸에는 하단 글씨가 얼굴을 가리지 않는 미디엄/와이드 컷만 배치하세요.)
   - 각 본문 카드에는 `"editorial_label"` (예: `"01 · ISSUE"`, `"02 · CRISIS"`, `"03 · CHEMISTRY"`, `"04 · POINT"`)을 반드시 포함하세요.

[필수 {cards}장 구성 규칙]
{role_desc}
{caption_rule_text}
- `hashtags`: 관련 해시태그 6~8개 (순수 단어 배열).
- `highlight_phrase` (B타입·D타입 선택 필수): 2~3번째 줄에서 독자 시선을 가장 강하게 끄는 핵심 숫자/충격 키워드 **딱 1곳(2~6자 이내, 예: `"31.6%"`, `"정족수 충돌"`, `"생중계 확정"`)**.
- **`pinned_comment` 및 캡션 마지막 질문 (A vs B 댓글 폭발 고정댓글 엔진)**:
  - `"여러분은 어떻게 보시나요?"`, `"어떻게 생각하시나요?"` 같은 뻔한 질문을 **절대 금지**합니다.
  - 기사 쟁점을 바탕으로 의견이 5:5로 갈리는 **A vs B 투표형 질문**으로 작성하세요:
    `[핵심 쟁점 한 줄 질문]\\n👍 찬성/입장A (짧은 이유)\\n👎 반대/입장B (짧은 이유)\\n여러분은 어느 쪽인가요? 댓글로 남겨주세요!`
  - 찬반 대립이 없는 단순 정보·축하성 기사(우승, 신작 발표 등)는 독자 경험/취향을 묻는 선택형(`1번 vs 2번`) 질문으로 자연스럽게 전환하세요.
- `slug`: 소문자 영문+숫자+하이픈(`a-z0-9-`).
- 광고·협찬·공동구매 문구 절대 금지, 민감어는 초성 순화(`사망→ㅅ망`, `폭행→ㅍ행` 등).

아래 JSON만 출력하세요:
```json
{{
  "date": "{raw.get('date', datetime.date.today().strftime('%Y%m%d'))}",
  "category": "{cat}",
  "slug": "english-short-slug",
  "title": "카드뉴스 대표 제목",
  "caption": "[기·도입] 핵심 사건을 한눈에 들어오는 1~2문장\\n\\n[승·배경] 왜 이 일이 벌어졌고 왜 중요한지 쉬운 맥락 설명\\n\\n[전·핵심 쟁점] 찬반 논리와 수치·법리를 일상어로 쉽게 풀이(전문 용어는 바로 옆에서 설명)\\n\\n[결·일정 및 질문] 향후 일정/전망과 독자가 답하기 쉬운 구체적 질문?\\n\\n의견은 댓글로 남겨주세요. 이 소식 궁금해할 사람에게도 보내주고요.\\n\\n{ref_line}",
  "pinned_comment": "[핵심 쟁점 한 줄 질문]\\n👍 찬성/입장A (짧은 이유)\\n👎 반대/입장B (짧은 이유)\\n여러분은 어느 쪽인가요? 댓글로 남겨주세요!",
  "hashtags": ["태그1", "태그2", "태그3", "태그4", "태그5", "태그6"],
  "render": {{
    "style_preset": "editorial_split",
    "photo_mode": "press_photo",
    "show_page_badge": false,
    "bottom_scrim": true,
    "output_root": "E:\\\\인스타 카드뉴스\\\\완성본",
    "brand_label": "{_prof_brand}",
    "channel_handle": "{_prof_handle}",
    "footer_source_label": "보도사진"
  }},
  "slides": {sample_slides_json}
}}
```"""
            w_resp = _generate_with_retry(client, press_prompt)
            bible = _extract_json_block(w_resp.text or "")
            bible["photo_mode"] = "press_photo"
            bible["_source_title"] = raw.get("topic", "")
            bible["sources"] = sources_list
            bible["source_excerpt"] = raw.get("source_excerpt", "")
            bible["fact_sheet"] = fact_sheet
            bible["mandatory_facts"] = mandatory_facts
            bible["slug"] = _make_slug(bible.get("slug", ""))

            # 필수 캡션 문구 강제 보장
            cap = (bible.get("caption") or "").strip()
            cta_line = "의견은 댓글로 남겨주세요. 이 소식 궁금해할 사람에게도 보내주고요."
            if cta_line not in cap:
                cap = f"{cap}\n\n{cta_line}".strip()
            if "참고:" not in cap:
                cap = f"{cap}\n\n{ref_line}".strip()
            bible["caption"] = cap

            render_cfg = bible.setdefault("render", {})
            render_cfg["photo_mode"] = "press_photo"
            render_cfg["footer_source_label"] = "보도사진"
            if main_protagonists:
                bible["_subject_candidates"] = list(main_protagonists)
            bible["editorial_mode"] = editorial_mode
            if editorial_mode == "tribute":
                # 추모 모드: 토론형·가벼운 댓글 유도 문구 강제 제거 및 정중 추모 문구 보정
                cap_str = str(bible.get("caption") or "")
                for bad_q in (
                    "이번 소식에 대해 어떻게 생각하시나요?",
                    "여러분은 어떻게 생각하시나요?",
                    "여러분은 어떻게 보시나요?",
                    "의견은 댓글로 남겨주세요.",
                    "이 소식 궁금해할 사람에게도 보내주고요.",
                ):
                    cap_str = cap_str.replace(bad_q, "")
                cap_str = re.sub(r"\n{3,}", "\n\n", cap_str).strip()
                if "명복을 빕니다" not in cap_str:
                    cap_str = f"{cap_str}\n\n삼가 고인의 명복을 빕니다."
                bible["caption"] = cap_str
                pc_str = str(bible.get("pinned_comment") or "")
                if any(k in pc_str for k in ("어떻게", "의견", "댓글", "보시나요", "생각하시나요")) or not pc_str:
                    bible["pinned_comment"] = "스크린과 연출로 시대를 빛낸 거장의 발자취를 기억하며, 삼가 고인의 명복을 빕니다."
                if bible.get("slides"):
                    last_sl = bible["slides"][-1]
                    last_sl["headline"] = "삼가 고인의 명복을 빕니다"
            _enforce_magazine_structure(bible, cards=cards, cover_type=cover_type)
            if cover_type == "type_c":
                cover_type = enforce_quote_speaker_photo(bible, photo_slots, lead_outlet=lead_outlet)
            slides = bible["slides"]
            tot = len(slides)
            photo_by_id = {p.get("photo_id", f"P{i:02d}"): p for i, p in enumerate(photo_slots, 1)}
            # 표지 사진은 트로피·수상 소품 컷보다 정면·반측면 중앙 구도(x축 35~65%) 단독 포트레이트를 우선 선택
            def _cover_face_rank(ph_item: dict) -> tuple:
                lp_s = str(ph_item.get("local_photo_path") or "")
                has_face = 0
                is_centered = 0
                if lp_s and Path(lp_s).exists():
                    try:
                        import face_guard
                        from PIL import Image as _PILImage
                        with _PILImage.open(lp_s) as _im:
                            _faces = face_guard.detect_faces(_im)
                            if _faces:
                                has_face = 1
                                _, _ok_c = face_guard.check_face_safe_crop(_im)
                                is_centered = 1 if _ok_c else 0
                    except Exception:
                        pass
                is_front = 1 if str(ph_item.get("gaze_direction") or "").lower() == "front" else 0
                return (
                    is_centered,
                    has_face,
                    is_front,
                    int(ph_item.get("cover_score") or 0),
                )

            non_trophy_covers = [
                p for p in cover_qualified
                if not any(tk in str(p.get("scene_desc") or "") for tk in ("트로피", "오스카", "수상"))
            ]
            _cover_pool = non_trophy_covers if non_trophy_covers else (cover_qualified if cover_qualified else photo_slots)
            best_cover_ph = sorted(_cover_pool, key=_cover_face_rank, reverse=True)[0] if _cover_pool else None
            if best_cover_ph:
                bible["ending_bg_path"] = best_cover_ph["local_photo_path"]
                bible["best_cover_photo_id"] = best_cover_ph.get("photo_id", "P01")

            def _apply_photo(sl_dict: dict, ph_dict: dict) -> None:
                outlet = _sanitize_outlet_label(ph_dict.get("outlet") or "") or lead_outlet
                sl_dict["visual_mode"] = "press_photo"
                sl_dict["photo_id"] = ph_dict.get("photo_id", "")
                sl_dict["scene_desc"] = ph_dict.get("scene_desc", "")
                sl_dict["cover_score"] = int(ph_dict.get("cover_score", 0))
                sl_dict["image_path"] = ph_dict["local_photo_path"]
                sl_dict["photo_outlet"] = outlet
                sl_dict["photo_credit"] = f"사진 {outlet}"
                sl_dict["photo_url"] = ph_dict.get("image_url", "")
                sl_dict["photo_source_url"] = ph_dict.get("url", "")
                sl_dict["original_filename"] = ph_dict.get("original_filename", "")
                sl_dict["image_license"] = f"Press photo editorial use — credit: {outlet}"

            def _find_dual_cover_pair() -> tuple:
                """핵심 인물이 2명인 기사에서 각 인물의 단독 공식 사진 1장씩(좌우 2분할용) 선택."""
                if len(main_protagonists) < 2:
                    return (None, None)
                def _pick_for(name: str, exclude_id: str = ""):
                    cands = []
                    for ph in photo_slots:
                        pid = str(ph.get("photo_id") or "")
                        if pid and pid == exclude_id:
                            continue
                        fp = [str(x) for x in (ph.get("featured_people") or [])]
                        cap_s = f"{ph.get('caption', '')} {ph.get('scene_desc', '')}"
                        if any(name in x for x in fp) or (name in cap_s):
                            # 단독 컷 & 초근접 아닌 세로/상반신 split_h 적합 사진 우선
                            solo_bonus = 1 if len(fp) == 1 else 0
                            not_closeup = 1 if not ph.get("split_h_closeup_blocked", False) else 0
                            sh_ok = 1 if ph.get("can_split_h", False) else 0
                            sc = int(ph.get("cover_score", 0))
                            cands.append(((not_closeup, sh_ok, solo_bonus, sc), ph))
                    if not cands:
                        return None
                    cands.sort(key=lambda t: t[0], reverse=True)
                    return cands[0][1]
                p1 = _pick_for(main_protagonists[0])
                p2 = _pick_for(main_protagonists[1], exclude_id=str(p1.get("photo_id", "")) if p1 else "")
                if p1 and p2:
                    return (p1, p2)
                return (None, None)

            def _apply_dual_split_cover(sl_dict: dict, p1: dict, p2: dict) -> None:
                o1 = _sanitize_outlet_label(p1.get("outlet") or "") or lead_outlet
                o2 = _sanitize_outlet_label(p2.get("outlet") or "") or lead_outlet
                _apply_photo(sl_dict, p1)
                sl_dict["layout_mode"] = "split_h"
                sl_dict["split_mode"] = "lr"
                sl_dict["photo_id"] = f"{p1['photo_id']}+{p2['photo_id']}"
                sl_dict["photo_ids"] = [p1["photo_id"], p2["photo_id"]]
                sl_dict["image_paths"] = [p1["local_photo_path"], p2["local_photo_path"]]
                sl_dict.pop("image_path", None)
                sl_dict["photo_outlet"] = f"{o1}·{o2}" if o1 != o2 else o1
                sl_dict["photo_credit"] = f"사진 {o1}·{o2}" if o1 != o2 else f"사진 {o1}"
                sl_dict["scene_desc"] = f"{p1.get('scene_desc', '')} | {p2.get('scene_desc', '')}"
                sl_dict["cover_score"] = max(int(p1.get("cover_score", 0)), int(p2.get("cover_score", 0)))

            used_photo_ids = set()
            non_sup_cnt = sum(1 for p in photo_slots if not p.get("is_supporting_only", False))
            max_sup_only = 1 if non_sup_cnt >= 3 else 2
            sup_only_used = 0
            dual_p1, dual_p2 = _find_dual_cover_pair()
            for idx_0, sl in enumerate(slides):
                sl["index"] = idx_0 + 1
                is_last = (idx_0 == tot - 1)
                if tot == 1:
                    sl["layout"] = "magazine_cover"
                    sl["is_ending"] = True
                    if dual_p1 and dual_p2:
                        _apply_dual_split_cover(sl, dual_p1, dual_p2)
                        used_photo_ids.add(dual_p1["photo_id"])
                        used_photo_ids.add(dual_p2["photo_id"])
                        print(f"  [2인 표지 좌우 분할] {main_protagonists[0]}({dual_p1['photo_id']}) | {main_protagonists[1]}({dual_p2['photo_id']})")
                    elif best_cover_ph:
                        _apply_photo(sl, best_cover_ph)
                        used_photo_ids.add(sl["photo_id"])
                    else:
                        sl["visual_mode"] = "typo_data_card"
                elif is_last:
                    # 엔딩 카드는 cover_score 최고점 깨끗한 단일 컷의 45% 반투명 실루엣을 배경으로 사용
                    sl["layout"] = "magazine_ending"
                    sl["is_ending"] = True
                    if best_cover_ph:
                        _apply_photo(sl, best_cover_ph)
                    else:
                        sl["visual_mode"] = "typo_data_card"
                else:
                    if idx_0 == 0:
                        sl["layout"] = "magazine_cover"
                        sl.setdefault("badge", cat_ko)
                        if dual_p1 and dual_p2:
                            sl["is_ending"] = False
                            _apply_dual_split_cover(sl, dual_p1, dual_p2)
                            used_photo_ids.add(dual_p1["photo_id"])
                            used_photo_ids.add(dual_p2["photo_id"])
                            print(f"  [2인 표지 좌우 분할] {main_protagonists[0]}({dual_p1['photo_id']}) | {main_protagonists[1]}({dual_p2['photo_id']})")
                            continue
                        req_pid = str(sl.get("photo_id") or "").strip()
                        chosen = photo_by_id.get(req_pid)
                        if (
                            not chosen
                            or not chosen.get("cover_eligible", True)
                            or chosen.get("is_supporting_only", False)
                            or not chosen.get("can_fullbleed_4x5", True)
                            or int(chosen.get("cover_score", 0)) < 8
                            or req_pid in used_photo_ids
                        ):
                            chosen = best_cover_ph
                        sl["is_ending"] = False
                        if chosen:
                            _apply_photo(sl, chosen)
                            used_photo_ids.add(sl["photo_id"])
                        else:
                            sl["visual_mode"] = "typo_data_card"
                    else:
                        sl["layout"] = "magazine_body"
                        sl["number"] = f"{idx_0:02d}"
                        sl["is_ending"] = False
                        if not sl.get("editorial_label"):
                            sl["editorial_label"] = f"{idx_0:02d} · STORY"
                        remaining_photos = sum(
                            1 for p in photo_slots
                            if p.get("photo_id", "") not in used_photo_ids
                            and not (p.get("is_supporting_only") and sup_only_used >= max_sup_only)
                        )
                        remaining_body_slides = max(1, (cards - 1) - idx_0)
                        can_use_split = remaining_photos > remaining_body_slides

                        req_pids = sl.get("photo_ids") if isinstance(sl.get("photo_ids"), list) else []
                        valid_pair = []
                        if can_use_split:
                            for rp in req_pids:
                                rp_s = str(rp).strip()
                                cand = photo_by_id.get(rp_s)
                                if not cand or rp_s in used_photo_ids or rp_s in [v.get("photo_id") for v in valid_pair]:
                                    continue
                                if cand.get("is_supporting_only") and sup_only_used >= max_sup_only:
                                    continue
                                valid_pair.append(cand)
                        if len(valid_pair) >= 2:
                            p1, p2 = valid_pair[0], valid_pair[1]
                            # 좌우 2분할(split_h) 안쪽 시선 법칙(Inward Gaze Rule): 왼쪽=right/front, 오른쪽=left/front (좌우 반전 금지, 위치만 스왑)
                            lm_norm = str(sl.get("layout_mode") or sl.get("split_mode") or "").lower()
                            if lm_norm in ("split_h", "lr", "vertical", "left_right"):
                                g1 = str(p1.get("gaze_direction") or "front").lower()
                                g2 = str(p2.get("gaze_direction") or "front").lower()
                                if (g1 == "left" or g2 == "right") and (g2 in ("right", "front") and g1 in ("left", "front")):
                                    p1, p2 = p2, p1
                            _apply_photo(sl, p1)
                            sl["photo_id"] = f"{p1['photo_id']}+{p2['photo_id']}"
                            sl["image_paths"] = [p1["local_photo_path"], p2["local_photo_path"]]
                            sl.pop("image_path", None)
                            o1 = p1.get("outlet") or lead_outlet
                            o2 = p2.get("outlet") or lead_outlet
                            sl["photo_outlet"] = f"{o1}·{o2}" if o1 != o2 else o1
                            sl["photo_credit"] = f"사진 {o1}·{o2}" if o1 != o2 else f"사진 {o1}"
                            used_photo_ids.add(p1["photo_id"])
                            used_photo_ids.add(p2["photo_id"])
                            if p1.get("is_supporting_only"):
                                sup_only_used += 1
                            if p2.get("is_supporting_only"):
                                sup_only_used += 1
                        else:
                            req_pid = str(sl.get("photo_id") or "").strip()
                            chosen = photo_by_id.get(req_pid)
                            if (
                                not chosen
                                or chosen.get("photo_id", "") in used_photo_ids
                                or (chosen.get("is_supporting_only") and sup_only_used >= max_sup_only)
                            ):
                                chosen = next(
                                    (
                                        p for p in photo_slots
                                        if p.get("photo_id", "") not in used_photo_ids
                                        and not (p.get("is_supporting_only") and sup_only_used >= max_sup_only)
                                    ),
                                    None,
                                )
                            if chosen and can_use_split and not chosen.get("can_fullbleed_4x5", True):
                                # 여유 사진이 충분할 때만 1.8x 초과 확대가 필요한 가로 컷을 다른 미사용 가로 컷과 split_v로 페어링
                                partner = next(
                                    (
                                        p for p in photo_slots
                                        if p.get("photo_id", "") not in used_photo_ids
                                        and p.get("photo_id", "") != chosen.get("photo_id", "")
                                        and not (p.get("is_supporting_only") and sup_only_used >= max_sup_only)
                                    ),
                                    None,
                                )
                                if partner:
                                    _apply_photo(sl, chosen)
                                    sl["layout_mode"] = "split_v"
                                    sl["split_mode"] = "split_v"
                                    sl["photo_id"] = f"{chosen['photo_id']}+{partner['photo_id']}"
                                    sl["photo_ids"] = [chosen["photo_id"], partner["photo_id"]]
                                    sl["image_paths"] = [chosen["local_photo_path"], partner["local_photo_path"]]
                                    sl.pop("image_path", None)
                                    o1 = chosen.get("outlet") or lead_outlet
                                    o2 = partner.get("outlet") or lead_outlet
                                    sl["photo_outlet"] = f"{o1}·{o2}" if o1 != o2 else o1
                                    sl["photo_credit"] = f"사진 {o1}·{o2}" if o1 != o2 else f"사진 {o1}"
                                    used_photo_ids.add(chosen["photo_id"])
                                    used_photo_ids.add(partner["photo_id"])
                                    if chosen.get("is_supporting_only"):
                                        sup_only_used += 1
                                    if partner.get("is_supporting_only"):
                                        sup_only_used += 1
                                    continue
                            if chosen:
                                _apply_photo(sl, chosen)
                                used_photo_ids.add(sl["photo_id"])
                                if chosen.get("is_supporting_only"):
                                    sup_only_used += 1
                            else:
                                # 동일 사진 재사용(bg_reused 돌려막기) 절대 금지
                                sl["visual_mode"] = "typo_data_card"

            # press_photo 모드에서 사진이 없는 빈 단색 본문 카드(typo_data_card) 자동 제거 및 총 장수 조정
            filtered_slides = []
            for sl in bible.get("slides", []):
                is_end = bool(sl.get("is_ending")) or sl.get("layout") == "magazine_ending"
                if not is_end and (sl.get("visual_mode") == "typo_data_card" or (not sl.get("image_path") and not sl.get("image_paths"))):
                    continue
                filtered_slides.append(sl)
            if len(filtered_slides) != len(bible.get("slides", [])):
                body_num = 1
                for new_idx, sl in enumerate(filtered_slides, 1):
                    sl["index"] = new_idx
                    if sl.get("layout") == "magazine_body":
                        sl["number"] = f"{body_num:02d}"
                        lbl = str(sl.get("editorial_label") or "")
                        if "·" in lbl:
                            sl["editorial_label"] = f"{body_num:02d} · {lbl.split('·', 1)[1].strip()}"
                        body_num += 1
                bible["slides"] = filtered_slides
                cards = len(filtered_slides)

            # press_photo 모드도 최종적으로 단일 기본 테마(magazine_fullbleed) + 표지/본문/엔딩 구조 강제
            if main_protagonists:
                bible["_subject_candidates"] = list(main_protagonists)
            bible["editorial_mode"] = editorial_mode
            if editorial_mode == "tribute":
                # 추모 모드: 토론형·가벼운 댓글 유도 문구 강제 제거 및 정중 추모 문구 보정
                cap_str = str(bible.get("caption") or "")
                for bad_q in (
                    "이번 소식에 대해 어떻게 생각하시나요?",
                    "여러분은 어떻게 생각하시나요?",
                    "여러분은 어떻게 보시나요?",
                    "의견은 댓글로 남겨주세요.",
                    "이 소식 궁금해할 사람에게도 보내주고요.",
                ):
                    cap_str = cap_str.replace(bad_q, "")
                cap_str = re.sub(r"\n{3,}", "\n\n", cap_str).strip()
                if "명복을 빕니다" not in cap_str:
                    cap_str = f"{cap_str}\n\n삼가 고인의 명복을 빕니다."
                bible["caption"] = cap_str
                pc_str = str(bible.get("pinned_comment") or "")
                if any(k in pc_str for k in ("어떻게", "의견", "댓글", "보시나요", "생각하시나요")) or not pc_str:
                    bible["pinned_comment"] = "스크린과 연출로 시대를 빛낸 거장의 발자취를 기억하며, 삼가 고인의 명복을 빕니다."
                if bible.get("slides"):
                    last_sl = bible["slides"][-1]
                    last_sl["headline"] = "삼가 고인의 명복을 빕니다"
            _enforce_magazine_structure(bible, cards=cards, cover_type=cover_type)

            # 민감어 초성 검열
            bible = _censor_recursive(bible)
            allowed_themes = {"dark", "navy", "warm_paper", "crimson_accent"}
            for sl in bible.get("slides", []):
                if sl.get("theme") not in allowed_themes:
                    sl["theme"] = "dark"

            ov = _overlap_pct(bible["source_excerpt"], bible)
            ed_issues = audit_editorial_quality(bible)
            print(f"  [press_photo 재집필 {attempt}차] 원문 5-gram 일치율: {ov:.1f}% | 편집 검수 이슈: {len(ed_issues)}건")
            if ov <= 20.0 and not ed_issues:
                break
            warns = []
            if ov > 20.0:
                warns.append(f"원문 5-gram 일치율이 {ov:.1f}%였습니다. 완전히 다른 어휘로 새로 쓰세요.")
            if ed_issues:
                warns.append("편집국장 검수 실패 사유를 반드시 해결하세요: " + " / ".join(ed_issues))
            extra_warn = "주의:\n- " + "\n- ".join(warns)
        return bible

    # 2단계: 백지 재집필 (최대 2회 — 5-gram 일치율 20% 초과 시 자동 재작성)
    extra_warn = ""
    bible = {}

    for attempt in range(1, 3):
        if is_split:
            write_prompt = f"""당신은 인스타그램 매거진형 상하 분할(editorial_split) 뉴스 카드뉴스 수석 편집자입니다.
아래 `fact_sheet`만을 재료로 원문 문장을 베끼지 않고 **백지에서 완전히 새로운 표현**으로 정확히 {cards}장짜리 카드뉴스를 작성하세요.
{extra_warn}

[카테고리]: {cat} ({cat_ko})
[문체 규칙]: {tone}
[팩트 시트]: {json.dumps(fact_sheet, ensure_ascii=False)}
[출처 목록]: {json.dumps(raw.get("sources", []), ensure_ascii=False)}

[editorial_split {cards}장 구성 규칙]
- 1장 (index 1): `"layout": "cover_box_highlight"`, `"visual_mode": "ai_editorial"`, `"badge": "{cat_ko}"`, headline에 핵심 단어 1곳을 `[[핵심단어]]` 주황 박스 강조 (줄바꿈 `\n` 1회 포함), subtext 1줄.
- 2장 ~ {cards - 2}장 ({n_numbered}장): `"layout": "split_numbered"`, `"number": "01"`~`"{n_numbered:02d}"`, `"visual_mode": "ai_editorial"`, headline 2~3줄 요약 (필요시 `{{단어}}` 골드 강조 1곳).
- {cards - 1}장: `"layout": "issue_vertical_bar"`, `"visual_mode": "typo_data_card"`, `"kicker": "쟁점"`, headline 1~2줄 질문형 소제목, subtext 4~6줄 깊이 있는 쟁점 정리.
- {cards}장: `"layout": "reaction_boxes"`, `"visual_mode": "typo_data_card"`, `"kicker": "여론 반응"`, `"headline": "주요 반응은"`, `"reactions": ["시각1", "시각2", "시각3", "시각4"]`, `"is_ending": true`.

[필수 디자인·안전 규칙]
1. `ai_editorial` 카드의 `ai_prompt`(영어)에는 **절대 실존 인물(정치인/연예인/선수) 이름이나 portrait, face, celebrity, person을 넣지 말고**, 사건을 상징하는 개념적 3D/에디토리얼 일러스트만 묘사하세요.
2. `render.style_preset`은 `"editorial_split"`, `render.show_page_badge`는 반드시 `false`로 두세요.
3. slug는 소문자 영문+숫자+하이픈(`a-z0-9-`)으로 작성하세요.

아래 JSON만 출력하세요:
```json
{{
  "date": "{raw.get('date', datetime.date.today().strftime('%Y%m%d'))}",
  "category": "{cat}",
  "slug": "english-short-slug",
  "title": "카드뉴스 대표 제목",
  "caption": "인스타 본문 캡션",
  "pinned_comment": "고정 댓글 문구",
  "hashtags": ["태그1", "태그2", "태그3", "태그4", "태그5"],
  "render": {{
    "style_preset": "editorial_split",
    "show_page_badge": false,
    "bottom_scrim": true,
    "output_root": "E:\\\\인스타 카드뉴스\\\\완성본",
    "brand_label": "{_prof_brand}",
    "channel_handle": "{_prof_handle}",
    "footer_source_label": "그래픽 AI 재구성"
  }},
  "slides": [
    {{
      "index": 1,
      "layout": "cover_box_highlight",
      "visual_mode": "ai_editorial",
      "badge": "{cat_ko}",
      "headline": "첫 줄 제목\\n[[핵심단어]] 요약",
      "subtext": "부제 한 줄",
      "ai_prompt": "conceptual minimalist 3D editorial illustration, warm dark espresso and amber palette, no text, no people"
    }}
  ]
}}
```"""
        else:
            write_prompt = f"""당신은 인스타그램 뉴스 카드뉴스 수석 편집자입니다.
아래 `fact_sheet`만을 재료로 원문 문장을 베끼지 않고 **백지에서 완전히 새로운 표현**으로 {cards}장짜리 카드뉴스를 작성하세요.
{extra_warn}

[카테고리]: {cat}
[문체 규칙]: {tone}
[팩트 시트]: {json.dumps(fact_sheet, ensure_ascii=False)}
[출처 목록]: {json.dumps(raw.get("sources", []), ensure_ascii=False)}

[필수 디자인·안전 규칙]
1. 강조는 `{{단어}}`(골드), `{{r:단어}}`(레드), `{{b:단어}}`(블루) 중괄호만 사용하세요.
2. `visual_mode`는 `ai_editorial` 또는 `typo_data_card`만 사용하세요. (경제/스포츠는 `typo_data_card` 적극 활용)
3. `ai_editorial` 카드의 `ai_prompt`(영어 `prompt_en`)에는 **절대 실존 인물(정치인/연예인/선수) 이름이나 portrait, face, celebrity, person을 넣지 말고**, 사건을 상징하는 개념적 3D/에디토리얼 일러스트만 묘사하세요.
4. `render.show_page_badge`는 반드시 `false`로 두세요.
5. 마지막 {cards}번째 카드는 `"is_ending": true`로 설정하세요.
6. slug는 소문자 영문+숫자+하이픈(`a-z0-9-`)으로 작성하세요.

아래 JSON만 출력하세요:
```json
{{
  "date": "{raw.get('date', datetime.date.today().strftime('%Y%m%d'))}",
  "category": "{cat}",
  "slug": "english-short-slug",
  "title": "카드뉴스 대표 제목",
  "caption": "인스타 본문 캡션",
  "pinned_comment": "고정 댓글 문구",
  "hashtags": ["태그1", "태그2", "태그3", "태그4", "태그5"],
  "render": {{
    "show_page_badge": false,
    "bottom_scrim": true,
    "output_root": "E:\\\\인스타 카드뉴스\\\\완성본",
    "brand_label": "뉴스 브리핑"
  }},
  "slides": [
    {{
      "index": 1,
      "visual_mode": "ai_editorial",
      "theme": "navy",
      "kicker": "핵심 요약",
      "headline": "제목 {{강조}}",
      "subtext": "부제 한 줄",
      "ai_prompt": "conceptual minimalist 3D editorial illustration, dark navy palette, no text, no people"
    }}
  ]
}}
```"""
        w_resp = _generate_with_retry(client, write_prompt)
        bible = _extract_json_block(w_resp.text or "")
        bible["sources"] = raw.get("sources", [])
        bible["source_excerpt"] = raw.get("source_excerpt", "")
        bible["fact_sheet"] = fact_sheet
        bible["slug"] = _make_slug(bible.get("slug", ""))
        _enforce_magazine_structure(bible, cards=cards, cover_type=cover_type)
        render_cfg = bible["render"]
        render_cfg.setdefault("footer_source_label", "그래픽 AI 재구성")

        # 민감어 초성 자동 검열
        bible = _censor_recursive(bible)

        # 허용 테마 밖의 이름 자동 정규화
        allowed_themes = {"dark", "navy", "warm_paper", "crimson_accent"}
        for sl in bible.get("slides", []):
            if sl.get("theme") not in allowed_themes:
                sl["theme"] = "navy" if sl.get("index", 1) == 1 else "dark"

        ov = _overlap_pct(bible["source_excerpt"], bible)
        print(f"  [재집필 {attempt}차] 원문 5-gram 일치율: {ov:.1f}%")
        if ov <= 20.0:
            break
        extra_warn = f"주의: 직전 작성본의 원문 5-gram 일치율이 {ov:.1f}%로 높았습니다. 모든 문장을 완전히 다른 어휘와 구조로 새로 쓰세요."

    return bible


def main():
    ap = argparse.ArgumentParser(description="news-carousel-v1 팩트 추출 및 백지 재집필기")
    ap.add_argument("raw_sources_json")
    ap.add_argument("--cards", type=int, default=7)
    ap.add_argument("--lang", default="ko")
    ap.add_argument("--theme", choices=["magazine_fullbleed", "editorial_split", "default"], default=_load_default_theme())
    ap.add_argument("--photo-mode", choices=["press_photo", "ai_editorial"], default="press_photo")
    ap.add_argument("--cover-type", choices=["type_a", "type_b", "type_c", "type_d", "auto"], default="type_a", help="표지 타입: type_a(기본값, 2줄) | type_b(3줄 브리핑형) | type_c(인용구/발언형) | type_d(속보/수치 배지형) | auto(자동 선정)")
    ap.add_argument("--viral-remake", action="store_true", help="해외 사연 재창작 모드")
    ap.add_argument("--out", default="news_bible.json")
    args = ap.parse_args()

    try:
        bible = build_bible(
            Path(args.raw_sources_json).resolve(),
            cards=max(1, min(9, args.cards)),
            lang=args.lang,
            theme=args.theme,
            viral_remake=args.viral_remake,
            photo_mode=args.photo_mode,
            cover_type=args.cover_type,
        )
    except Exception as e:
        print(f"[대본 생성 오류] {e}", file=sys.stderr)
        sys.exit(2)

    out_p = Path(args.out).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(bible, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[대본 생성 완료] 카드 {len(bible.get('slides', []))}장 -> {out_p}")


if __name__ == "__main__":
    main()
