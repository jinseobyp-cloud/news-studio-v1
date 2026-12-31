#!/usr/bin/env python3
"""
reels_renderer.py — news-reels-v1 순수 Pillow + fonttools + OpenCV + FFmpeg 9:16 렌더링 엔진
- MoviePy / ffmpeg-python 등 무거운 래퍼 라이브러리 없이 순수 Pillow + rawvideo pipe로만 동작합니다.
- 출력 규격: 1080x1920, 30fps, H.264 (yuv420p, +faststart, bt709).
- 안전구역: 상단 y>=220px, 하단 자막 y<=1380px, 우측 UI 회피 x<=900px, 3:4 프로필 그리드 y:240~1680px.
"""

import gc
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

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
CAROUSEL_FONTS_DIR = DEFAULT_CAROUSEL_ROOT / "assets" / "fonts"

REELS_W = 1080
REELS_H = 1920
SAFE_TOP_Y = 220
SAFE_BOTTOM_Y = 1380
SAFE_RIGHT_X = 900
GRID_34_TOP_Y = 240
GRID_34_BOTTOM_Y = 1680
TEXT_LEFT_X = 70
TEXT_MAX_W = 820  # x: 70 ~ 890px (우측 릴스 버튼 침범 방지)
CREDIT_Y = 235

COVER_LEFT_X = 64
COVER_MAX_W = 840  # x: 64 ~ 904px (우측 릴스 버튼 침범 방지)
COVER_FONT_SIZE = 98
COVER_MIN_FONT_SIZE = 90
COVER_LINE_HEIGHT = 1.18
COVER_BAR_Y = 1335

BODY_TITLE_FONT_SIZE = 50
BODY_TEXT_FONT_SIZE = 35
BODY_LINE_HEIGHT = 1.48
BODY_TITLE_GAP = 22
BODY_BOTTOM_LIMIT_Y = 1320
BODY_MINI_LOGO_Y = 1355

WHITE = (255, 255, 255, 255)
BODY_COL = (242, 242, 245, 255)        # #F2F2F5
MUTED_WHITE = (255, 255, 255, 195)
SYM_LINE_COL = (255, 255, 255, 135)

COLOR_MAP: Dict[str, Tuple[int, int, int, int]] = {
    "base": WHITE,
    "g": (255, 212, 71, 255),   # 골드 #FFD447
    "r": (255, 77, 79, 255),    # 레드 #FF4D4F
    "b": (77, 163, 255, 255),   # 블루 #4DA3FF
}

_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}
_FONT_CMAP_CACHE: Dict[str, set] = {}
_FACE_CASCADES: Optional[Tuple[cv2.CascadeClassifier, cv2.CascadeClassifier]] = None


def _get_cascades() -> Tuple[cv2.CascadeClassifier, cv2.CascadeClassifier]:
    global _FACE_CASCADES
    if _FACE_CASCADES is None:
        frontal = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        profile = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
        _FACE_CASCADES = (frontal, profile)
    return _FACE_CASCADES


def _detect_faces(img: Image.Image) -> List[Tuple[int, int, int, int]]:
    """OpenCV Haar Cascade로 얼굴 영역 [(x, y, w, h), ...]을 반환합니다."""
    rgb = np.array(img.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    min_dim = max(28, int(round(min(w, h) * 0.05)))
    frontal, profile = _get_cascades()
    boxes: List[Tuple[int, int, int, int]] = []

    if not frontal.empty():
        for (x, y, fw, fh) in frontal.detectMultiScale(gray, 1.1, 5, minSize=(min_dim, min_dim)):
            boxes.append((int(x), int(y), int(fw), int(fh)))
    if not profile.empty():
        for (x, y, fw, fh) in profile.detectMultiScale(gray, 1.1, 5, minSize=(min_dim, min_dim)):
            boxes.append((int(x), int(y), int(fw), int(fh)))
        flipped = cv2.flip(gray, 1)
        for (fx, y, fw, fh) in profile.detectMultiScale(flipped, 1.1, 5, minSize=(min_dim, min_dim)):
            boxes.append((int(w - fx - fw), int(y), int(fw), int(fh)))

    boxes.sort(key=lambda b: b[2] * b[3], reverse=True)
    return boxes


def _verify_font_has_korean(font_path: Path) -> bool:
    """fontTools로 폰트에 한글 글리프가 포함되어 있는지 확인합니다."""
    key = str(font_path)
    if key not in _FONT_CMAP_CACHE:
        try:
            tt = TTFont(key, fontNumber=0)
            cmap = tt.getBestCmap() or {}
            _FONT_CMAP_CACHE[key] = set(cmap.keys())
            tt.close()
        except Exception:
            _FONT_CMAP_CACHE[key] = set()
    return ord("가") in _FONT_CMAP_CACHE[key]


def load_pretendard(weight: str, size: int) -> ImageFont.FreeTypeFont:
    """news-carousel-v1/assets/fonts/의 Pretendard를 우선 탐색해 로드합니다."""
    cache_key = (weight, size)
    if cache_key in _FONT_CACHE:
        return _FONT_CACHE[cache_key]

    candidates = [
        CAROUSEL_FONTS_DIR / f"Pretendard-{weight}.otf",
        CAROUSEL_FONTS_DIR / ("Pretendard-Bold.otf" if weight in ("ExtraBold", "Bold", "SemiBold") else "Pretendard-Regular.otf"),
        Path(r"C:\Windows\Fonts\malgunbd.ttf") if weight in ("ExtraBold", "Bold", "SemiBold") else Path(r"C:\Windows\Fonts\malgun.ttf"),
    ]
    for cand in candidates:
        if cand.exists() and _verify_font_has_korean(cand):
            font = ImageFont.truetype(str(cand), size)
            _FONT_CACHE[cache_key] = font
            return font

    font = ImageFont.load_default()
    _FONT_CACHE[cache_key] = font
    return font


def _strip_emojis(text: str) -> str:
    """Pretendard 폰트가 지원하지 않는 이모지/기호를 제거해 □ 네모 깨짐을 방지합니다."""
    if not text:
        return ""
    emoji_pattern = re.compile(
        "["
        "\U0001F1E0-\U0001F1FF"
        "\U0001F300-\U0001F5FF"
        "\U0001F600-\U0001F64F"
        "\U0001F680-\U0001F6FF"
        "\U0001F700-\U0001F77F"
        "\U0001F780-\U0001F7FF"
        "\U0001F800-\U0001F8FF"
        "\U0001F900-\U0001F9FF"
        "\U0001FA00-\U0001FAFF"
        "\U00002600-\U000027BF"
        "\U0000FE00-\U0000FE0F"
        "\U0000200D"
        "]+",
        flags=re.UNICODE,
    )
    cleaned = emoji_pattern.sub("", text)
    return re.sub(r" {2,}", " ", cleaned).strip()


def parse_highlight_tokens(text: str) -> List[Tuple[str, str]]:
    """
    {단어}, {g:단어}, {r:단어}, {b:단어}, [[단어]] 문법을 (텍스트, 색상키) 리스트로 파싱합니다.
    """
    if not text:
        return []
    text = _strip_emojis(text)
    # [[단어]] -> {g:단어} 호환 변환
    normalized = re.sub(r"\[\[([^\]]+)\]\]", r"{g:\1}", text)
    segs: List[Tuple[str, str]] = []
    pos = 0
    for m in re.finditer(r"\{(?:([rgbg]):)?([^}]+)\}", normalized):
        if m.start() > pos:
            segs.append((normalized[pos:m.start()], "base"))
        tag = (m.group(1) or "g").lower()
        if tag not in COLOR_MAP:
            tag = "g"
        segs.append((m.group(2), tag))
        pos = m.end()
    if pos < len(normalized):
        segs.append((normalized[pos:], "base"))
    return segs


def wrap_colored_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
) -> List[List[Tuple[str, str]]]:
    """강조 색상을 유지한 채 공백/음절 단위로 줄바꿈합니다."""
    out_lines: List[List[Tuple[str, str]]] = []
    for raw in text.split("\n"):
        segs = parse_highlight_tokens(raw)
        tokens: List[Tuple[str, str]] = []
        for s_txt, c_key in segs:
            for part in re.split(r"(\s+)", s_txt):
                if part:
                    tokens.append((part, c_key))
        cur: List[Tuple[str, str]] = []
        cur_w = 0.0
        for tok, ck in tokens:
            tw = draw.textlength(tok, font=font)
            if tok.isspace() and not cur:
                continue
            if cur and (cur_w + tw) > max_w and not tok.isspace():
                while cur and cur[-1][0].isspace():
                    cur.pop()
                out_lines.append(cur)
                cur = [(tok, ck)]
                cur_w = tw
            elif tw > max_w and not tok.isspace():
                # 긴 단어 음절 단위 분할
                for ch in tok:
                    cw = draw.textlength(ch, font=font)
                    if cur and (cur_w + cw) > max_w:
                        out_lines.append(cur)
                        cur = [(ch, ck)]
                        cur_w = cw
                    else:
                        cur.append((ch, ck))
                        cur_w += cw
            else:
                cur.append((tok, ck))
                cur_w += tw
        if cur:
            while cur and cur[-1][0].isspace():
                cur.pop()
            if cur:
                out_lines.append(cur)
    return out_lines


