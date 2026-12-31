#!/usr/bin/env python3
"""
magazine_fullbleed_renderer.py — news-carousel-v1 풀블리드 매거진형 테마 (@tripgoing 스타일)
1080x1350(4:5), 1~9장 가변 지원.

레이아웃:
  - magazine_cover  (1장 표지): 풀블리드 배경 + 하단 55~100% 선형 그라데이션 + wordmark_badge.png
                                + Pretendard ExtraBold 2줄 제목(그림자) + 하단 대칭 바(y=1265)
  - magazine_body   (중간 본문): 우측 상단 ©출처 + 하단 좌측(x=78) Bold(39, #FFFFFF) 소제목
                                + Light(28, #F2F2F5, 1.58 줄간격) 본문 + 하단 정중앙 미니 로고(36x36, 65%, y=1295)
  - magazine_ending (마지막 엔딩): 표지 배경 블러+다크 + 정중앙 대형 워드마크 + Light(34) 2줄 인사말
                                + 출처 요약 + 하단 대칭 바(y=1265, 수미상관)
공통:
  - 비교 이미지 2장이 들어오면 좌우 50:50 세로 분할 콜라주로 자동 합성
"""

import math
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

import face_guard
import logo_generator
from profile_loader import get_profile_logo_path, load_local_profile

CARD_W, CARD_H = 1080, 1350
COVER_FONT_SIZE = 98
COVER_MIN_FONT_SIZE = 90
COVER_LINE_HEIGHT = 1.18
COVER_TYPE_B_FONT_SIZE = 68
COVER_TYPE_B_MIN_FONT_SIZE = 64
COVER_TYPE_B_LINE_HEIGHT = 1.26
COVER_TYPE_B_BAR_X = 68
COVER_TYPE_B_BAR_W = 5
COVER_TYPE_B_LINE1_X = 68
COVER_TYPE_B_LINE1_MAX_W = 944  # x: 68 ~ 1012px (우측 여백 68px)
COVER_TYPE_B_TEXT_X = 94
COVER_TYPE_B_MAX_W = 918        # x: 94 ~ 1012px (우측 여백 68px)
COVER_TYPE_B_ACCENT_MAP: Dict[str, Tuple[int, int, int, int]] = {
    "politics": (126, 200, 255, 255),       # #7EC8FF 밝은 하늘색
    "economy": (126, 200, 255, 255),        # #7EC8FF 밝은 하늘색
    "entertainment": (255, 201, 71, 255),   # #FFC947 골드 옐로우
    "sports": (255, 201, 71, 255),          # #FFC947 골드 옐로우
    "culture": (92, 225, 230, 255),         # #5CE1E6 민트 에메랄드
    "variety": (92, 225, 230, 255),         # #5CE1E6 민트 에메랄드
}
COVER_TYPE_B_DEFAULT_ACCENT = (255, 201, 71, 255)  # #FFC947
COVER_TYPE_C_FONT_SIZE = 66
COVER_TYPE_C_LINE_HEIGHT = 1.28
COVER_TYPE_C_QUOTE_MARK_SIZE = 110
COVER_TYPE_C_SPEAKER_SIZE = 36
COVER_TYPE_C_SPEAKER_GAP = 28
COVER_TYPE_C_X = 68
COVER_TYPE_D_BADGE_X = 68
COVER_TYPE_D_BADGE_Y = 68
COVER_TYPE_D_BADGE_FONT_SIZE = 34
COVER_TYPE_D_URGENT_BG = (230, 57, 70, 255)        # #E63946 (속보/단독)
COVER_TYPE_D_DARK_TEXT = (14, 18, 28, 255)         # 짙은 남색/검정
BODY_TITLE_FONT_SIZE = 50
BODY_TEXT_FONT_SIZE = 35
BODY_LINE_HEIGHT = 1.48
BODY_TITLE_GAP = 22
_FONT_CHECK_LOGGED = False
SKILL_DIR = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_DIR / "assets" / "fonts"

WHITE = (255, 255, 255, 255)
BODY_COL = (242, 242, 245, 255)       # #F2F2F5
MUTED_WHITE = (255, 255, 255, 195)
META_WHITE = (234, 234, 239, 215)
SYM_LINE_COL = (255, 255, 255, 135)

CAT_EN_MAP: Dict[str, str] = {
    "politics": "politics",
    "economy": "economy",
    "society": "society",
    "culture": "culture",
    "entertainment": "entertainment",
    "variety": "variety",
    "sports": "sports",
}


def _strip_markup(text: str) -> str:
    """다른 테마용 [[강조]]/{g:강조} 표기가 섞여 들어와도 깔끔하게 제거."""
    if not text:
        return ""
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\{(?:[rgb]:)?([^}]+)\}", r"\1", text)
    return text


