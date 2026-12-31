#!/usr/bin/env python3
"""
carousel_adapter.py — news-carousel-v1 -> news-reels-v1 원소스 멀티유즈 어댑터
- 기존 news-carousel-v1 폴더(news_bible.json, photo_manifest.json, raw_sources.json, local_profile)를
  읽기 전용으로 불러와 reels_bible.json 및 reels_caption_ko.txt로 변환합니다.
- 1사진 1컷 원칙을 강제하여 동일 사진이 다른 컷에 중복 재사용되지 않도록 보장합니다.
"""

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SKILL_DIR = Path(__file__).resolve().parent.parent


def _find_carousel_root() -> Path:
    candidates = [
        SKILL_DIR.parent / "carousel",
        SKILL_DIR.parent / "news-carousel-v1",
        SKILL_DIR.parent / "news-carousel-v1-main",
        Path.home() / "Desktop" / "Antigravity IDE" / "news-carousel-v1-main",
        Path.home() / "Desktop" / "Antigravity IDE" / "news-carousel-v1",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


DEFAULT_CAROUSEL_ROOT = _find_carousel_root()

CATEGORY_KO_MAP: Dict[str, str] = {
    "politics": "정치",
    "economy": "경제",
    "society": "사회",
    "culture": "문화",
    "entertainment": "연예",
    "variety": "예능",
    "sports": "스포츠",
    "celebrity": "연예",
}

DEFAULT_PROFILE: Dict[str, str] = {
    "channel_handle": "@news_reels",
    "brand_label": "news_reels",
    "channel_name_ko": "뉴스 릴스",
    "logo_path": "",
    "logo_dark_path": "",
}


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def load_carousel_profile(carousel_root: Path = DEFAULT_CAROUSEL_ROOT) -> Dict[str, str]:
    """
    프로필/로고 로더:
    1) news-reels-v1/local_profile/profile.json (다른 PC/가족 계정 오버라이드 우선)
    2) news-carousel-v1/local_profile/profile.json
    3) local_profile.example/profile.example.json
    """
    prof = dict(DEFAULT_PROFILE)
    search_roots = [carousel_root, SKILL_DIR]
    studio_dir = SKILL_DIR.parent
    candidates = [
        SKILL_DIR / "local_profile.example" / "profile.example.json",
        carousel_root / "local_profile.example" / "profile.example.json",
        studio_dir / "local_profile.example" / "profile.example.json",
        carousel_root / "local_profile" / "profile.json",
        SKILL_DIR / "local_profile" / "profile.json",
        studio_dir / "local_profile" / "profile.json",
    ]
    for candidate in candidates:
        data = _read_json(candidate)
        if data:
            for k, v in data.items():
                if v is not None and str(v).strip() != "":
                    prof[k] = str(v).strip()

    for key, fname in (("logo_path", "channel_logo.png"), ("logo_dark_path", "channel_logo_dark.png")):
        raw = prof.get(key, "").strip()
        resolved = None
        for base in (studio_dir, SKILL_DIR, carousel_root):
            if raw:
                p = Path(raw)
                if not p.is_absolute():
                    p = base / p
                if p.exists():
                    resolved = p
                    break
            if (base / "local_profile" / fname).exists():
                resolved = base / "local_profile" / fname
                break
        prof[key] = str(resolved) if resolved else ""

    return prof


def resolve_carousel_work_dir(from_carousel: Path, carousel_root: Path = DEFAULT_CAROUSEL_ROOT) -> Path:
    """
    --from-carousel 경로에서 news_bible.json이 있는 작업 폴더를 찾습니다.
    완성본 폴더(예: E:\\인스타 카드뉴스\\완성본\\20261216_economy_kofix-interest-rate-hike)가
    전달된 경우에도 news-carousel-v1/work/에서 일치하는 폴더를 자동 탐색합니다.
    """
    target = from_carousel.resolve()
    if (target / "news_bible.json").exists():
        return target
    if target.parent.name and (target.parent / "news_bible.json").exists():
        return target.parent

    folder_name = target.name.lower()
    work_dir = carousel_root / "work"
    if work_dir.exists():
        for bible_path in work_dir.glob("*/news_bible.json"):
            data = _read_json(bible_path)
            if not data:
                continue
            key = f"{data.get('date', '')}_{data.get('category', '')}_{data.get('slug', '')}".lower()
            if key == folder_name or (data.get("slug", "").lower() and data.get("slug", "").lower() in folder_name):
                return bible_path.parent

    raise FileNotFoundError(
        f"'{from_carousel}'에서 news_bible.json을 찾을 수 없습니다. "
        f"news-carousel-v1/work/<작업폴더> 경로를 지정해 주세요."
    )


def _resolve_existing_image(raw_path: str, base_dir: Path) -> Optional[Path]:
    if not raw_path:
        return None
    p = Path(raw_path)
    if not p.is_absolute():
        p = base_dir / p
    if p.exists() and p.is_file():
        return p.resolve()
    # 작업 폴더 내 temp_press_photos에서 파일명 기준 보조 탐색
    cand = base_dir / "temp_press_photos" / p.name
    if cand.exists() and cand.is_file():
        return cand.resolve()
    return None


def _clean_text(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\s+\n", "\n", str(text)).strip()


def _shorten_for_reels(text: str, max_chars: int = 58) -> str:
    """카드뉴스 본문을 릴스 자막 가독성에 맞게 문장 단위(문장 중간 잘림 방지)로 압축합니다."""
    txt = _clean_text(text)
    if not txt:
        return ""
    lines = [ln.strip() for ln in txt.split("\n") if ln.strip()]
    joined = " ".join(lines)
    sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+", joined) if s.strip()]
    picked: List[str] = []
    total = 0
    for s in sentences:
        if not picked:
            picked.append(s)
            total += len(s)
        elif total + 1 + len(s) <= max_chars and len(picked) < 2:
            picked.append(s)
            total += 1 + len(s)
        else:
            break
    return " ".join(picked) if picked else joined[:max_chars]


def _shorten_ending_cta(text: str, max_chars: int = 38) -> str:
    """엔딩 댓글 유도 질문을 2.5초 안에 읽히는 35~38자 이내 완결 문장으로 간결화합니다."""
    txt = " ".join(ln.strip() for ln in _clean_text(text).splitlines() if ln.strip())
    if not txt:
        return "이번 소식, 여러분은 어떻게 보시나요?"
    if len(txt) <= max_chars:
        return txt
    sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+", txt) if s.strip()]
    for s in reversed(sentences):
        if "?" in s and 12 <= len(s) <= max_chars:
            return s
    for s in reversed(sentences):
        if 12 <= len(s) <= max_chars:
            return s
    if "," in txt:
        tail = txt.rsplit(",", 1)[-1].strip()
        if 12 <= len(tail) <= max_chars:
            return tail
    return "이번 소식, 여러분은 어떻게 보시나요?"


def _make_curiosity_headline(title: str, cover_headline: str) -> str:
    """7s_loop_hook용 2줄 호기심 헤드라인 생성."""
    base = _clean_text(cover_headline) or _clean_text(title)
    if "\n" in base:
        lines = [ln.strip() for ln in base.split("\n") if ln.strip()]
        return "\n".join(lines[:2])
    words = base.split()
    if len(words) >= 4:
        mid = len(words) // 2
        return " ".join(words[:mid]) + "\n" + " ".join(words[mid:])
    return base


def _build_photo_pool(
    bible: Dict[str, Any],
    manifest: Optional[Dict[str, Any]],
    raw_sources: Optional[Dict[str, Any]],
    base_dir: Path,
) -> Tuple[List[Dict[str, str]], Dict[str, str]]:
    """
    news_bible.json slides -> photo_manifest.json approved -> raw_sources.json sources 순으로
    사용 가능한 고유 보도사진 풀과 duplicate_group 매핑을 생성합니다.
    """
    dup_group_by_path: Dict[str, str] = {}
    meta_by_path: Dict[str, Dict[str, Any]] = {}
    main_protagonists: List[str] = []
    if manifest and isinstance(manifest.get("main_protagonists"), list):
        main_protagonists = [str(x).strip() for x in manifest["main_protagonists"] if str(x).strip()]

    if manifest and isinstance(manifest.get("approved"), list):
        for item in manifest["approved"]:
            p = _resolve_existing_image(str(item.get("local_photo_path") or ""), base_dir)
            if not p:
                continue
            key = str(p).lower()
            dg = str(item.get("duplicate_group") or "").strip()
            if dg:
                dup_group_by_path[key] = dg
            featured = [str(x).strip() for x in (item.get("featured_people") or []) if str(x).strip()]
            meta_by_path[key] = {
                "outlet": str(item.get("outlet") or "").strip(),
                "original_filename": str(item.get("original_filename") or p.name).strip(),
                "scene_desc": str(item.get("scene_desc") or "").strip(),
                "featured_people": featured,
                "is_supporting_only": bool(item.get("is_supporting_only", False)),
            }

    def _is_allowed_protagonist_photo(p_key: str) -> bool:
        if not main_protagonists:
            return True
        m = meta_by_path.get(p_key)
        if not m:
            return True
        if m.get("is_supporting_only"):
            return False
        featured = m.get("featured_people") or []
        if not featured:
            # 인물 없는 매장 전경/상품/공간 사진은 허용
            return True
        # 인물이 나온 경우 오직 주인공(main_protagonists)만 등장해야 함 (타인 얼굴 배제)
        return all(
            any(mp in person or person in mp for mp in main_protagonists)
            for person in featured
        )

    pool: List[Dict[str, str]] = []
    seen_paths: Set[str] = set()

    def _add_candidate(raw_p: str, outlet: str = "", orig_name: str = "", text: str = "", is_cover: bool = False, from_bible: bool = False) -> None:
        p = _resolve_existing_image(raw_p, base_dir)
        if not p:
            return
        k = str(p).lower()
        if k in seen_paths:
            return
        if not from_bible and not _is_allowed_protagonist_photo(k):
            return
        seen_paths.add(k)
        m = meta_by_path.get(k, {})
        resolved_outlet = outlet or str(m.get("outlet") or "") or "보도사진"
        pool.append({
            "image_path": str(p),
            "photo_outlet": resolved_outlet,
            "original_filename": orig_name or str(m.get("original_filename") or "") or p.name,
            "text": _clean_text(text),
            "is_cover_candidate": "1" if is_cover else "0",
        })

    # 1) news_bible slides 우선
    for s in bible.get("slides", []):
        if s.get("is_ending"):
            continue
        cand_paths: List[str] = []
        raw_p = str(s.get("image_path") or "").strip()
        if raw_p:
            cand_paths.append(raw_p)
        if isinstance(s.get("image_paths"), list):
            for ip in s["image_paths"]:
                ip_s = str(ip or "").strip()
                if ip_s and ip_s not in cand_paths:
                    cand_paths.append(ip_s)
        for cp in cand_paths:
            _add_candidate(
                cp,
                outlet=str(s.get("photo_outlet") or "").strip(),
                orig_name=str(s.get("original_filename") or "").strip(),
                text=str(s.get("headline") or s.get("subtext") or ""),
                is_cover=(s.get("index") == 1),
                from_bible=True,
            )

    # 2) photo_manifest approved 보충
    if manifest and isinstance(manifest.get("approved"), list):
        for item in manifest["approved"]:
            _add_candidate(
                str(item.get("local_photo_path") or ""),
                outlet=str(item.get("outlet") or "").strip(),
                orig_name=str(item.get("original_filename") or "").strip(),
                text="",
                is_cover=False,
            )

    # 3) raw_sources sources 보충 (news_bible/photo_manifest에서 검수 통과 사진이 0장일 때만 최후 폴백)
    if not pool and raw_sources and isinstance(raw_sources.get("sources"), list):
        for src in raw_sources["sources"]:
            _add_candidate(
                str(src.get("local_photo_path") or ""),
                outlet=str(src.get("outlet") or "").strip(),
                orig_name=str(src.get("original_filename") or "").strip(),
                text=str(src.get("title") or ""),
                is_cover=False,
            )

    return pool, dup_group_by_path


def _pick_unique_photos(
    pool: List[Dict[str, str]],
    dup_group_by_path: Dict[str, str],
    max_count: int,
) -> List[Dict[str, str]]:
    """1사진 1컷 원칙: 경로, 파일명, duplicate_group 모두 중복 없이 선택합니다."""
    chosen: List[Dict[str, str]] = []
    used_paths: Set[str] = set()
    used_filenames: Set[str] = set()
    used_groups: Set[str] = set()

    _GENERIC_FILENAMES = {
        "download.jsp", "download.php", "download.asp", "download",
        "image.jsp", "image.php", "view.jsp", "getimage", "img", "photo",
    }

    for item in pool:
        p_key = item["image_path"].lower()
        raw_fn = item["original_filename"].lower().strip()
        # 네이트 판 등 동적 다운로드 엔드포인트(download.jsp 등)는 파일명 중복 체크에서 제외
        is_generic_fn = (
            not raw_fn
            or raw_fn in _GENERIC_FILENAMES
            or raw_fn.endswith((".jsp", ".php", ".asp", ".aspx", ".do"))
        )
        fn_key = "" if is_generic_fn else raw_fn
        dg = dup_group_by_path.get(p_key, "")

        if p_key in used_paths or (fn_key and fn_key in used_filenames):
            continue
        if dg and dg in used_groups:
            continue

        used_paths.add(p_key)
        if fn_key:
            used_filenames.add(fn_key)
        if dg:
            used_groups.add(dg)
        chosen.append(item)
        if len(chosen) >= max_count:
            break

    return chosen


def convert_carousel_to_reels(
    from_carousel: Path,
    mode: str = "25s_press_briefing",
    carousel_root: Path = DEFAULT_CAROUSEL_ROOT,
) -> Tuple[Dict[str, Any], str]:
    """
    news-carousel-v1 작업 폴더를 읽어 reels_bible dict와 reels_caption_ko.txt 문자열을 반환합니다.
    """
    if mode not in ("25s_press_briefing", "7s_loop_hook"):
        raise ValueError(f"지원하지 않는 모드입니다: {mode} (25s_press_briefing 또는 7s_loop_hook)")

    work_dir = resolve_carousel_work_dir(from_carousel, carousel_root=carousel_root)
    bible = _read_json(work_dir / "news_bible.json")
    if not bible:
        raise FileNotFoundError(f"news_bible.json을 읽을 수 없습니다: {work_dir / 'news_bible.json'}")

    manifest = _read_json(work_dir / "photo_manifest.json")
    raw_sources = _read_json(work_dir / "raw_sources.json")
    profile = load_carousel_profile(carousel_root=carousel_root)

    category = str(bible.get("category") or "society").lower()
    category_ko = CATEGORY_KO_MAP.get(category, "뉴스")
    date_str = str(bible.get("date") or "")
    slug = str(bible.get("slug") or work_dir.name)
    title = _clean_text(str(bible.get("title") or ""))

    slides = bible.get("slides", [])
    cover_slide = next((s for s in slides if s.get("index") == 1), slides[0] if slides else {})
    cover_headline = _clean_text(str(cover_slide.get("headline") or title))
    cover_subtext = _clean_text(str(cover_slide.get("subtext") or ""))

    pool, dup_group_by_path = _build_photo_pool(bible, manifest, raw_sources, work_dir)
    if not pool:
        raise RuntimeError(f"사용 가능한 로컬 보도사진이 없습니다: {work_dir}")

    # 슬라이드 (소제목, 핵심 본문) 목록 (커버 제외)
    # 단일 주제 필터링 & 억지 분량 늘리기 금지: 캐러셀 본문 슬라이드가 짧으면 릴스도 핵심 컷 위주로 짧고 깔끔하게 끝낸다.
    body_items: List[Tuple[str, str]] = []
    for s in slides:
        if s.get("index") == 1 or s.get("is_ending"):
            continue
        hl = _clean_text(str(s.get("headline") or ""))
        st = _clean_text(str(s.get("subtext") or ""))
        if hl and st:
            body_items.append((_shorten_for_reels(hl, max_chars=34), _shorten_for_reels(st, max_chars=66)))
        elif hl:
            body_items.append((_shorten_for_reels(hl, max_chars=52), ""))
        elif st:
            body_items.append(("", _shorten_for_reels(st, max_chars=66)))

    cuts: List[Dict[str, Any]] = []
    credits: List[str] = []

    if mode == "25s_press_briefing":
        # 본문 내용이 있는 고유 컷만 구성 (표지 1 + 본문 최대 5 = 총 4~6컷, 본문 없는 중복 컷 제외)
        desired_total_cuts = max(1, min(6, 1 + len(body_items)))
        selected_photos = _pick_unique_photos(pool, dup_group_by_path, max_count=desired_total_cuts)
        num_cuts = len(selected_photos)
        # 20~30초 범위 맞추기: 프리롤(0.13s) + 본편 컷들 + 엔딩(2.5s)
        target_body_total = 22.0 if num_cuts >= 5 else 19.5
        per_cut_sec = round(max(3.6, min(5.4, target_body_total / max(1, num_cuts))), 2)

        seen_headlines: Set[str] = set()
        for idx, photo in enumerate(selected_photos):
            is_cover = (idx == 0)
            outlet = photo["photo_outlet"] or "보도사진"
            if outlet not in credits:
                credits.append(outlet)

            if is_cover:
                headline_txt = cover_headline
                sub_txt = cover_subtext
            else:
                text_idx = idx - 1
                if text_idx >= len(body_items):
                    continue
                headline_txt, sub_txt = body_items[text_idx]
                norm_hl = re.sub(r"\s+", "", headline_txt)
                if not sub_txt and (norm_hl in seen_headlines or norm_hl == re.sub(r"\s+", "", title)):
                    continue

            seen_headlines.add(re.sub(r"\s+", "", headline_txt))
            cuts.append({
                "cut_index": len(cuts) + 1,
                "role": "cover" if is_cover else "body",
                "duration_sec": per_cut_sec,
                "image_path": photo["image_path"],
                "original_filename": photo["original_filename"],
                "photo_outlet": outlet,
                "photo_credit": f"©사진 {outlet}",
                "badge": "",
                "category": category,
                "headline": headline_txt,
                "subtext": sub_txt,
            })

        editorial_mode_cur = str(bible.get("editorial_mode") or "briefing").strip().lower()
        # 엔딩 컷: Tribute(추모) 모드에서만 정중한 추모 엔딩 유지, Briefing/Visual 일반 모드에서는 광고·팔로우 엔딩 컷 영구 제거
        if editorial_mode_cur == "tribute":
            cuts.append({
                "cut_index": len(cuts) + 1,
                "role": "ending",
                "duration_sec": 2.5,
                "image_path": selected_photos[0]["image_path"],
                "original_filename": selected_photos[0]["original_filename"],
                "photo_outlet": selected_photos[0]["photo_outlet"],
                "photo_credit": "",
                "badge": "",
                "headline": "삼가 고인의 명복을 빕니다.",
                "subtext": "스크린에 남긴 위대한 발자취를 오래 기억하겠습니다.",
                "ending_lead": "",
            })
        preroll_cfg = {"enabled": True, "duration_sec": 0.13}

    else:
        # 7s_loop_hook: 가장 강한 1~2장, 8.0초, 엔딩 없음
        selected_photos = _pick_unique_photos(pool, dup_group_by_path, max_count=2)
        per_cut_sec = round(8.0 / len(selected_photos), 2)
        hook_hl = _make_curiosity_headline(title, cover_headline)
        for idx, photo in enumerate(selected_photos):
            outlet = photo["photo_outlet"] or "보도사진"
            if outlet not in credits:
                credits.append(outlet)
            cuts.append({
                "cut_index": idx + 1,
                "role": "loop_hook",
                "duration_sec": per_cut_sec,
                "image_path": photo["image_path"],
                "original_filename": photo["original_filename"],
                "photo_outlet": outlet,
                "photo_credit": f"©사진 {outlet}",
                "badge": "",
                "category": category,
                "headline": hook_hl,
                "subtext": "자세한 내막은 캡션 확인",
            })
        preroll_cfg = {"enabled": False, "duration_sec": 0.0}

    total_dur = round(sum(c["duration_sec"] for c in cuts) + (preroll_cfg["duration_sec"] if preroll_cfg["enabled"] else 0.0), 2)

    editorial_mode = str(bible.get("editorial_mode") or "briefing").strip().lower()
    reels_bible: Dict[str, Any] = {
        "source_work_dir": str(work_dir),
        "date": date_str,
        "category": category,
        "category_ko": category_ko,
        "editorial_mode": editorial_mode,
        "slug": slug,
        "title": title,
        "mode": mode,
        "fps": 30,
        "width": 1080,
        "height": 1920,
        "total_duration_sec": total_dur,
        "preroll": preroll_cfg,
        "profile": profile,
        "pinned_comment": _clean_text(str(bible.get("pinned_comment") or "")),
        "hashtags": bible.get("hashtags") or [],
        "cuts": cuts,
    }

    # 캡션 파일 생성
    raw_caption = _clean_text(str(bible.get("caption") or title))
    hashtags = [f"#{str(h).lstrip('#')}" for h in (bible.get("hashtags") or [])]
    for extra in ("#릴스", "#쇼츠", f"#{category_ko}뉴스"):
        if extra not in hashtags:
            hashtags.append(extra)
    credit_line = " · ".join(credits) if credits else "보도사진"
    fallback_comment = "삼가 고인의 명복을 빕니다." if editorial_mode == "tribute" else "여러분은 어떻게 생각하시나요?"
    caption_text = (
        f"{title}\n\n"
        f"{raw_caption}\n\n"
        f"💬 {reels_bible['pinned_comment'] or fallback_comment}\n\n"
        f"📸 사진 출처: {credit_line}\n"
        f"{' '.join(hashtags)}\n"
    )

    return reels_bible, caption_text


def main() -> None:
    parser = argparse.ArgumentParser(description="news-carousel-v1 -> reels_bible.json 변환기")
    parser.add_argument("--from-carousel", required=True, help="news-carousel-v1 작업 폴더 경로")
    parser.add_argument(
        "--mode",
        default="25s_press_briefing",
        choices=["25s_press_briefing", "7s_loop_hook"],
        help="릴스 제작 모드 (기본값: 25s_press_briefing)",
    )
    parser.add_argument("--out-dir", required=True, help="변환 결과(reels_bible.json, reels_caption_ko.txt) 저장 폴더")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    reels_bible, caption_text = convert_carousel_to_reels(Path(args.from_carousel), mode=args.mode)
    (out_dir / "reels_bible.json").write_text(json.dumps(reels_bible, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "reels_caption_ko.txt").write_text(caption_text, encoding="utf-8")
    print(f"[어댑터 완료] 컷 수: {len(reels_bible['cuts'])}, 총 길이: {reels_bible['total_duration_sec']}초 -> {out_dir}")


if __name__ == "__main__":
    main()