def _draw_shadow_text(
    canvas: Image.Image,
    xy: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int, int],
    shadow_offset: Tuple[int, int] = (0, 3),
    shadow_blur: int = 8,
    shadow_alpha: int = 165,
    stroke_width: int = 0,
    stroke_fill: Tuple[int, int, int, int] = (0, 0, 0, 210),
) -> None:
    text = _strip_emojis(text)
    if not text:
        return
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    sx, sy = xy[0] + shadow_offset[0], xy[1] + shadow_offset[1]
    ld.text((sx, sy), text, font=font, fill=(0, 0, 0, shadow_alpha), stroke_width=stroke_width, stroke_fill=(0, 0, 0, shadow_alpha))
    if shadow_blur > 0:
        layer = layer.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
    canvas.alpha_composite(layer)
    draw = ImageDraw.Draw(canvas)
    draw.text(xy, text, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill if stroke_width > 0 else None)


def _draw_colored_lines(
    canvas: Image.Image,
    lines: List[List[Tuple[str, str]]],
    start_x: int,
    start_y: int,
    font: ImageFont.FreeTypeFont,
    line_gap: int = 12,
    line_step: Optional[int] = None,
    center_in_w: Optional[int] = None,
    base_color: Optional[Tuple[int, int, int, int]] = None,
) -> int:
    """색상 강조 텍스트 줄들을 캔버스에 그리고, 마지막 줄 아래 Y좌표를 반환합니다."""
    if not lines:
        return start_y
    draw = ImageDraw.Draw(canvas)
    bbox = draw.textbbox((0, 0), "가Ag", font=font)
    glyph_h = bbox[3] - bbox[1]
    step_y = line_step if line_step is not None else (glyph_h + line_gap)

    # 1패스: 은은한 드롭 섀도우 레이어
    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    y = start_y
    line_positions: List[Tuple[float, int, List[Tuple[str, str]]]] = []
    for line in lines:
        total_w = sum(draw.textlength(t, font=font) for t, _ in line)
        x = start_x + ((center_in_w - total_w) / 2.0 if center_in_w else 0.0)
        line_positions.append((x, y, line))
        cx = x
        for tok, _ in line:
            sd.text((cx, y + 3), tok, font=font, fill=(0, 0, 0, 155))
            cx += draw.textlength(tok, font=font)
        y += step_y

    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=7))
    canvas.alpha_composite(shadow_layer)

    # 2패스: 본문 텍스트
    draw = ImageDraw.Draw(canvas)
    for x, ly, line in line_positions:
        cx = x
        for tok, ck in line:
            col = (base_color if (ck == "base" and base_color is not None) else COLOR_MAP.get(ck, COLOR_MAP["base"]))
            draw.text((cx, ly), tok, font=font, fill=col)
            cx += draw.textlength(tok, font=font)
    return y


def _make_ambient_blur_bg(source: Image.Image, size: Tuple[int, int] = (REELS_W, REELS_H), brightness: float = 0.44, blur_radius: float = 28.0) -> Image.Image:
    """artwork-shorts 방식의 ambient_blur_bg 풀블리드 배경을 생성합니다."""
    w, h = size
    sw, sh = source.size
    scale = max(w / max(1, sw), h / max(1, sh))
    rw, rh = max(w, round(sw * scale)), max(h, round(sh * scale))
    resized = source.convert("RGB").resize((rw, rh), Image.Resampling.LANCZOS)
    x0, y0 = (rw - w) // 2, (rh - h) // 2
    cropped = resized.crop((x0, y0, x0 + w, y0 + h))
    blurred = cropped.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    return ImageEnhance.Brightness(blurred).enhance(brightness)


_SCRIM_CACHE: Dict[Tuple[int, int, int, int, int], Image.Image] = {}


def _apply_bottom_scrim(canvas: Image.Image, y_start: int = int(REELS_H * 0.42), y_end: int = REELS_H, max_alpha: int = 245) -> None:
    """자막 가독성을 위한 부드러운 선형 하단 어둠 스크림(y=42%~100%, 바닥 alpha 245)을 합성합니다."""
    key = (canvas.width, canvas.height, y_start, y_end, max_alpha)
    scrim = _SCRIM_CACHE.get(key)
    if scrim is None:
        h = canvas.height
        grad = np.zeros((h, 1, 4), dtype=np.uint8)
        for y in range(max(0, y_start), min(h, y_end)):
            t = (y - y_start) / max(1, (y_end - y_start))
            grad[y, 0, 3] = int(round(max_alpha * t))
        for y in range(min(h, y_end), h):
            grad[y, 0, 3] = max_alpha
        scrim = Image.fromarray(np.repeat(grad, canvas.width, axis=1), mode="RGBA")
        _SCRIM_CACHE[key] = scrim
    canvas.alpha_composite(scrim)


def _affine_zoom_crop(
    source: Image.Image,
    out_w: int,
    out_h: int,
    center_x_norm: float,
    center_y_norm: float,
    zoom: float,
) -> Image.Image:
    """Pillow AFFINE 변환을 이용해 서브픽셀 지터 없이 부드러운 줌/패닝 크롭을 수행합니다."""
    sw, sh = source.size
    base_scale = max(out_w / max(1, sw), out_h / max(1, sh))
    eff_scale = base_scale * zoom
    view_w = out_w / eff_scale
    view_h = out_h / eff_scale

    cx = max(view_w / 2.0, min(sw - view_w / 2.0, center_x_norm * sw))
    cy = max(view_h / 2.0, min(sh - view_h / 2.0, center_y_norm * sh))
    x0 = cx - view_w / 2.0
    y0 = cy - view_h / 2.0

    inv_scale = 1.0 / eff_scale
    matrix = (inv_scale, 0.0, x0, 0.0, inv_scale, y0)
    src_rgb = source if source.mode == "RGB" else source.convert("RGB")
    return src_rgb.transform(
        (out_w, out_h),
        Image.Transform.AFFINE,
        matrix,
        resample=Image.Resampling.BICUBIC,
    )