def _resolve_pretendard_path(weight: str) -> Optional[Path]:
    """assets/fonts/ 내 Pretendard 정적 OTF 경로를 반환."""
    candidates = [
        FONTS_DIR / f"Pretendard-{weight}.otf",
        FONTS_DIR / "Pretendard-Bold.otf" if weight in ("ExtraBold", "Bold", "SemiBold") else FONTS_DIR / "Pretendard-Regular.otf",
        Path(r"C:\Windows\Fonts\malgunbd.ttf") if weight in ("ExtraBold", "Bold", "SemiBold") else Path(r"C:\Windows\Fonts\malgun.ttf"),
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _load_pretendard(weight: str, size: int) -> ImageFont.FreeTypeFont:
    """assets/fonts/ 내 Pretendard 정적 OTF를 우선 로드."""
    p = _resolve_pretendard_path(weight)
    if p is not None:
        return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def log_font_check(force: bool = False) -> None:
    """실제 적용되는 폰트 크기와 파일명을 터미널에 1회 출력."""
    global _FONT_CHECK_LOGGED
    if _FONT_CHECK_LOGGED and not force:
        return
    _FONT_CHECK_LOGGED = True
    p_cov = _resolve_pretendard_path("ExtraBold")
    p_tit = _resolve_pretendard_path("ExtraBold")
    p_bod = _resolve_pretendard_path("Regular")
    cov_name = p_cov.name if p_cov else "default"
    tit_name = p_tit.name if p_tit else "default"
    bod_name = p_bod.name if p_bod else "default"
    print(
        f"[FONT CHECK] 표지={COVER_FONT_SIZE}px, 본문제목={BODY_TITLE_FONT_SIZE}px, "
        f"본문={BODY_TEXT_FONT_SIZE}px ({cov_name} / {tit_name} / {bod_name})"
    )


def _fit_cover(img: Image.Image, tw: int, th: int) -> Image.Image:
    """비율 유지 풀블리드 크롭 (검은 여백 없음)."""
    iw, ih = img.size
    if iw == 0 or ih == 0:
        return Image.new("RGB", (tw, th), (24, 26, 30))
    scale = max(tw / iw, th / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = (nw - tw) // 2
    oy = (nh - th) // 2
    return resized.crop((ox, oy, ox + tw, oy + th))


def _resolve_img_path(raw_path: str, base_dir: Path) -> Optional[Path]:
    if not raw_path:
        return None
    p = Path(raw_path)
    if not p.is_absolute():
        p = base_dir / p
    return p if p.exists() else None


def _make_fallback_bg(w: int, h: int, seed_idx: int) -> Image.Image:
    """이미지 파일이 없을 때 사용하는 차분한 다크 매거진 그라데이션."""
    palettes = [
        ((38, 48, 66), (14, 18, 26)),
        ((48, 42, 38), (18, 16, 15)),
        ((30, 52, 54), (12, 22, 24)),
        ((46, 38, 56), (18, 14, 22)),
    ]
    top_c, bot_c = palettes[seed_idx % len(palettes)]
    small = Image.new("RGB", (12, 120))
    px = small.load()
    for y in range(120):
        t = y / 119.0
        r = int(round(top_c[0] * (1 - t) + bot_c[0] * t))
        g = int(round(top_c[1] * (1 - t) + bot_c[1] * t))
        b = int(round(top_c[2] * (1 - t) + bot_c[2] * t))
        for x in range(12):
            px[x, y] = (r, g, b)
    return small.resize((w, h), Image.Resampling.BICUBIC)


def _load_slide_background_with_mode(
    slide: dict,
    base_dir: Path,
    fallback_idx: int = 0,
    force_cover_only: bool = False,
    card_w: int = CARD_W,
    card_h: int = CARD_H,
) -> Tuple[Image.Image, str, int]:
    """
    1080x1350 (4:5) 전용 100% 풀블리드 배경 생성:
    - 단일 이미지: face_guard.render_face_aware_cover로 얼굴 X중심 추적 + 머리 위 여백 확보
    - 2장 조합: 가로 와이드 2장은 상하 2단 분할(1080x675 + 1080x675, 3px 흰색 가로선),
                세로 인물 2장은 좌우 2분할(540x1350 + 540x1350, 3px 흰색 세로선)
    """
    paths_raw: List[str] = []
    if isinstance(slide.get("image_paths"), list) and slide["image_paths"]:
        paths_raw.extend(str(p) for p in slide["image_paths"] if p)
    else:
        if slide.get("image_path"):
            paths_raw.append(str(slide["image_path"]))
        if slide.get("image_path_2"):
            paths_raw.append(str(slide["image_path_2"]))

    resolved: List[Path] = []
    seen_resolved: set = set()
    for rp in paths_raw:
        found = _resolve_img_path(rp, base_dir)
        if found:
            key = str(found.resolve())
            if key in seen_resolved:
                raise RuntimeError(f"[1사진 1사용 위반] 동일 슬라이드 내에 중복 이미지('{found.name}')를 배치할 수 없습니다.")
            seen_resolved.add(key)
            resolved.append(found)

    is_ending_slide = bool(slide.get("is_ending", False)) or (slide.get("layout") == "magazine_ending")
    if len(resolved) >= 2:
        with Image.open(resolved[0]) as s1, Image.open(resolved[1]) as s2:
            raw_sm = str(slide.get("split_mode") or slide.get("layout_mode") or "auto").lower()
            if raw_sm in ("split_h", "lr"):
                split_mode = "lr"
            elif raw_sm in ("split_v", "tb"):
                split_mode = "tb"
            else:
                split_mode = raw_sm
            if not is_ending_slide:
                for p_idx, (sp_im, sp_path) in enumerate(((s1, resolved[0]), (s2, resolved[1])), 1):
                    pw, ph = sp_im.size
                    if split_mode in ("tb", "split_v", "horizontal", "top_bottom") or (split_mode == "auto" and pw > ph):
                        sc, cw, ok = face_guard.compute_upscale_check(pw, ph, CARD_W, CARD_H // 2, max_upscale=1.85, min_crop_w=590)
                        if not ok:
                            raise RuntimeError(
                                f"[화질/확대 배율 위반] 슬라이드 {slide.get('index')}번 분할 {p_idx}('{sp_path.name}', {pw}x{ph}) "
                                f"크롭폭={cw:.0f}px, 확대={sc:.2f}x (기준: 590px↑, 1.85x↓)"
                            )
                    else:
                        is_cov_split = (slide.get("layout") == "magazine_cover") or (int(slide.get("index", 0)) == 1)
                        sc, cw, ok = face_guard.compute_upscale_check(
                            pw, ph, CARD_W // 2, CARD_H,
                            max_upscale=2.8 if is_cov_split else 1.8,
                            min_crop_w=200 if is_cov_split else 300,
                        )
                        if not ok:
                            raise RuntimeError(
                                f"[화질/확대 배율 위반] 슬라이드 {slide.get('index')}번 좌우분할 {p_idx}('{sp_path.name}', {pw}x{ph}) "
                                f"확대={sc:.2f}x (기준: {2.8 if is_cov_split else 1.8}x↓)"
                            )
            canvas = face_guard.render_split_pair_4x5(s1.convert("RGB"), s2.convert("RGB"), split_mode=split_mode)
        return canvas, "split", CARD_H

    # 1.2 [모서리 미세 워터마크 자동 크롭] 풀블리드 단독 사진은 하단 6% 미세 트리밍으로 모서리 로고 제거
    if len(resolved) == 1 and not is_ending_slide:
        with Image.open(resolved[0]) as src:
            rgb = face_guard.auto_trim_borders(src.convert("RGB"))
            if rgb.height >= 400:
                crop_bottom = int(round(rgb.height * 0.94))
                rgb = rgb.crop((0, 0, rgb.width, crop_bottom))
            if rgb.width < 600:
                sc, cw, ok = face_guard.compute_upscale_check(rgb.width, rgb.height, CARD_W, CARD_H, max_upscale=1.8, min_crop_w=600)
                if not ok:
                    raise RuntimeError(
                        f"[화질/확대 배율 위반] 슬라이드 {slide.get('index')}번('{resolved[0].name}', {rgb.width}x{rgb.height})은 "
                        f"가로 해상도 600px 미만({rgb.width}px)으로 단독 4:5 풀블리드가 불가합니다."
                    )
            poster_hint_txt = f"{slide.get('scene_desc', '')} {slide.get('caption', '')}"
            is_poster = any(kw in poster_hint_txt for kw in ("포스터", "타이틀", "로고"))
            return face_guard.render_face_aware_cover(rgb, target_w=CARD_W, target_h=CARD_H, center_crop=is_poster), "fullbleed", CARD_H

    return _make_fallback_bg(CARD_W, CARD_H, fallback_idx), "fallback", CARD_H


def _load_slide_background(slide: dict, base_dir: Path, fallback_idx: int = 0) -> Image.Image:
    bg, _, _ = _load_slide_background_with_mode(slide, base_dir, fallback_idx=fallback_idx)
    return bg


def _apply_bottom_gradient(img: Image.Image, start_ratio: float = 0.58, max_alpha: int = 225) -> Image.Image:
    """
    하단 텍스트 가독성을 위한 자연스러운 검은색 선형 그라데이션 적용.
    상단 사진은 원래 색감 그대로 선명하게 살립니다.
    """
    w, h = img.size
    start_y = int(round(h * start_ratio))
    span = max(1, h - start_y)

    strip = Image.new("RGBA", (1, h), (0, 0, 0, 0))
    spx = strip.load()
    for y in range(start_y, h):
        t = (y - start_y) / span
        eased = t ** 1.25
        a = int(round(max_alpha * min(1.0, eased)))
        spx[0, y] = (8, 9, 12, a)
    grad = strip.resize((w, h), Image.Resampling.NEAREST)

    base = img.convert("RGBA")
    base.alpha_composite(grad)
    return base


def _apply_subtle_top_scrim(img: Image.Image, height: int = 150, max_alpha: int = 90) -> Image.Image:
    """우측 상단 ©출처 글씨가 밝은 하늘 위에서도 살짝 선명하게 읽히도록 은은한 상단 음영."""
    w, h = img.size
    strip = Image.new("RGBA", (1, h), (0, 0, 0, 0))
    spx = strip.load()
    for y in range(min(height, h)):
        t = 1.0 - (y / max(1, height))
        a = int(round(max_alpha * (t ** 1.6)))
        spx[0, y] = (8, 9, 12, a)
    grad = strip.resize((w, h), Image.Resampling.NEAREST)
    img.alpha_composite(grad)
    return img


def _paste_logo_scaled(canvas: Image.Image, logo_path: Path, target_w: Optional[int] = None, target_h: Optional[int] = None, pos: Tuple[int, int] = (0, 0), opacity: float = 1.0) -> Tuple[int, int]:
    """투명 PNG 로고를 비율 유지하며 붙여넣고 실제 (w, h) 반환."""
    logo = Image.open(logo_path).convert("RGBA")
    lw, lh = logo.size
    if target_h is not None:
        nw = max(1, int(round(lw * (target_h / lh))))
        nh = target_h
    elif target_w is not None:
        nw = target_w
        nh = max(1, int(round(lh * (target_w / lw))))
    else:
        nw, nh = lw, lh
    logo = logo.resize((nw, nh), Image.Resampling.LANCZOS)

    if opacity < 0.999:
        r, g, b, a = logo.split()
        a = a.point(lambda px: int(round(px * opacity)))
        logo = Image.merge("RGBA", (r, g, b, a))

    canvas.alpha_composite(logo, (int(round(pos[0])), int(round(pos[1]))))
    return nw, nh


def _draw_shadow_text(canvas: Image.Image, pos: Tuple[float, float], text: str, font: ImageFont.FreeTypeFont, fill: Tuple[int, int, int, int], shadow_offset: Tuple[int, int] = (0, 4), shadow_blur: int = 8, shadow_alpha: int = 125) -> None:
    """부드러운 그림자가 들어간 선명한 텍스트 출력."""
    x, y = pos
    sh_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh_layer)
    sd.text((x + shadow_offset[0], y + shadow_offset[1]), text, font=font, fill=(0, 0, 0, shadow_alpha))
    if shadow_blur > 0:
        sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
    canvas.alpha_composite(sh_layer)
    d = ImageDraw.Draw(canvas)
    d.text((x, y), text, font=font, fill=fill)


def _draw_spaced_text(
    canvas: Image.Image,
    pos: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int, int],
    letter_spacing: int = 3,
    shadow: bool = True,
) -> None:
    """자간을 넓혀 출력하는 에디토리얼 라벨용 텍스트 헬퍼."""
    x, y = pos
    if shadow:
        sh_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh_layer)
        cx = x
        for ch in text:
            sd.text((cx, y + 2), ch, font=font, fill=(0, 0, 0, 165))
            cx += sd.textlength(ch, font=font) + letter_spacing
        sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=4))
        canvas.alpha_composite(sh_layer)
    d = ImageDraw.Draw(canvas)
    cx = x
    for ch in text:
        d.text((cx, y), ch, font=font, fill=fill)
        cx += d.textlength(ch, font=font) + letter_spacing