def _round_corners(img: Image.Image, radius: int) -> Image.Image:
    rgba = img.convert("RGBA")
    mask = Image.new("L", rgba.size, 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, rgba.width, rgba.height], radius=radius, fill=255)
    rgba.putalpha(mask)
    return rgba


def _auto_trim_borders(
    im: Image.Image,
    max_trim_ratio: float = 0.45,
    min_remain_px: int = 200,
) -> Image.Image:
    """원본 이미지 상·하·좌·우 가장자리의 단색 흰색/회색/검은색 여백(테두리)을 자동 제거합니다."""
    rgb = im.convert("RGB")
    arr = np.array(rgb, dtype=np.float32)
    h, w = arr.shape[:2]
    if h < min_remain_px or w < min_remain_px:
        return rgb

    def _is_border_line(line: np.ndarray) -> bool:
        std_val = float(line.std())
        mean_val = float(line.mean())
        ch_means = line.mean(axis=0)
        chroma = float(ch_means.max() - ch_means.min())
        if mean_val >= 232.0 and std_val <= 14.0 and chroma <= 20.0:
            return True
        if std_val <= 6.5 and chroma <= 12.0:
            return True
        if mean_val <= 16.0 and std_val <= 8.0 and chroma <= 12.0:
            return True
        return False

    top = 0
    max_top = int(h * max_trim_ratio)
    while top < max_top and (h - top) > min_remain_px and _is_border_line(arr[top]):
        top += 1

    bottom = h
    max_bot = int(h * max_trim_ratio)
    while (h - bottom) < max_bot and (bottom - top) > min_remain_px and _is_border_line(arr[bottom - 1]):
        bottom -= 1

    left = 0
    max_left = int(w * max_trim_ratio)
    while left < max_left and (w - left) > min_remain_px and _is_border_line(arr[top:bottom, left]):
        left += 1

    right = w
    max_right = int(w * max_trim_ratio)
    while (w - right) < max_right and (right - left) > min_remain_px and _is_border_line(arr[top:bottom, right - 1]):
        right -= 1

    if top > 0 or bottom < h or left > 0 or right < w:
        return rgb.crop((left, top, right, bottom))
    return rgb


def _apply_tribute_monochrome(img: Image.Image, contrast: float = 1.12) -> Image.Image:
    """Tribute(추모) 모드 전용 차분한 흑백 + 미세 대비 강조 필터."""
    gray = img.convert("L").convert("RGB")
    return ImageEnhance.Contrast(gray).enhance(contrast)


def _decide_cut_layout(source: Image.Image) -> Dict[str, Any]:
    """
    사진 비율 및 얼굴 위치를 분석해 전 컷 풀블리드(Full-Bleed) 레이아웃 모드를 결정합니다.
    - 작은 둥근 액자(ambient_magazine) 및 휑한 검은 여백(cinematic_letterbox) 모두 폐기!
    - (1) 세로/정방형(sw/sh <= 1.05): 9:16 portrait_fullbleed + 얼굴 중심 Ken Burns 줌
    - (2) 가로/와이드(sw/sh > 1.05): 9:16 세로 높이에 맞춰 화면을 빈 여백 없이 꽉 채운 상태에서
      좌우로 부드럽게 흐르는 시네마틱 패닝(cinematic_pan)으로 통일
    """
    sw, sh = source.size
    aspect = sw / max(1, sh)
    upscale_9x16 = max(REELS_W / max(1, sw), REELS_H / max(1, sh))

    faces = _detect_faces(source)
    if faces:
        fx, fy, fw, fh = faces[0]
        cx_norm = (fx + fw * 0.5) / max(1, sw)
        cy_norm = (fy + fh * 0.42) / max(1, sh)
    else:
        cx_norm, cy_norm = 0.5, 0.45

    mode = "cinematic_pan" if aspect > 1.05 else "portrait_fullbleed"

    return {
        "mode": mode,
        "cx_norm": cx_norm,
        "cy_norm": cy_norm,
        "upscale": round(upscale_9x16, 2),
        "faces_count": len(faces),
        "face_box": faces[0] if faces else None,
    }


def _paste_logo_scaled(
    canvas: Image.Image,
    logo_path: Path,
    target_h: int,
    center_xy: Tuple[int, int],
    opacity: float = 0.98,
) -> Tuple[int, int]:
    """채널 로고를 비율 유지하여 중앙 정렬로 합성하고 (w, h)를 반환합니다."""
    if not logo_path or not logo_path.exists():
        return (target_h, target_h)
    try:
        lg = Image.open(logo_path).convert("RGBA")
        lw, lh = lg.size
        target_w = max(1, int(round(lw * (target_h / max(1, lh)))))
        lg = lg.resize((target_w, target_h), Image.Resampling.LANCZOS)
        if opacity < 1.0:
            r, g, b, a = lg.split()
            a = a.point(lambda v: int(round(v * opacity)))
            lg = Image.merge("RGBA", (r, g, b, a))
        px = int(round(center_xy[0] - target_w / 2))
        py = int(round(center_xy[1] - target_h / 2))
        canvas.alpha_composite(lg, (px, py))
        return (target_w, target_h)
    except Exception:
        return (target_h, target_h)


def _draw_dotted_line(
    draw: ImageDraw.ImageDraw,
    x0: float,
    x1: float,
    y: float,
    step: float = 10.5,
    radius: float = 1.5,
    fill: Tuple[int, int, int, int] = SYM_LINE_COL,
) -> None:
    if x1 <= x0 + step:
        return
    cx = x0
    while cx <= x1:
        draw.ellipse([cx - radius, y - radius, cx + radius, y + radius], fill=fill)
        cx += step


def _draw_symmetry_footer(
    canvas: Image.Image,
    logo_path: Path,
    left_label: str,
    right_label: str,
    center_y: int = COVER_BAR_Y,
    left_x: int = TEXT_LEFT_X,
    right_x: int = TEXT_LEFT_X + TEXT_MAX_W,
) -> None:
    """
    표지 하단 대칭 바 (y = 1335px, x: 70 ~ 890px 안전구역 준수):
    [brand_label] ····· [channel_logo.png] ····· [소문자 카테고리]
    """
    draw = ImageDraw.Draw(canvas)
    f_label = load_pretendard("Regular", 25)

    center_x = (left_x + right_x) // 2  # 480px (70~890 정중앙)
    sym_h = 54
    sw, _sh = _paste_logo_scaled(canvas, logo_path, target_h=sym_h, center_xy=(center_x, center_y), opacity=0.98)
    sym_left = center_x - sw / 2
    sym_right = center_x + sw / 2

    l_bbox = draw.textbbox((0, 0), left_label, font=f_label)
    l_w = l_bbox[2] - l_bbox[0]
    l_h = l_bbox[3] - l_bbox[1]
    l_px = left_x - l_bbox[0]
    l_py = center_y - l_h / 2 - l_bbox[1]
    draw.text((l_px, l_py), left_label, font=f_label, fill=MUTED_WHITE)

    r_bbox = draw.textbbox((0, 0), right_label, font=f_label)
    r_w = r_bbox[2] - r_bbox[0]
    r_h = r_bbox[3] - r_bbox[1]
    r_px = right_x - r_w - r_bbox[0]
    r_py = center_y - r_h / 2 - r_bbox[1]
    draw.text((r_px, r_py), right_label, font=f_label, fill=MUTED_WHITE)

    gap = 20
    dot_y = center_y + 1
    _draw_dotted_line(draw, left_x + l_w + gap, sym_left - gap, dot_y, step=10.5, radius=1.5)
    _draw_dotted_line(draw, sym_right + gap, right_x - r_w - gap, dot_y, step=10.5, radius=1.5)