def _draw_dotted_line(draw: ImageDraw.ImageDraw, x0: float, x1: float, y: float, step: float = 11.0, radius: float = 1.6, fill: Tuple[int, int, int, int] = SYM_LINE_COL) -> None:
    if x1 <= x0 + step:
        return
    cx = x0
    while cx <= x1:
        draw.ellipse([cx - radius, y - radius, cx + radius, y + radius], fill=fill)
        cx += step


def _draw_symmetry_footer(canvas: Image.Image, monogram_path: Path, left_label: str, right_label: str, center_y: int = 1265, pad_x: int = 70) -> None:
    """
    표지·엔딩 공통 하단 대칭 바 (y: 1265px):
    [좌측 키워드] ············ [monogram_symbol.png] ············ [우측 카테고리]
    """
    draw = ImageDraw.Draw(canvas)
    f_label = _load_pretendard("Regular", 25)

    # 중앙 심볼 로고 배치 (공식 원형 channel_logo.png)
    sym_h = 54
    sw, sh = _paste_logo_scaled(
        canvas,
        monogram_path,
        target_h=sym_h,
        pos=(CARD_W // 2 - sym_h // 2, center_y - sym_h // 2),
        opacity=0.98,
    )
    sym_left = CARD_W / 2 - sw / 2
    sym_right = CARD_W / 2 + sw / 2

    # 좌측 키워드
    l_bbox = draw.textbbox((0, 0), left_label, font=f_label)
    l_w = l_bbox[2] - l_bbox[0]
    l_h = l_bbox[3] - l_bbox[1]
    l_x = pad_x - l_bbox[0]
    l_y = center_y - l_h / 2 - l_bbox[1]
    draw.text((l_x, l_y), left_label, font=f_label, fill=MUTED_WHITE)

    # 우측 카테고리
    r_bbox = draw.textbbox((0, 0), right_label, font=f_label)
    r_w = r_bbox[2] - r_bbox[0]
    r_h = r_bbox[3] - r_bbox[1]
    r_x = (CARD_W - pad_x) - r_w - r_bbox[0]
    r_y = center_y - r_h / 2 - r_bbox[1]
    draw.text((r_x, r_y), right_label, font=f_label, fill=MUTED_WHITE)

    # 양쪽 대칭 점선 (텍스트/로고와 24px 여유)
    gap = 24
    dot_y = center_y + 1
    _draw_dotted_line(draw, pad_x + l_w + gap, sym_left - gap, dot_y, step=10.5, radius=1.5)
    _draw_dotted_line(draw, sym_right + gap, (CARD_W - pad_x) - r_w - gap, dot_y, step=10.5, radius=1.5)


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int, max_lines: Optional[int] = None) -> List[str]:
    lines: List[str] = []
    for raw in text.split("\n"):
        raw = raw.strip()
        if not raw:
            continue
        words = raw.split(" ")
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip() if cur else w
            if draw.textlength(cand, font=font) <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                # 단일 단어가 너무 길면 글자 단위로 분리
                if draw.textlength(w, font=font) > max_w:
                    chunk = ""
                    for ch in w:
                        if draw.textlength(chunk + ch, font=font) <= max_w:
                            chunk += ch
                        else:
                            if chunk:
                                lines.append(chunk)
                            chunk = ch
                    cur = chunk
                else:
                    cur = w
        if cur:
            lines.append(cur)
    if max_lines is not None and len(lines) > max_lines:
        trimmed = lines[:max_lines]
        last = trimmed[-1].rstrip(" .")
        while last and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1].rstrip(" .")
        trimmed[-1] = last + "…"
        return trimmed
    return lines


def _resolve_footer_labels(slide: dict, bible: dict, cfg: dict) -> Tuple[str, str]:
    render_cfg = bible.get("render", {})
    left = (
        slide.get("footer_left")
        or render_cfg.get("footer_left")
        or cfg.get("brand_label")
        or cfg.get("default_keyword")
        or "your_brand_name"
    )
    cat_key = str(bible.get("category") or "").lower()
    right = (
        slide.get("footer_right")
        or render_cfg.get("footer_right")
        or CAT_EN_MAP.get(cat_key)
        or cfg.get("default_category_label")
        or "news"
    )
    return str(left).lower(), str(right).lower()


def _format_source_summary(bible: dict, slide: dict) -> str:
    if slide.get("source_summary"):
        return str(slide["source_summary"])
    sources = bible.get("sources") or []
    if not sources:
        return ""
    reporter_pat = re.compile(
        r"(?:선임|수석|책임|전문|객원|인턴|논설|편집|보도|취재|영상|사진)?"
        r"(?:기자|특파원|편집인|편집장|편집국장|논설위원|대기자|리포터|에디터|PD|아나운서|앵커)"
    )
    clean_outlets: List[str] = []
    for s in sources:
        ol = (s.get("outlet") or "").strip()
        if reporter_pat.search(ol):
            ol = re.sub(
                r"[가-힣A-Za-z·\s]{0,14}\s*" + reporter_pat.pattern + r"(?:\s*\([^)]*\))?",
                "",
                ol,
            ).strip(" ·|-/,()")
            if len(ol) < 2 or reporter_pat.search(ol):
                ol = ""
        if ol and ol not in clean_outlets:
            clean_outlets.append(ol)
    first_outlet = clean_outlets[0] if clean_outlets else ""
    if not first_outlet:
        return ""
    extra = max(0, len(sources) - 1)
    if extra > 0:
        return f"참고: {first_outlet} 외 {extra}곳 보도"
    return f"참고: {first_outlet} 보도"


def _draw_top_right_credit(canvas: Image.Image, slide: dict) -> None:
    """표지·본문 공통 우측 상단(x: 1020px, y: 45px) 사진 출처 표기 (Pretendard Light + 은은한 그림자)."""
    raw_credit = (
        slide.get("photo_credit")
        or slide.get("photo_outlet")
        or ("AI Editorial" if slide.get("visual_mode") == "ai_editorial" else "")
    )
    if raw_credit:
        for sns_k, ko_v in (
            ("@topstarnews", "톱스타뉴스"),
            ("topstarnews", "톱스타뉴스"),
            ("@insight_co_kr", "인사이트"),
            ("@wikitree", "위키트리"),
            ("@dispatch_sns", "디스패치"),
        ):
            raw_credit = raw_credit.replace(sns_k, ko_v)
        raw_credit = raw_credit.replace("@", "")
    if not raw_credit:
        return
    draw = ImageDraw.Draw(canvas)
    credit_text = raw_credit if raw_credit.startswith("©") else f"©{raw_credit}"
    f_credit = _load_pretendard("Light", 24)
    cb = draw.textbbox((0, 0), credit_text, font=f_credit)
    cw = cb[2] - cb[0]
    _draw_shadow_text(
        canvas,
        (1020 - cw - cb[0], 45 - cb[1]),
        credit_text,
        f_credit,
        (255, 255, 255, 225),
        shadow_offset=(0, 2),
        shadow_blur=5,
        shadow_alpha=125,
    )


def _render_cover(
    slide: dict,
    bible: dict,
    base_dir: Path,
    wm_path: Path,
    mg_path: Path,
    cfg: dict,
    card_w: int = CARD_W,
    card_h: int = CARD_H,
) -> Image.Image:
    """1장: 표지 카드 (magazine_cover, 1080x1350 4:5 고정)."""
    bg, _, _ = _load_slide_background_with_mode(
        slide, base_dir, fallback_idx=0, card_w=CARD_W, card_h=CARD_H
    )
    if str(bible.get("editorial_mode") or "").lower() == "tribute":
        from PIL import ImageEnhance
        bg = ImageEnhance.Contrast(bg.convert("L")).enhance(1.12).convert("RGBA")

    cover_type = str(
        slide.get("cover_type")
        or (bible.get("render") or {}).get("cover_type")
        or "type_a"
    ).strip().lower()
    if cover_type == "type_b":
        return _render_cover_type_b(bg, slide, bible, mg_path, cfg)
    if cover_type == "type_c":
        return _render_cover_type_c(bg, slide, bible, mg_path, cfg)
    if cover_type == "type_d":
        return _render_cover_type_d(bg, slide, bible, mg_path, cfg)

    pad_x = 64
    max_w = CARD_W - pad_x * 2  # x: 64 ~ 1016px (952px)

    # 제목 (Pretendard ExtraBold) — A타입 무조건 2줄 이내 고정 (3줄 금지)
    measure_draw = ImageDraw.Draw(bg)
    title_text = _strip_markup(slide.get("headline") or bible.get("title") or "").strip()
    explicit_lines = [ln.strip() for ln in title_text.splitlines() if ln.strip()]
    if len(explicit_lines) > 2:
        # 3줄 이상이 들어온 경우에도 A타입은 반드시 2줄로 병합
        title_text = f"{explicit_lines[0]}\n{' '.join(explicit_lines[1:])}"
    elif len(explicit_lines) == 2:
        title_text = f"{explicit_lines[0]}\n{explicit_lines[1]}"

    font_size = COVER_FONT_SIZE
    f_title = _load_pretendard("ExtraBold", font_size)
    while font_size >= 76:
        f_title = _load_pretendard("ExtraBold", font_size)
        raw_split = [ln.strip() for ln in title_text.splitlines() if ln.strip()]
        if len(raw_split) == 2:
            if (
                measure_draw.textlength(raw_split[0], font=f_title) <= max_w
                and measure_draw.textlength(raw_split[1], font=f_title) <= max_w
            ):
                lines = raw_split
                break
        else:
            wrapped = _wrap_lines(measure_draw, title_text, f_title, max_w, max_lines=None)
            if len(wrapped) <= 2:
                lines = wrapped
                break
        font_size -= 2
    else:
        lines = _wrap_lines(measure_draw, title_text, f_title, max_w, max_lines=2)

    line_step = int(round(f_title.size * COVER_LINE_HEIGHT))
    title_block_h = len(lines) * line_step - (line_step - f_title.size)

    footer_y = 1265
    title_bottom = 1170
    title_top = title_bottom - title_block_h

    # A타입은 항상 2줄 이내이므로 기본 하단 그라데이션 유지
    grad_start_ratio = 0.55
    grad_max_alpha = 225

    canvas = _apply_bottom_gradient(bg, start_ratio=grad_start_ratio, max_alpha=grad_max_alpha)
    canvas = _apply_subtle_top_scrim(canvas, height=130, max_alpha=90)

    # 우측 상단 사진 출처 표기
    _draw_top_right_credit(canvas, slide)

    cy = title_top
    for ln in lines:
        _draw_shadow_text(canvas, (pad_x, cy), ln, f_title, WHITE, shadow_offset=(0, 3), shadow_blur=10, shadow_alpha=185)
        cy += line_step

    # 맨 아래 대칭 바
    left_label, right_label = _resolve_footer_labels(slide, bible, cfg)
    _draw_symmetry_footer(canvas, mg_path, left_label, right_label, center_y=footer_y, pad_x=pad_x)

    return canvas.convert("RGB")