def _build_static_overlay_for_cut(
    cut: Dict[str, Any],
    profile: Dict[str, str],
    is_preroll: bool = False,
) -> Tuple[Image.Image, bool]:
    """
    컷의 정적 타이포그래피 오버레이를 투명 RGBA 레이어로 미리 생성합니다.
    반환: (overlay_rgba, has_text_or_scrim)
    """
    overlay = Image.new("RGBA", (REELS_W, REELS_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    role = cut.get("role", "body")
    credit = str(cut.get("photo_credit") or "").strip()
    headline = str(cut.get("headline") or "").strip()
    subtext = str(cut.get("subtext") or "").strip()

    # 우측 상단 ©사진 출처만 유지 (y = 235px, 외곽선 없이 은은한 드롭 섀도우)
    if credit and not is_preroll:
        f_credit = load_pretendard("SemiBold", 24)
        cw = draw.textlength(credit, font=f_credit)
        cx = SAFE_RIGHT_X - cw
        _draw_shadow_text(
            overlay, (cx, CREDIT_Y), credit, f_credit,
            (255, 255, 255, 235), shadow_offset=(0, 2), shadow_blur=6, shadow_alpha=170,
            stroke_width=0,
        )

    logo_path = Path(str(profile.get("logo_path") or ""))
    brand_label = str(profile.get("brand_label") or profile.get("channel_handle", "").lstrip("@") or "news_reels").strip()
    cat_label = str(cut.get("category") or "news").strip().lower()

    if role == "loop_hook":
        f_hl = load_pretendard("ExtraBold", COVER_FONT_SIZE)
        hl_step = int(round(COVER_FONT_SIZE * COVER_LINE_HEIGHT))
        lines = wrap_colored_text(draw, headline, f_hl, TEXT_MAX_W)[:3]
        hl_h = len(lines) * hl_step
        sub_h = (int(round(BODY_TEXT_FONT_SIZE * BODY_LINE_HEIGHT)) + BODY_TITLE_GAP) if subtext else 0
        start_y = max(SAFE_TOP_Y + 80, BODY_BOTTOM_LIMIT_Y - hl_h - sub_h)
        next_y = _draw_colored_lines(overlay, lines, TEXT_LEFT_X, start_y, f_hl, line_step=hl_step, base_color=WHITE)
        if subtext:
            f_sub = load_pretendard("Regular", BODY_TEXT_FONT_SIZE)
            sub_lines = wrap_colored_text(draw, subtext, f_sub, TEXT_MAX_W)[:1]
            sub_step = int(round(BODY_TEXT_FONT_SIZE * BODY_LINE_HEIGHT))
            _draw_colored_lines(overlay, sub_lines, TEXT_LEFT_X, next_y + BODY_TITLE_GAP - 12, f_sub, line_step=sub_step, base_color=BODY_COL)
        _paste_logo_scaled(overlay, logo_path, target_h=36, center_xy=(REELS_W // 2, BODY_MINI_LOGO_Y), opacity=0.65)
        return overlay, True

    if role == "cover" or is_preroll:
        # 표지(Cut 1 & Frame 0): 기본 98px, 3줄째에 1단어(3글자 이하)만 고립되면 88~92px로 자동 미세 조정해 2줄 완결
        chosen_size = COVER_FONT_SIZE
        f_hl = load_pretendard("ExtraBold", chosen_size)
        hl_lines = wrap_colored_text(draw, headline, f_hl, COVER_MAX_W)
        if len(hl_lines) >= 3:
            last_plain = "".join(tok for tok, _ in hl_lines[-1]).strip()
            last_words = len(last_plain.split())
            logical_lines = len([ln for ln in headline.splitlines() if ln.strip()])
            if logical_lines <= 2 or last_words <= 1 or len(last_plain) <= 3:
                for cand_sz in (92, 90, 88):
                    cand_f = load_pretendard("ExtraBold", cand_sz)
                    cand_lines = wrap_colored_text(draw, headline, cand_f, COVER_MAX_W)
                    if len(cand_lines) <= 2:
                        chosen_size = cand_sz
                        f_hl = cand_f
                        hl_lines = cand_lines
                        break
                    # 2줄까지 못 줄여도 가장 마지막으로 88px 적용 준비
                    chosen_size = cand_sz
                    f_hl = cand_f
                    hl_lines = cand_lines
        hl_lines = hl_lines[:3]
        hl_step = int(round(chosen_size * COVER_LINE_HEIGHT))

        # 대칭 바(y=1335, 높이 54 -> 상단 y=1308) 바로 위에 표지 제목 배치 (커진 만큼 시작 Y 자동 상승)
        title_bottom_target = COVER_BAR_Y - 27 - 36  # 1272px
        total_hl_h = len(hl_lines) * hl_step
        block_top = max(GRID_34_TOP_Y + 80, title_bottom_target - total_hl_h)

        _draw_colored_lines(overlay, hl_lines, COVER_LEFT_X, block_top, f_hl, line_step=hl_step, base_color=WHITE)
        _draw_symmetry_footer(
            overlay,
            logo_path=logo_path,
            left_label=brand_label,
            right_label=cat_label,
            center_y=COVER_BAR_Y,
            left_x=TEXT_LEFT_X,
            right_x=TEXT_LEFT_X + TEXT_MAX_W,
        )
        return overlay, True

    # 본문 컷 (role == "body"): 제목과 본문이 모두 비어 있는 순수 사진 컷이면 그라데이션 & 미니 로고 생략
    if not headline and not subtext:
        return overlay, False

    # 소제목: Pretendard ExtraBold 50px 고정, #FFFFFF
    # 본문: Pretendard Regular 35px 고정, #F2F2F5, 줄간격 1.48, 소제목-본문 간격 22px
    f_hl = load_pretendard("ExtraBold", BODY_TITLE_FONT_SIZE)
    f_sub = load_pretendard("Regular", BODY_TEXT_FONT_SIZE)

    hl_lines = wrap_colored_text(draw, headline, f_hl, TEXT_MAX_W)[:2] if headline else []
    sub_lines = wrap_colored_text(draw, subtext, f_sub, TEXT_MAX_W)[:3] if subtext else []

    hl_step = int(round(BODY_TITLE_FONT_SIZE * 1.25))
    sub_step = int(round(BODY_TEXT_FONT_SIZE * BODY_LINE_HEIGHT))

    hl_h = len(hl_lines) * hl_step if hl_lines else 0
    gap_h = BODY_TITLE_GAP if (hl_lines and sub_lines) else 0
    sub_h = ((len(sub_lines) - 1) * sub_step + BODY_TEXT_FONT_SIZE) if sub_lines else 0

    # 본문 마지막 줄 끝이 y <= 1320px 안에 들어오도록 아래에서 위로 정렬
    if sub_lines:
        block_h = hl_h + gap_h + sub_h
    else:
        block_h = ((len(hl_lines) - 1) * hl_step + BODY_TITLE_FONT_SIZE) if hl_lines else 0

    cur_y = max(SAFE_TOP_Y + 80, BODY_BOTTOM_LIMIT_Y - block_h)

    if hl_lines:
        cur_y = _draw_colored_lines(overlay, hl_lines, TEXT_LEFT_X, cur_y, f_hl, line_step=hl_step, base_color=WHITE)
    if sub_lines:
        sub_start_y = (cur_y - (hl_step - BODY_TITLE_FONT_SIZE) + BODY_TITLE_GAP) if hl_lines else cur_y
        end_y = _draw_colored_lines(overlay, sub_lines, TEXT_LEFT_X, sub_start_y, f_sub, line_step=sub_step, base_color=BODY_COL)
        text_bottom_y = end_y - (sub_step - BODY_TEXT_FONT_SIZE)
    else:
        text_bottom_y = cur_y

    # 본문 마지막 줄과 하단 원형 로고(36px) 사이에 최소 34px 이상 안전 여백 확보
    safe_mini_y = max(BODY_MINI_LOGO_Y, text_bottom_y + 34 + 18)
    safe_mini_y = min(1390, safe_mini_y)
    _paste_logo_scaled(overlay, logo_path, target_h=36, center_xy=(REELS_W // 2, safe_mini_y), opacity=0.65)
    return overlay, True


def _render_ending_frame(cut: Dict[str, Any], profile: Dict[str, str], source_img: Image.Image, editorial_mode: str = "briefing") -> Image.Image:
    """엔딩 컷: 표지 사진 45% 반투명 실루엣 배경 + (Tribute 시 정중 추모 엔딩 / 일반 시 팔로우 배지)."""
    layout = _decide_cut_layout(source_img)
    base_src = _apply_tribute_monochrome(source_img) if editorial_mode == "tribute" else source_img
    bg = _affine_zoom_crop(base_src, REELS_W, REELS_H, layout["cx_norm"], layout["cy_norm"], 1.03)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=6))
    canvas = bg.convert("RGBA")
    tint = Image.new("RGBA", (REELS_W, REELS_H), (0, 0, 0, 130 if editorial_mode == "tribute" else 115))
    canvas.alpha_composite(tint)
    draw = ImageDraw.Draw(canvas)

    if editorial_mode == "tribute":
        f_main = load_pretendard("ExtraBold", 56)
        f_sub = load_pretendard("Regular", 34)
        t_msg = "삼가 고인의 명복을 빕니다."
        tw = draw.textlength(t_msg, font=f_main)
        _draw_shadow_text(canvas, ((REELS_W - tw) / 2, 740), t_msg, f_main, (255, 255, 255, 255))
        sub_msg = "스크린에 남긴 위대한 발자취를 오래 기억하겠습니다."
        sw_t = draw.textlength(sub_msg, font=f_sub)
        _draw_shadow_text(canvas, ((REELS_W - sw_t) / 2, 830), sub_msg, f_sub, (220, 224, 232, 235))
        return canvas.convert("RGB")

    # 상단 안내 문구 (y >= 420)
    lead = str(cut.get("ending_lead") or "오늘의 핵심 브리핑").strip()
    channel_ko = str(profile.get("channel_name_ko") or "뉴스 릴스").strip()
    f_lead = load_pretendard("Regular", 36)
    f_ch = load_pretendard("Bold", 46)

    lw1 = draw.textlength(lead, font=f_lead)
    _draw_shadow_text(canvas, ((REELS_W - lw1) / 2, 520), lead, f_lead, (235, 235, 240, 235))
    line2 = f"'{channel_ko}'과 함께하세요."
    lw2 = draw.textlength(line2, font=f_ch)
    _draw_shadow_text(canvas, ((REELS_W - lw2) / 2, 580), line2, f_ch, (255, 255, 255, 255))

    # transparent_outline 팔로우 배지 (540x104, radius=14, 완전 투명 바탕 + 2px 흰색 테두리)
    # 별도 RGBA 레이어에 fill=None으로 그린 뒤 alpha_composite 해야 배경 실루엣이 그대로 비칩니다.
    rect_w, rect_h = 540, 104
    rect_x = (REELS_W - rect_w) // 2
    rect_y = 720
    box_layer = Image.new("RGBA", (REELS_W, REELS_H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(box_layer)
    bd.rounded_rectangle(
        [rect_x, rect_y, rect_x + rect_w, rect_y + rect_h],
        radius=14,
        fill=(0, 0, 0, 0),
        outline=(255, 255, 255, 240),
        width=2,
    )
    canvas.alpha_composite(box_layer)
    draw = ImageDraw.Draw(canvas)

    logo_sz = 58
    logo_x = rect_x + 26
    logo_y = rect_y + (rect_h - logo_sz) // 2
    logo_path = Path(str(profile.get("logo_path") or ""))
    if logo_path.exists():
        try:
            lg = Image.open(logo_path).convert("RGBA")
            lg = lg.resize((logo_sz, logo_sz), Image.Resampling.LANCZOS)
            canvas.alpha_composite(lg, (logo_x, logo_y))
        except Exception:
            pass

    btn_w, btn_h = 122, 52
    btn_x = rect_x + rect_w - btn_w - 24
    btn_y = rect_y + (rect_h - btn_h) // 2
    draw.rounded_rectangle([btn_x, btn_y, btn_x + btn_w, btn_y + btn_h], radius=11, fill=(74, 108, 247, 255))

    f_badge = load_pretendard("Bold", 30)
    fb = draw.textbbox((0, 0), "팔로우", font=f_badge)
    draw.text(
        (btn_x + (btn_w - (fb[2] - fb[0])) / 2 - fb[0], btn_y + (btn_h - (fb[3] - fb[1])) / 2 - fb[1]),
        "팔로우",
        font=f_badge,
        fill=(255, 255, 255, 255),
    )

    brand_txt = str(profile.get("brand_label") or profile.get("channel_handle", "").lstrip("@") or "news_reels")
    hb = draw.textbbox((0, 0), brand_txt, font=f_badge)
    mid_left = logo_x + logo_sz + 14
    mid_right = btn_x - 14
    hx = mid_left + ((mid_right - mid_left) - (hb[2] - hb[0])) / 2 - hb[0]
    hy = rect_y + (rect_h - (hb[3] - hb[1])) / 2 - hb[1]
    _draw_shadow_text(canvas, (hx, hy), brand_txt, f_badge, (255, 255, 255, 255), shadow_blur=4, shadow_alpha=120)

    # 댓글 유도 질문 (이모지 제거 후 최대 3줄, 줄간격 1.45, 안전구역 y <= 1350, x <= 900 안)
    question = _strip_emojis(str(cut.get("headline") or ""))
    if question:
        f_q = load_pretendard("SemiBold", 36)
        q_lines = wrap_colored_text(draw, question, f_q, TEXT_MAX_W)[:3]
        q_step = round(36 * 1.45)
        q_start_y = min(940, 1350 - len(q_lines) * q_step)
        _draw_colored_lines(canvas, q_lines, TEXT_LEFT_X, q_start_y, f_q, line_step=q_step, center_in_w=TEXT_MAX_W)

    return canvas.convert("RGB")


MOTION_SEQUENCE: Tuple[str, ...] = ("zoom_in", "zoom_out", "pan_left", "pan_right")


def _compute_motion_params(
    motion_type: str,
    cx_norm: float,
    cy_norm: float,
    progress: float,
    sw: int,
    sh: int,
    out_w: int,
    out_h: int,
    face_box: Optional[Tuple[int, int, int, int]],
) -> Tuple[float, float, float]:
    """
    ease_out 곡선(1 - (1 - t)^2)을 적용해 4가지 카메라 모션(zoom_in, zoom_out, pan_left, pan_right)의
    (center_x_norm, center_y_norm, zoom)을 계산합니다. OpenCV 얼굴 영역이 잘리지 않도록 보호합니다.
    """
    t = max(0.0, min(1.0, progress))
    eased = 1.0 - (1.0 - t) ** 2

    if motion_type == "zoom_in":
        return cx_norm, cy_norm, 1.00 + 0.13 * eased
    if motion_type == "zoom_out":
        return cx_norm, cy_norm, 1.13 - 0.13 * eased

    zoom = 1.12
    eff_scale = max(out_w / max(1, sw), out_h / max(1, sh)) * zoom
    view_w = out_w / max(1e-6, eff_scale)
    half_vw_norm = (view_w * 0.5) / max(1, sw)

    lo = half_vw_norm
    hi = 1.0 - half_vw_norm
    if face_box is not None and sw > 0:
        fx, _fy, fw, _fh = face_box
        margin = view_w * 0.08
        f_lo = (fx + fw + margin - view_w * 0.5) / sw
        f_hi = (fx - margin + view_w * 0.5) / sw
        if f_hi > f_lo:
            lo = max(lo, f_lo)
            hi = min(hi, f_hi)

    if hi <= lo + 0.005:
        # 가로 여유가 거의 없으면 부드러운 줌인으로 대체
        return cx_norm, cy_norm, 1.00 + 0.12 * eased

    span_lo = max(lo, cx_norm - 0.08)
    span_hi = min(hi, cx_norm + 0.08)
    if span_hi <= span_lo + 0.005:
        span_lo, span_hi = lo, hi

    if motion_type == "pan_left":
        cur_cx = span_hi - (span_hi - span_lo) * eased
    else:  # pan_right
        cur_cx = span_lo + (span_hi - span_lo) * eased
    return cur_cx, cy_norm, zoom


def _render_cut_frame(
    source: Image.Image,
    layout_info: Dict[str, Any],
    overlay: Image.Image,
    ambient_bg: Optional[Image.Image],
    progress: float,
    role: str,
    motion_type: str = "zoom_in",
    apply_scrim: bool = True,
    monochrome: bool = False,
) -> Image.Image:
    """컷의 특정 진행도(0.0 ~ 1.0)에 해당하는 1080x1920 RGB 프레임을 렌더링합니다."""
    if monochrome:
        source = _apply_tribute_monochrome(source)
    mode = layout_info["mode"]
    cx = layout_info["cx_norm"]
    cy = layout_info["cy_norm"]
    face_box = layout_info.get("face_box")
    sw, sh = source.size

    # 전 컷 Full-Bleed 통일 (portrait_fullbleed: 줌인/줌아웃, cinematic_pan: 세로 높이 1920px 꽉 채운 좌우 패닝)
    eff_motion = motion_type if mode == "portrait_fullbleed" else ("pan_right" if motion_type in ("zoom_in", "pan_right") else "pan_left")
    cur_cx, cur_cy, zoom = _compute_motion_params(
        eff_motion, cx, cy, progress, sw, sh, REELS_W, REELS_H, face_box
    )
    base = _affine_zoom_crop(source, REELS_W, REELS_H, cur_cx, cur_cy, zoom).convert("RGBA")
    if apply_scrim:
        _apply_bottom_scrim(base, y_start=int(REELS_H * 0.42), y_end=REELS_H, max_alpha=245)
    base.alpha_composite(overlay)
    return base.convert("RGB")


def save_debug_safezone_grid(sample_frame: Image.Image, out_path: Path) -> None:
    """안전구역과 3:4 프로필 그리드를 눈으로 확인할 수 있는 debug_safezone_grid.jpg를 저장합니다."""
    canvas = sample_frame.convert("RGBA")
    ov = Image.new("RGBA", (REELS_W, REELS_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)

    # 위험 구역 표시 (반투명 빨강)
    od.rectangle([0, 0, REELS_W, SAFE_TOP_Y], fill=(255, 60, 60, 65))
    od.rectangle([0, SAFE_BOTTOM_Y, REELS_W, REELS_H], fill=(255, 60, 60, 55))
    od.rectangle([SAFE_RIGHT_X, SAFE_TOP_Y, REELS_W, SAFE_BOTTOM_Y], fill=(255, 165, 0, 55))

    # 안전 경계선
    od.line([(0, SAFE_TOP_Y), (REELS_W, SAFE_TOP_Y)], fill=(255, 80, 80, 230), width=3)
    od.line([(0, SAFE_BOTTOM_Y), (REELS_W, SAFE_BOTTOM_Y)], fill=(255, 80, 80, 230), width=3)
    od.line([(SAFE_RIGHT_X, 0), (SAFE_RIGHT_X, REELS_H)], fill=(255, 180, 0, 230), width=3)

    # 3:4 프로필 그리드 안전선 (y: 240 ~ 1680)
    od.rectangle([4, GRID_34_TOP_Y, REELS_W - 4, GRID_34_BOTTOM_Y], outline=(60, 240, 140, 230), width=4)

    canvas.alpha_composite(ov)
    draw = ImageDraw.Draw(canvas)
    f_lbl = load_pretendard("Bold", 24)
    draw.text((24, 178), f"TOP SAFE LIMIT y={SAFE_TOP_Y}px", font=f_lbl, fill=(255, 220, 220, 255))
    draw.text((24, GRID_34_TOP_Y + 8), f"3:4 PROFILE GRID TOP y={GRID_34_TOP_Y}px", font=f_lbl, fill=(120, 255, 170, 255))
    draw.text((24, SAFE_BOTTOM_Y + 12), f"SUBTITLE LIMIT y={SAFE_BOTTOM_Y}px (UI DANGER BELOW)", font=f_lbl, fill=(255, 220, 220, 255))
    draw.text((24, GRID_34_BOTTOM_Y - 36), f"3:4 PROFILE GRID BOTTOM y={GRID_34_BOTTOM_Y}px", font=f_lbl, fill=(120, 255, 170, 255))
    draw.text((SAFE_RIGHT_X - 240, 680), f"RIGHT UI LIMIT x={SAFE_RIGHT_X}px", font=f_lbl, fill=(255, 215, 120, 255))

    canvas.convert("RGB").save(out_path, format="JPEG", quality=90)


def render_reels_cover(
    reels_bible: Dict[str, Any],
    out_dir: Path,
) -> Path:
    """
    릴스 전용 커버 이미지(reels_cover.jpg, 1080x1920)를 추가 AI 호출 없이 즉시 렌더링합니다.
    - 배경: 빈 여백/흐린 띠 없는 1080x1920 Full-bleed (얼굴 중앙 상단~중단 구도)
    - 텍스트·그라데이션·푸터: 세로 중앙 4:5 영역(Y: 285~1635px) 안쪽에 배치해
      인스타 메인 피드(4:5/3:4)와 릴스 탭(9:16) 모두에서 캐러셀 표지와 동일 정렬·안전구역 유지
    - 폰트: 캐러셀 표지와 동일한 98px 고정 + 최대 3줄 줄바꿈 + 그라데이션 자동 확장
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    cover_path = out_dir / "reels_cover.jpg"

    cuts = reels_bible.get("cuts") or []
    if not cuts:
        raise ValueError("reels_cover.jpg 생성을 위한 컷(cuts)이 비어 있습니다.")
    first_cut = cuts[0]
    img_path = Path(str(first_cut.get("image_path") or ""))
    if not img_path.exists():
        raise FileNotFoundError(f"표지 이미지를 찾을 수 없습니다: {img_path}")

    profile = reels_bible.get("profile") or {}
    brand_label = str(profile.get("brand_label") or reels_bible.get("brand_label") or "news_studio")
    cat_label = str(reels_bible.get("category") or "news")
    logo_path = Path(str(profile.get("channel_logo_path") or ""))
    if not logo_path.exists():
        for cand_logo in (
            SKILL_DIR.parent / "local_profile" / "channel_logo.png",
            SKILL_DIR.parent / "local_profile.example" / "channel_logo.png",
            DEFAULT_CAROUSEL_ROOT / "assets" / "channel_logo.png",
        ):
            if cand_logo.exists():
                logo_path = cand_logo
                break

    src = _auto_trim_borders(Image.open(img_path).convert("RGB"))
    # 모서리 미세 워터마크 자동 크롭 (하단 6% 제거 + 1.10배 상단/얼굴 중심 크롭)
    if src.height >= 400:
        src = src.crop((0, 0, src.width, int(round(src.height * 0.94))))
    if str(reels_bible.get("editorial_mode") or "").lower() == "tribute":
        src = _apply_tribute_monochrome(src)
    sw, sh = src.size

    # 1080x1920 Full-bleed 크롭 (얼굴이 잘리지 않도록 중앙 상단~중단 구도)
    target_ratio = REELS_W / float(REELS_H)
    src_ratio = sw / float(max(1, sh))
    faces = _detect_faces(src)
    if first_cut.get("focus_x") is not None:
        fcx = sw * float(first_cut["focus_x"])
        fcy = sh * float(first_cut.get("focus_y", 0.35))
    elif faces:
        fx, fy, fw, fh = max(faces, key=lambda b: b[2] * b[3])
        fcx = fx + fw * 0.5
        fcy = fy + fh * 0.5
    else:
        fcx = sw * 0.5
        fcy = sh * 0.35

    if src_ratio > target_ratio:
        crop_h = sh
        crop_w = min(sw, max(1, int(round(crop_h * target_ratio))))
        x0 = int(round(fcx - crop_w * 0.5))
        x0 = max(0, min(sw - crop_w, x0))
        y0 = 0
    else:
        crop_w = sw
        crop_h = min(sh, max(1, int(round(crop_w / target_ratio))))
        # 얼굴 중심이 화면 상단~중단(약 35% 지점)에 오도록 배치
        y0 = int(round(fcy - crop_h * 0.35))
        y0 = max(0, min(sh - crop_h, y0))
        x0 = 0

    bg = src.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((REELS_W, REELS_H), Image.Resampling.LANCZOS).convert("RGBA")

    # 세로 중앙 4:5 영역 (Y: 285 ~ 1635px, 높이 1350px)
    FEED_TOP_Y = (REELS_H - 1350) // 2  # 285
    FEED_H = 1350
    FEED_BOTTOM_Y = FEED_TOP_Y + FEED_H  # 1635

    # 표지 제목: 캐러셀과 동일 98px 고정 + 최대 3줄 줄바꿈
    headline = _strip_emojis(str(first_cut.get("headline") or reels_bible.get("title") or ""))
    measure_draw = ImageDraw.Draw(bg)
    f_hl = load_pretendard("ExtraBold", COVER_FONT_SIZE)
    hl_lines = wrap_colored_text(measure_draw, headline, f_hl, COVER_MAX_W)[:3]
    hl_step = int(round(COVER_FONT_SIZE * COVER_LINE_HEIGHT))
    title_block_h = len(hl_lines) * hl_step - (hl_step - f_hl.size)

    # 캐러셀 표지(footer_y=1265, title_bottom=1170)와 4:5 크롭 기준 1:1 동일 Y위치
    footer_y = FEED_TOP_Y + 1265   # 1550px (1635px 안쪽)
    title_bottom = FEED_TOP_Y + 1170  # 1455px
    title_top = max(FEED_TOP_Y + 80, title_bottom - title_block_h)

    # 3줄 이상 시 하단 그라데이션 자동 확장 (4:5 영역 내 + 1920px 하단까지 자연스럽게 연결)
    if len(hl_lines) >= 3:
        desired_start_y = title_top - 240
        grad_start_y = min(FEED_TOP_Y + int(FEED_H * 0.58), max(FEED_TOP_Y + int(FEED_H * 0.38), desired_start_y))
        grad_max_alpha = 230
    else:
        grad_start_y = FEED_TOP_Y + int(FEED_H * 0.55)  # 1027px
        grad_max_alpha = 225

    _apply_bottom_gradient_cover(bg, y_start=grad_start_y, y_full=FEED_BOTTOM_Y, max_alpha=grad_max_alpha)

    # 제목 렌더링 (좌측 x=64px, max_w=840px)
    _draw_colored_lines(bg, hl_lines, COVER_LEFT_X, title_top, f_hl, line_step=hl_step, base_color=WHITE)

    # 하단 대칭 브랜드 바 (4:5 영역 안쪽 footer_y=1550px)
    _draw_symmetry_footer(
        bg,
        logo_path=logo_path,
        left_label=brand_label,
        right_label=cat_label,
        center_y=footer_y,
        left_x=COVER_LEFT_X,
        right_x=REELS_W - COVER_LEFT_X,
    )

    bg.convert("RGB").save(str(cover_path), format="JPEG", quality=95, subsampling=0)
    return cover_path


def _apply_bottom_gradient_cover(canvas: Image.Image, y_start: int, y_full: int, max_alpha: int = 225) -> None:
    """y_start부터 y_full(4:5 하단 1635px)까지 부드럽게 어두워지고, 그 아래(1920px)까지 max_alpha로 이어지는 커버 전용 스크림."""
    h = canvas.height - y_start
    if h <= 0:
        return
    ramp_h = max(1, y_full - y_start)
    grad = Image.new("L", (1, h), 0)
    gpx = grad.load()
    for yy in range(h):
        t = min(1.0, yy / float(ramp_h))
        gpx[0, yy] = int(max_alpha * (t ** 1.35))
    alpha_mask = grad.resize((canvas.width, h))
    dark_layer = Image.new("RGBA", (canvas.width, h), (10, 10, 14, 255))
    dark_layer.putalpha(alpha_mask)
    canvas.alpha_composite(dark_layer, (0, y_start))


def render_reels_video(
    reels_bible: Dict[str, Any],
    out_dir: Path,
    bgm_path: Optional[Path] = None,
    disable_preroll: bool = False,
) -> Dict[str, Any]:
    """reels_bible.json을 읽어 final_reels.mp4와 debug_safezone_grid.jpg를 생성합니다."""
    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        raise RuntimeError("시스템에 ffmpeg가 설치되어 있지 않습니다.")

    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / "final_reels.mp4"
    debug_grid = out_dir / "debug_safezone_grid.jpg"
    ffmpeg_log = out_dir / "ffmpeg_render.log"

    editorial_mode = str(reels_bible.get("editorial_mode") or "briefing").strip().lower()
    fps = int(reels_bible.get("fps") or 30)
    profile = reels_bible.get("profile") or {}
    cuts = reels_bible.get("cuts") or []
    if not cuts:
        raise ValueError("렌더링할 컷(cuts)이 비어 있습니다.")

    preroll_cfg = reels_bible.get("preroll") or {}
    use_preroll = bool(preroll_cfg.get("enabled", False)) and not disable_preroll
    preroll_frames = max(1, round(float(preroll_cfg.get("duration_sec") or 0.13) * fps)) if use_preroll else 0

    # 컷별 프레임 수 및 레이아웃 메타만 먼저 계산 (메모리 절약을 위해 이미지는 1컷씩 지연 로드)
    cut_meta: List[Dict[str, Any]] = []
    for cut in cuts:
        img_path = Path(str(cut.get("image_path") or ""))
        if not img_path.exists():
            raise FileNotFoundError(f"컷 이미지를 찾을 수 없습니다: {img_path}")
        role = str(cut.get("role") or "body")
        n_frames = max(1, round(float(cut.get("duration_sec") or 4.0) * fps))
        cut_meta.append({"cut": cut, "img_path": img_path, "role": role, "n_frames": n_frames})

    total_frames = preroll_frames + sum(m["n_frames"] for m in cut_meta)
    total_dur = total_frames / float(fps)

    # 오디오 입력 및 필터 구성 (BGM 있으면 -16 LUFS + 페이드, 없으면 무음 스테레오)
    if bgm_path and bgm_path.exists():
        fade_out_start = max(0.2, total_dur - 1.0)
        input_args = ["-stream_loop", "-1", "-i", str(bgm_path)]
        audio_filter = (
            f"[1:a]atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.3f}:d=1.0,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,aformat=sample_rates=48000:channel_layouts=stereo[aout]"
        )
    else:
        input_args = ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={total_dur:.3f}"]
        audio_filter = "[1:a]anull[aout]"

    cmd = [
        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pixel_format", "rgb24",
        "-video_size", f"{REELS_W}x{REELS_H}", "-framerate", str(fps), "-i", "pipe:0",
        *input_args,
        "-filter_complex", audio_filter,
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-threads:v", "1", "-x264-params", "rc-lookahead=5:bframes=0",
        "-pix_fmt", "yuv420p",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-frames:v", str(total_frames),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{total_dur:.3f}",
        "-movflags", "+faststart",
        str(final_mp4),
    ]

    sample_debug_frame: Optional[Image.Image] = None
    cut_layouts: List[str] = []
    with ffmpeg_log.open("wb") as logf:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=logf, bufsize=1024 * 1024)
        assert proc.stdin is not None
        try:
            # 1) 0.00초 커버 프리롤 (frame0_flash)
            if preroll_frames > 0:
                first_meta = cut_meta[0]
                first_src = _auto_trim_borders(Image.open(first_meta["img_path"]).convert("RGB"))
                first_layout = _decide_cut_layout(first_src)
                first_amb = _make_ambient_blur_bg(first_src) if first_layout["mode"] == "ambient_magazine" else None
                preroll_overlay, preroll_has_scrim = _build_static_overlay_for_cut(first_meta["cut"], profile, is_preroll=True)
                preroll_img = _render_cut_frame(first_src, first_layout, preroll_overlay, first_amb, 0.0, "cover", apply_scrim=preroll_has_scrim, monochrome=(editorial_mode == "tribute"))
                preroll_buf = memoryview(np.ascontiguousarray(preroll_img))
                for _ in range(preroll_frames):
                    proc.stdin.write(preroll_buf)
                del first_src, first_amb, preroll_overlay, preroll_img, preroll_buf
                gc.collect()

            # 2) 본편 + 엔딩 프레임 스트리밍 (1컷씩 로드 후 즉시 해제)
            for c_idx, meta in enumerate(cut_meta):
                cut = meta["cut"]
                role = meta["role"]
                n_fr = meta["n_frames"]
                src = _auto_trim_borders(Image.open(meta["img_path"]).convert("RGB"))
                if role != "ending" and src.height >= 400:
                    src = src.crop((0, 0, src.width, int(round(src.height * 0.94))))

                if role == "ending":
                    cut_layouts.append("ending_silhouette")
                    ending_img = _render_ending_frame(cut, profile, src, editorial_mode=editorial_mode)
                    ebuf = memoryview(np.ascontiguousarray(ending_img))
                    for _ in range(n_fr):
                        proc.stdin.write(ebuf)
                    del src, ending_img, ebuf
                else:
                    layout_info = _decide_cut_layout(src)
                    motion_type = MOTION_SEQUENCE[c_idx % len(MOTION_SEQUENCE)]
                    cut_layouts.append(f"{layout_info['mode']}({motion_type})")
                    overlay, has_scrim = _build_static_overlay_for_cut(cut, profile, is_preroll=False)
                    ambient_bg = None
                    is_mono = (editorial_mode == "tribute" and role == "cover")
                    for fi in range(n_fr):
                        prog = fi / max(1, n_fr - 1)
                        frame = _render_cut_frame(src, layout_info, overlay, ambient_bg, prog, role, motion_type=motion_type, apply_scrim=has_scrim, monochrome=is_mono)
                        if sample_debug_frame is None and (c_idx == 0 and fi == min(15, n_fr - 1)):
                            sample_debug_frame = frame.copy()
                        proc.stdin.write(memoryview(np.ascontiguousarray(frame)))
                        del frame
                    del src, overlay, ambient_bg
                gc.collect()

            proc.stdin.close()
        except Exception:
            proc.kill()
            raise
        ret = proc.wait()
        if ret != 0:
            err_msg = ffmpeg_log.read_text(encoding="utf-8", errors="ignore")
            raise RuntimeError(f"FFmpeg 렌더링 실패 (exit={ret}):\n{err_msg}")

    if sample_debug_frame is None:
        sample_debug_frame = Image.new("RGB", (REELS_W, REELS_H), (20, 22, 28))
    save_debug_safezone_grid(sample_debug_frame, debug_grid)
    reels_cover_path = render_reels_cover(reels_bible, out_dir)

    return {
        "final_reels_mp4": str(final_mp4),
        "reels_cover_jpg": str(reels_cover_path),
        "debug_safezone_grid_jpg": str(debug_grid),
        "total_frames": total_frames,
        "duration_sec": round(total_dur, 2),
        "cut_layouts": cut_layouts,
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="reels_bible.json -> final_reels.mp4 렌더링")
    parser.add_argument("--bible", required=True, help="reels_bible.json 경로")
    parser.add_argument("--out-dir", required=True, help="결과물 저장 폴더")
    parser.add_argument("--bgm", default="", help="배경음악 파일 경로 (선택)")
    parser.add_argument("--no-preroll", action="store_true", help="0.13초 커버 프리롤 비활성화")
    args = parser.parse_args()

    bible_data = json.loads(Path(args.bible).read_text(encoding="utf-8"))
    bgm = Path(args.bgm) if args.bgm.strip() else None
    result = render_reels_video(bible_data, Path(args.out_dir), bgm_path=bgm, disable_preroll=args.no_preroll)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