def _render_cover_type_b(
    bg: Image.Image,
    slide: dict,
    bible: dict,
    mg_path: Path,
    cfg: dict,
) -> Image.Image:
    """타입 B 표지 카드 (3줄 브리핑형: 1줄 분야별 포인트 색상 x=68, 2~3줄 흰색 x=94 + 세로선 포인트, 1080x1350 4:5 고정)."""
    measure_draw = ImageDraw.Draw(bg)
    title_text = _strip_markup(slide.get("headline") or bible.get("title") or "")
    raw_lines = [ln.strip() for ln in title_text.splitlines() if ln.strip()]

    # 기본 Pretendard Bold 68px 유지, 가로 최대폭(1줄 944px / 2~3줄 918px) 초과 시에만 64~66px 범위로 최소 조절 (64px 하한 고정)
    lines = raw_lines[:3]
    font_size = COVER_TYPE_B_FONT_SIZE
    f_title = _load_pretendard("Bold", font_size)
    while font_size > COVER_TYPE_B_MIN_FONT_SIZE and lines:
        fits = True
        for i_ln, ln in enumerate(lines):
            max_w = COVER_TYPE_B_LINE1_MAX_W if i_ln == 0 else COVER_TYPE_B_MAX_W
            if measure_draw.textlength(ln, font=f_title) > max_w:
                fits = False
                break
        if fits:
            break
        font_size = max(COVER_TYPE_B_MIN_FONT_SIZE, font_size - 2)
        f_title = _load_pretendard("Bold", font_size)
    print(f"[TYPE_B] 적용된 폰트 크기: {font_size}px")

    line_step = int(round(f_title.size * COVER_TYPE_B_LINE_HEIGHT))
    title_block_h = (len(lines) * line_step - (line_step - f_title.size)) if lines else 0

    footer_y = 1265
    title_bottom = 1164
    title_top = title_bottom - title_block_h

    desired_start_y = title_top - 260
    grad_start_ratio = min(0.54, max(0.36, desired_start_y / CARD_H))
    canvas = _apply_bottom_gradient(bg, start_ratio=grad_start_ratio, max_alpha=232)
    canvas = _apply_subtle_top_scrim(canvas, height=130, max_alpha=90)

    # 우측 상단 사진 출처 표기 (type_a 동일)
    _draw_top_right_credit(canvas, slide)

    # 분야별 첫 줄 자동 포인트 색상
    cat_key = str(bible.get("category") or "").strip().lower()
    line1_color = COVER_TYPE_B_ACCENT_MAP.get(cat_key, COVER_TYPE_B_DEFAULT_ACCENT)

    # 1줄(x=68, 분야별 포인트 색상) / 2~3줄(x=94, 순백색 #FFFFFF + highlight_phrase 딱 1곳 포인트 컬러 강조)
    hl_phrase = _strip_markup(str(slide.get("highlight_phrase") or bible.get("highlight_phrase") or "")).strip()
    if len(hl_phrase) < 2 or len(hl_phrase) > 8:
        hl_phrase = ""
    hl_used = False
    draw_measure = ImageDraw.Draw(canvas)

    cy = title_top
    for i_ln, ln in enumerate(lines):
        tx = COVER_TYPE_B_LINE1_X if i_ln == 0 else COVER_TYPE_B_TEXT_X
        if i_ln == 0:
            _draw_shadow_text(
                canvas,
                (tx, cy),
                ln,
                f_title,
                line1_color,
                shadow_offset=(0, 3),
                shadow_blur=8,
                shadow_alpha=160,
            )
        elif hl_phrase and not hl_used and hl_phrase in ln:
            idx_h = ln.find(hl_phrase)
            pre = ln[:idx_h]
            mid = ln[idx_h:idx_h + len(hl_phrase)]
            post = ln[idx_h + len(hl_phrase):]
            cur_x = float(tx)
            for seg_text, seg_col in ((pre, WHITE), (mid, line1_color), (post, WHITE)):
                if not seg_text:
                    continue
                _draw_shadow_text(
                    canvas,
                    (cur_x, cy),
                    seg_text,
                    f_title,
                    seg_col,
                    shadow_offset=(0, 3),
                    shadow_blur=8,
                    shadow_alpha=160,
                )
                cur_x += draw_measure.textlength(seg_text, font=f_title)
            hl_used = True
            print(f"[TYPE_B 하이라이트] {i_ln + 1}줄 부분 강조 적용: '{mid}'")
        else:
            _draw_shadow_text(
                canvas,
                (tx, cy),
                ln,
                f_title,
                WHITE,
                shadow_offset=(0, 3),
                shadow_blur=8,
                shadow_alpha=160,
            )
        cy += line_step

    # 왼쪽 흰색 세로선 포인트 (x=68px, 두께 5px, 2번째 줄 시작 ~ 3번째 줄 끝)
    if len(lines) >= 2:
        draw = ImageDraw.Draw(canvas)
        line2_y = title_top + line_step
        last_y = title_top + (len(lines) - 1) * line_step
        line2_bbox = draw.textbbox((COVER_TYPE_B_TEXT_X, line2_y), lines[1], font=f_title)
        last_bbox = draw.textbbox((COVER_TYPE_B_TEXT_X, last_y), lines[-1], font=f_title)
        bar_top = line2_bbox[1]
        bar_bottom = last_bbox[3]
        draw.rectangle(
            [COVER_TYPE_B_BAR_X, bar_top, COVER_TYPE_B_BAR_X + COVER_TYPE_B_BAR_W - 1, bar_bottom],
            fill=WHITE,
        )

    # 맨 아래 대칭 점선 바 (type_a 동일)
    left_label, right_label = _resolve_footer_labels(slide, bible, cfg)
    _draw_symmetry_footer(canvas, mg_path, left_label, right_label, center_y=footer_y, pad_x=64)

    return canvas.convert("RGB")


def _render_cover_type_c(
    bg: Image.Image,
    slide: dict,
    bible: dict,
    mg_path: Path,
    cfg: dict,
) -> Image.Image:
    """타입 C 표지 카드 (인용구/발언형: 여는 따옴표 110px + 66px 고정 흰색 발언 2~3줄 + 발언자 36px, 1080x1350 4:5 고정)."""
    title_text = _strip_markup(slide.get("headline") or bible.get("title") or "")
    lines = [ln.strip().strip('"\'“”') for ln in title_text.splitlines() if ln.strip()][:3]
    speaker_raw = _strip_markup(str(slide.get("quote_speaker") or bible.get("quote_speaker") or "")).strip()

    f_quote = _load_pretendard("Bold", COVER_TYPE_C_FONT_SIZE)
    f_qmark = _load_pretendard("ExtraBold", COVER_TYPE_C_QUOTE_MARK_SIZE)
    f_speaker = _load_pretendard("SemiBold", COVER_TYPE_C_SPEAKER_SIZE)
    print(f"[TYPE_C] 적용된 폰트 크기: {COVER_TYPE_C_FONT_SIZE}px | 발언자: {speaker_raw or '(없음)'}")

    cat_key = str(bible.get("category") or "").strip().lower()
    accent_color = COVER_TYPE_B_ACCENT_MAP.get(cat_key, COVER_TYPE_B_DEFAULT_ACCENT)

    line_step = int(round(f_quote.size * COVER_TYPE_C_LINE_HEIGHT))
    quote_block_h = (len(lines) * line_step - (line_step - f_quote.size)) if lines else 0
    speaker_h = f_speaker.size if speaker_raw else 0
    speaker_total_h = (COVER_TYPE_C_SPEAKER_GAP + speaker_h) if speaker_raw else 0

    footer_y = 1265
    block_bottom = 1164
    quote_top = block_bottom - speaker_total_h - quote_block_h
    qmark_top = quote_top - int(COVER_TYPE_C_QUOTE_MARK_SIZE * 0.78)

    desired_start_y = qmark_top - 220
    grad_start_ratio = min(0.54, max(0.32, desired_start_y / CARD_H))
    canvas = _apply_bottom_gradient(bg, start_ratio=grad_start_ratio, max_alpha=235)
    canvas = _apply_subtle_top_scrim(canvas, height=130, max_alpha=90)

    # 우측 상단 사진 출처 표기
    _draw_top_right_credit(canvas, slide)

    # 여는 따옴표(“) — 분야별 포인트 컬러, 약 110px
    _draw_shadow_text(
        canvas,
        (COVER_TYPE_C_X - 4, qmark_top),
        "“",
        f_qmark,
        accent_color,
        shadow_offset=(0, 3),
        shadow_blur=8,
        shadow_alpha=155,
    )

    # 본문 발언 — Pretendard Bold 66px 고정, 순백색 #FFFFFF, 왼쪽 정렬(x=68px)
    cy = quote_top
    for ln in lines:
        _draw_shadow_text(
            canvas,
            (COVER_TYPE_C_X, cy),
            ln,
            f_quote,
            WHITE,
            shadow_offset=(0, 3),
            shadow_blur=8,
            shadow_alpha=165,
        )
        cy += line_step

    # 발언자 표기 — 발언 바로 아래 28px 간격, Pretendard SemiBold 36px, 분야별 포인트 컬러
    if speaker_raw:
        sp_label = speaker_raw if speaker_raw.startswith("—") else f"— {speaker_raw}"
        sp_y = quote_top + quote_block_h + COVER_TYPE_C_SPEAKER_GAP
        _draw_shadow_text(
            canvas,
            (COVER_TYPE_C_X, sp_y),
            sp_label,
            f_speaker,
            accent_color,
            shadow_offset=(0, 2),
            shadow_blur=6,
            shadow_alpha=150,
        )

    # 맨 아래 대칭 점선 바
    left_label, right_label = _resolve_footer_labels(slide, bible, cfg)
    _draw_symmetry_footer(canvas, mg_path, left_label, right_label, center_y=footer_y, pad_x=64)

    return canvas.convert("RGB")


def _render_cover_type_d(
    bg: Image.Image,
    slide: dict,
    bible: dict,
    mg_path: Path,
    cfg: dict,
) -> Image.Image:
    """타입 D 표지 카드 (속보/수치 배지형: B타입 3줄 레이아웃 그대로 + 좌상단 둥근 미니 배지, 1080x1350 4:5 고정)."""
    base_rgb = _render_cover_type_b(bg, slide, bible, mg_path, cfg)
    canvas = base_rgb.convert("RGBA")

    raw_badge = _strip_markup(str(slide.get("badge_text") or bible.get("badge_text") or "")).strip()
    if not raw_badge:
        raw_badge = "속보"
    badge_text = raw_badge[:8].strip()

    cat_key = str(bible.get("category") or "").strip().lower()
    accent_color = COVER_TYPE_B_ACCENT_MAP.get(cat_key, COVER_TYPE_B_DEFAULT_ACCENT)
    is_urgent = any(k in badge_text for k in ("속보", "단독"))
    bg_color = COVER_TYPE_D_URGENT_BG if is_urgent else accent_color
    fg_color = WHITE if is_urgent else COVER_TYPE_D_DARK_TEXT

    f_badge = _load_pretendard("Bold", COVER_TYPE_D_BADGE_FONT_SIZE)
    draw = ImageDraw.Draw(canvas)
    tb = draw.textbbox((0, 0), badge_text, font=f_badge)
    tw = tb[2] - tb[0]
    th = tb[3] - tb[1]
    pad_x, pad_y = 22, 12
    bx0, by0 = COVER_TYPE_D_BADGE_X, COVER_TYPE_D_BADGE_Y
    bx1, by1 = bx0 + tw + pad_x * 2, by0 + th + pad_y * 2

    # 은은한 배지 그림자
    sh_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh_layer)
    sd.rounded_rectangle([bx0, by0 + 3, bx1, by1 + 3], radius=12, fill=(0, 0, 0, 110))
    sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=6))
    canvas.alpha_composite(sh_layer)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=12, fill=bg_color)
    draw.text((bx0 + pad_x - tb[0], by0 + pad_y - tb[1]), badge_text, font=f_badge, fill=fg_color)
    print(f"[TYPE_D] 배지 적용: '{badge_text}' (긴급레드={is_urgent})")

    return canvas.convert("RGB")


def _render_body(
    slide: dict,
    bible: dict,
    base_dir: Path,
    mg_path: Path,
    idx: int,
    card_w: int = CARD_W,
    card_h: int = CARD_H,
) -> Image.Image:
    """중간 본문 카드 (magazine_body / image_only, 1080x1350 4:5 고정) — 글씨가 없으면 무그라데이션 순수 사진 출력."""
    bg, _, _ = _load_slide_background_with_mode(
        slide, base_dir, fallback_idx=idx, card_w=CARD_W, card_h=CARD_H
    )

    raw_hl = _strip_markup(slide.get("headline") or "").strip()
    raw_sub = _strip_markup(slide.get("subtext") or slide.get("body") or "").strip()
    if not raw_sub and "\n" in raw_hl:
        parts = [p.strip() for p in raw_hl.split("\n") if p.strip()]
        if len(parts) >= 2:
            raw_hl = parts[0]
            raw_sub = " ".join(parts[1:])
    elif not raw_sub and len(raw_hl) > 36 and ". " in raw_hl:
        first_s, rest_s = raw_hl.split(". ", 1)
        if rest_s.strip():
            raw_hl = first_s.strip() + "."
            raw_sub = rest_s.strip()

    title_text = " ".join(raw_hl.split())
    body_text = " ".join(raw_sub.split())

    # 글씨 없는 순수 사진 카드(Photo-Only): 하단 그라데이션 및 하단 로고 모두 생략하고 원본 사진 유지 (우측 상단 ©출처만 유지)
    if not title_text and not body_text:
        canvas = bg.convert("RGBA")
        _draw_top_right_credit(canvas, slide)
        return canvas.convert("RGB")

    pad_x = 70
    max_w = 940  # x: 70 ~ 1010px

    # 본문 소제목(ExtraBold 50px) & 본문(Regular 35px) 영구 고정 — 자동 축소 금지, 하단 밀착
    f_title = _load_pretendard("ExtraBold", BODY_TITLE_FONT_SIZE)
    f_body = _load_pretendard("Regular", BODY_TEXT_FONT_SIZE)
    measure_draw = ImageDraw.Draw(bg)

    body_lines = _wrap_lines(measure_draw, body_text, f_body, max_w, max_lines=None) if body_text else []
    body_step = int(round(f_body.size * BODY_LINE_HEIGHT))
    body_block_h = len(body_lines) * body_step - (body_step - f_body.size) if body_lines else 0

    title_lines = _wrap_lines(measure_draw, title_text, f_title, max_w, max_lines=None) if title_text else []
    title_step = int(round(f_title.size * 1.26))
    title_block_h = len(title_lines) * title_step - (title_step - f_title.size) if title_lines else 0

    mini_y = 1295
    body_bottom = 1230
    body_top = body_bottom - body_block_h
    title_y = (body_top - BODY_TITLE_GAP - title_block_h) if body_lines else (body_bottom - title_block_h - 10)

    desired_start_y = title_y - 240
    grad_start_ratio = min(0.50, max(0.25, desired_start_y / CARD_H))
    canvas = _apply_bottom_gradient(bg, start_ratio=grad_start_ratio, max_alpha=235)
    canvas = _apply_subtle_top_scrim(canvas, height=130, max_alpha=85)

    # 좌측 상단 로고는 넣지 않고 우측 상단 출처 표기만 유지
    _draw_top_right_credit(canvas, slide)

    ty = title_y
    for tln in title_lines:
        _draw_shadow_text(canvas, (pad_x, ty), tln, f_title, WHITE, shadow_offset=(0, 2), shadow_blur=8, shadow_alpha=135)
        ty += title_step

    cy = body_top
    for ln in body_lines:
        _draw_shadow_text(canvas, (pad_x, cy), ln, f_body, BODY_COL, shadow_offset=(0, 2), shadow_blur=6, shadow_alpha=125)
        cy += body_step

    mini_sz = 36
    safe_mini_y = max(mini_y, body_bottom + 34 + mini_sz // 2)
    safe_mini_y = min(CARD_H - 26, safe_mini_y)
    _paste_logo_scaled(
        canvas,
        mg_path,
        target_w=mini_sz,
        target_h=mini_sz,
        pos=(CARD_W // 2 - mini_sz // 2, safe_mini_y - mini_sz // 2),
        opacity=0.65,
    )

    return canvas.convert("RGB")


def _draw_cursor_arrow(canvas: Image.Image, tip_x: int, tip_y: int, size: int = 38) -> None:
    """4배 슈퍼샘플링으로 부드럽고 또렷한 흰색 마우스 커서 화살표 아이콘을 그립니다."""
    sc = 4
    w = int(size * sc)
    h = int(size * sc * 1.15)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # 깔끔한 화살표 커서 폴리곤 (정규화 좌표)
    pts = [
        (0.10 * w, 0.06 * h),
        (0.10 * w, 0.80 * h),
        (0.32 * w, 0.62 * h),
        (0.46 * w, 0.90 * h),
        (0.60 * w, 0.84 * h),
        (0.46 * w, 0.56 * h),
        (0.76 * w, 0.56 * h),
    ]
    # 은은한 그림자
    sh_pts = [(px + 2 * sc, py + 2 * sc) for px, py in pts]
    d.polygon(sh_pts, fill=(0, 0, 0, 95))
    # 얇은 어두운 외곽선 + 흰색 채우기
    d.polygon(pts, fill=(255, 255, 255, 255), outline=(28, 32, 42, 230))
    d.line(pts + [pts[0]], fill=(28, 32, 42, 230), width=max(2, int(1.6 * sc)))
    small = im.resize((size, int(round(size * 1.15))), Image.Resampling.LANCZOS)
    canvas.alpha_composite(small, (tip_x, tip_y))


def _render_ending(
    slide: dict,
    bible: dict,
    base_dir: Path,
    wm_path: Path,
    mg_path: Path,
    cfg: dict,
    card_w: int = CARD_W,
    card_h: int = CARD_H,
) -> Image.Image:
    """마지막 장: 45% 반투명 실루엣 배경 + 중앙 안쪽 투명 + 2px 흰색 테두리 팔로우 배지(transparent_outline) 엔딩 카드."""
    # 1. [영구 고정] 마지막 엔딩 카드 배경은 예외 없이 무조건 1번 표지(slide_01)와 동일한 사진만 사용
    slides_list = bible.get("slides", [])
    cover_slide = next((s for s in slides_list if s.get("index") == 1), slides_list[0] if slides_list else slide)
    bg_source = cover_slide if cover_slide else slide
    bg, _, _ = _load_slide_background_with_mode(
        bg_source, base_dir, fallback_idx=0, force_cover_only=True, card_w=card_w, card_h=card_h
    )
    bg = bg.filter(ImageFilter.GaussianBlur(radius=4))
    canvas = bg.convert("RGBA")
    tint = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 115))  # ~45% opacity
    canvas.alpha_composite(tint)

    draw = ImageDraw.Draw(canvas)
    editorial_mode = str(bible.get("editorial_mode") or "briefing").strip().lower()
    if editorial_mode == "tribute":
        from PIL import ImageEnhance
        canvas = ImageEnhance.Contrast(canvas.convert("L")).enhance(1.12).convert("RGBA")
        draw = ImageDraw.Draw(canvas)
        f_tr_main = _load_pretendard("ExtraBold", 54)
        f_tr_sub = _load_pretendard("Regular", 32)
        tr_title = "삼가 고인의 명복을 빕니다"
        tw = draw.textlength(tr_title, font=f_tr_main)
        _draw_shadow_text(canvas, ((CARD_W - tw) / 2, 560), tr_title, f_tr_main, WHITE, shadow_offset=(0, 3), shadow_blur=10, shadow_alpha=170)
        tr_sub = "스크린에 남긴 위대한 발자취를 기억하겠습니다."
        tsw = draw.textlength(tr_sub, font=f_tr_sub)
        _draw_shadow_text(canvas, ((CARD_W - tsw) / 2, 650), tr_sub, f_tr_sub, (225, 228, 236, 235), shadow_offset=(0, 2), shadow_blur=6, shadow_alpha=130)
        source_summary = _format_source_summary(bible, slide)
        if source_summary:
            f_src = _load_pretendard("Light", 22)
            sw = draw.textlength(source_summary, font=f_src)
            _draw_shadow_text(canvas, ((CARD_W - sw) / 2, 740), source_summary, f_src, (210, 214, 224, 210), shadow_offset=(0, 1), shadow_blur=4, shadow_alpha=100)
        bot_sz = 64
        _paste_logo_scaled(canvas, mg_path, target_h=bot_sz, pos=((card_w - bot_sz) // 2, 1230 - bot_sz // 2), opacity=0.65)
        return canvas.convert("RGB")

    # 2. 상단 마무리 문구 (y: 360 ~ 470px, 중앙 정렬, Pretendard 흰색 + 은은한 그림자)
    lead_text = _strip_markup(slide.get("ending_lead") or "").strip()
    if not lead_text:
        cat_key = str(bible.get("category") or "").lower()
        lead_text = {
            "entertainment": "새로운 소식",
            "sports": "뜨거운 현장 소식",
            "economy": "오늘의 핵심 이슈",
            "politics": "오늘의 핵심 이슈",
            "society": "오늘의 핵심 이슈",
            "culture": "영감이 되는 이야기",
        }.get(cat_key, "새로운 소식")
    prof = load_local_profile()
    channel_ko = prof.get("channel_name_ko") or cfg.get("channel_name_ko") or "내 채널"
    brand_ko_line = f"'{channel_ko}'과 함께 만나보세요."

    lead_y, main_y = 368, 424
    f_lead = _load_pretendard("Regular", 36)
    f_main = _load_pretendard("Bold", 44)
    lw1 = draw.textlength(lead_text, font=f_lead)
    _draw_shadow_text(canvas, ((CARD_W - lw1) / 2, lead_y), lead_text, f_lead, WHITE, shadow_offset=(0, 3), shadow_blur=8, shadow_alpha=125)
    lw2 = draw.textlength(brand_ko_line, font=f_main)
    _draw_shadow_text(canvas, ((CARD_W - lw2) / 2, main_y), brand_ko_line, f_main, WHITE, shadow_offset=(0, 3), shadow_blur=10, shadow_alpha=135)

    # 3. 중앙 투명 테두리 팔로우 배지 영구 고정 (transparent_outline: 540x104px, radius 14px, 투명 바탕 + 2px 흰색 테두리)
    rect_w, rect_h = 540, 104
    rect_x = (CARD_W - rect_w) // 2
    rect_y = 578
    rect_r = 14

    if canvas.mode != "RGBA":
        canvas = canvas.convert("RGBA")
    box_layer = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(box_layer)
    bd.rounded_rectangle(
        [rect_x, rect_y, rect_x + rect_w, rect_y + rect_h],
        radius=rect_r,
        fill=(0, 0, 0, 0),
        outline=(255, 255, 255, 240),
        width=2,
    )
    canvas.alpha_composite(box_layer)
    draw = ImageDraw.Draw(canvas)

    # 왼쪽: 흰색 라인 로고 channel_logo.png (58x58px)
    logo_sz = 58
    logo_x = rect_x + 26
    logo_y = rect_y + (rect_h - logo_sz) // 2
    _paste_logo_scaled(canvas, mg_path, target_h=logo_sz, pos=(logo_x, logo_y), opacity=1.0)

    # 공통 폰트
    f_badge_bold = _load_pretendard("Bold", 30)

    # 오른쪽: 파란색(#4A6CF7) 사각 버튼 (122x52px, radius 11px)
    btn_w, btn_h = 122, 52
    btn_x = rect_x + rect_w - btn_w - 24
    btn_y = rect_y + (rect_h - btn_h) // 2
    draw.rounded_rectangle([btn_x, btn_y, btn_x + btn_w, btn_y + btn_h], radius=11, fill=(74, 108, 247, 255))

    follow_txt = "팔로우"
    fb = draw.textbbox((0, 0), follow_txt, font=f_badge_bold)
    fw = fb[2] - fb[0]
    fh = fb[3] - fb[1]
    draw.text((btn_x + (btn_w - fw) / 2 - fb[0], btn_y + (btn_h - fh) / 2 - fb[1]), follow_txt, font=f_badge_bold, fill=(255, 255, 255, 255))

    # 가운데: 채널 브랜드명 (흰색 #FFFFFF, Pretendard Bold 30px)
    handle_txt = (
        prof.get("brand_label")
        or prof.get("channel_handle", "").lstrip("@")
        or "your_brand_name"
    )
    hb = draw.textbbox((0, 0), handle_txt, font=f_badge_bold)
    hw = hb[2] - hb[0]
    hh = hb[3] - hb[1]
    mid_left = logo_x + logo_sz + 14
    mid_right = btn_x - 14
    hx = mid_left + ((mid_right - mid_left) - hw) / 2 - hb[0]
    hy = rect_y + (rect_h - hh) / 2 - hb[1]
    _draw_shadow_text(canvas, (hx, hy), handle_txt, f_badge_bold, WHITE, shadow_offset=(0, 2), shadow_blur=4, shadow_alpha=110)

    # 버튼 오른쪽 아래 모서리에 작은 마우스 커서 화살표 아이콘
    _draw_cursor_arrow(canvas, btn_x + btn_w - 16, btn_y + btn_h - 11, size=32)

    # 4. 배지 아래 문구
    cta_y, src_y, bot_y = 755, 815, 1230

    cta_sub = "- 실시간 소식 받아보기 -"
    f_cta = _load_pretendard("Medium", 30)
    cw = draw.textlength(cta_sub, font=f_cta)
    _draw_shadow_text(canvas, ((CARD_W - cw) / 2, cta_y), cta_sub, f_cta, WHITE, shadow_offset=(0, 2), shadow_blur=6, shadow_alpha=120)

    # 그 아래 연한 회백색 기사 출처 요약
    source_summary = _format_source_summary(bible, slide)
    if source_summary:
        f_src = _load_pretendard("Light", 22)
        sw = draw.textlength(source_summary, font=f_src)
        _draw_shadow_text(canvas, ((CARD_W - sw) / 2, src_y), source_summary, f_src, (230, 232, 238, 215), shadow_offset=(0, 1), shadow_blur=4, shadow_alpha=100)

    # 5. 맨 아래 중앙 로고
    bot_sz = 64
    _paste_logo_scaled(
        canvas,
        mg_path,
        target_h=bot_sz,
        pos=((card_w - bot_sz) // 2, bot_y - bot_sz // 2),
        opacity=0.65,
    )

    return canvas.convert("RGB")


def render_magazine_fullbleed_slide(
    slide: dict,
    bible: dict,
    total_slides: int,
    base_dir: Path,
) -> Image.Image:
    """
    magazine_fullbleed 테마의 슬라이드 1장을 렌더링합니다.
    layout 지정값이 없어도 index와 total_slides에 따라 자동으로
    1장=magazine_cover, 마지막 장(2장 이상)=magazine_ending, 중간=magazine_body로 결정합니다.
    """
    log_font_check()
    cfg = logo_generator.load_channel_config()
    render_cfg = bible.get("render", {})
    wm_path, mg_path = logo_generator.ensure_logos(
        wordmark_left=(
            "" if render_cfg.get("wordmark_left", "").strip().lower() in ("", "news")
            else render_cfg.get("wordmark_left", "")
        ),
        wordmark_right=(
            "" if render_cfg.get("wordmark_right", "").strip().lower() in ("", "brief")
            else render_cfg.get("wordmark_right", "")
        ),
        initials=(
            "" if render_cfg.get("initials", "").strip().upper() in ("", "NB")
            else render_cfg.get("initials", "")
        ),
    )

    idx = int(slide.get("index", 1))

    # 1~9장 어떤 장수·구버전 layout 이름이 들어와도 항상 [표지 + 본문들 + 엔딩] 구조 강제
    if idx == 1:
        layout = "magazine_cover"
    elif total_slides >= 2 and idx == total_slides:
        layout = "magazine_ending"
    else:
        layout = "magazine_body"

    if layout == "magazine_cover":
        return _render_cover(slide, bible, base_dir, wm_path, mg_path, cfg, card_w=CARD_W, card_h=CARD_H)
    if layout == "magazine_ending":
        return _render_ending(slide, bible, base_dir, wm_path, mg_path, cfg, card_w=CARD_W, card_h=CARD_H)
    return _render_body(slide, bible, base_dir, mg_path, idx, card_w=CARD_W, card_h=CARD_H)
