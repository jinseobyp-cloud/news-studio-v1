#!/usr/bin/env python3
"""
face_guard.py — news-carousel-v1 4:5 (1080x1350) 전용 인물 보호 풀블리드 모듈
- 캔버스 규격 1080x1350 (4:5) 절대 고정 (3:2 / 1:1 / 블러 액자 / 검은 여백 완전 금지)
- 3가지 풀블리드 배치:
  1. 단일 이미지 (세로 사진 또는 1인 단독 사진): 1080x1350 얼굴 X중심 추적 + 안전 여백(x: 10%~90%) 자동 보정
  2. 좌우 2분할 컷 (split_h): 540x1350 좌 + 540x1350 우, 가운데 3px 흰색 세로선
  3. 상하 2단 시네마 컷 (split_v): 1080x675 상 + 1080x675 하, 가운데 3px 흰색 가로선
"""

from typing import List, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw

CARD_W = 1080
CARD_H = 1350

_FRONTAL_CASCADE = None
_PROFILE_CASCADE = None


def _get_cascades():
    global _FRONTAL_CASCADE, _PROFILE_CASCADE
    if _FRONTAL_CASCADE is None:
        _FRONTAL_CASCADE = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
    if _PROFILE_CASCADE is None:
        _PROFILE_CASCADE = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_profileface.xml"
        )
    return _FRONTAL_CASCADE, _PROFILE_CASCADE


def _iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1 = max(ax, bx)
    y1 = max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    union = aw * ah + bw * bh - inter
    return inter / max(1, union)


def detect_faces(image: Image.Image) -> List[Tuple[int, int, int, int]]:
    """PIL 이미지에서 정면·측면 얼굴 바운딩 박스 [(x, y, w, h), ...]를 반환합니다."""
    rgb = np.array(image.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    min_dim = max(28, int(round(min(w, h) * 0.05)))

    frontal_cas, profile_cas = _get_cascades()
    raw_boxes: List[Tuple[int, int, int, int]] = []

    if not frontal_cas.empty():
        for (x, y, fw, fh) in frontal_cas.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_dim, min_dim)
        ):
            raw_boxes.append((int(x), int(y), int(fw), int(fh)))

    if not profile_cas.empty():
        for (x, y, fw, fh) in profile_cas.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_dim, min_dim)
        ):
            raw_boxes.append((int(x), int(y), int(fw), int(fh)))
        flipped = cv2.flip(gray, 1)
        for (fx, y, fw, fh) in profile_cas.detectMultiScale(
            flipped, scaleFactor=1.1, minNeighbors=5, minSize=(min_dim, min_dim)
        ):
            raw_boxes.append((int(w - fx - fw), int(y), int(fw), int(fh)))

    raw_boxes.sort(key=lambda b: b[2] * b[3], reverse=True)
    merged: List[Tuple[int, int, int, int]] = []
    for box in raw_boxes:
        if any(_iou(box, m) > 0.30 for m in merged):
            continue
        merged.append(box)
    return merged


def check_split_v_bottom_face_safe(bot_im: Image.Image) -> Tuple[bool, str]:
    """
    상하 2단 컷(split_v) 아래 칸(1080x675, 캔버스 y=675~1350)의 얼굴-텍스트 충돌 검사:
    - 얼굴 높이가 패널 높이(675px)의 50%를 넘는 클로즈업이면 불합격
    - 얼굴 눈·코·입 중심(y_canvas = 675 + fy + fh*0.5)이 하단 본문 글씨 영역(y=950~1250)을 침범하면 불합격
    """
    bw, bh = bot_im.size
    faces = detect_faces(bot_im)
    for (fx, fy, fw, fh) in faces:
        if (fh / max(1, bh)) > 0.50:
            return False, f"split_v 아래 칸 클로즈업 얼굴 과대(높이 비율 {fh / max(1, bh):.0%} > 50%)"
        cy_canvas = (CARD_H // 2) + fy + (fh * 0.5)
        if 950 <= cy_canvas <= 1250 and fx < int(bw * 0.88):
            return False, f"split_v 아래 칸 얼굴 중심(y={cy_canvas:.0f})이 본문 글씨 영역(950~1250)과 겹침"
    return True, ""


def compute_upscale_check(
    sw: int,
    sh: int,
    target_w: int = CARD_W,
    target_h: int = CARD_H,
    max_upscale: float = 1.8,
    min_crop_w: int = 600,
) -> Tuple[float, float, bool]:
    """원본 크기 대비 타겟 캔버스 확대 배율과 크롭 원본 가로폭을 계산해 1.8x·600px 물리 한계를 검증."""
    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    crop_w = target_w / scale
    ok = (sw >= min_crop_w) and (crop_w >= float(min_crop_w)) and (scale <= max_upscale + 1e-6)
    return scale, crop_w, ok


def auto_trim_borders(
    im: Image.Image,
    max_trim_ratio: float = 0.40,
    min_remain_px: int = 200,
) -> Image.Image:
    """
    원본 이미지의 상·하·좌·우 가장자리에 붙어 있는 단색 흰색/회색/검은색 여백(테두리)을
    자동으로 감지해 잘라냅니다.
    """
    rgb = im.convert("RGB")
    arr = np.array(rgb, dtype=np.float32)
    h, w = arr.shape[:2]
    if h < min_remain_px or w < min_remain_px:
        return rgb

    def _is_border_line(line: np.ndarray) -> bool:
        # line shape: (N, 3)
        std_val = float(line.std())
        mean_val = float(line.mean())
        ch_means = line.mean(axis=0)
        chroma = float(ch_means.max() - ch_means.min())
        # 흰색/밝은 회색 여백
        if mean_val >= 232.0 and std_val <= 14.0 and chroma <= 20.0:
            return True
        # 균일한 중간 회색 여백
        if std_val <= 6.5 and chroma <= 12.0:
            return True
        # 검은색 레터박스 여백
        if mean_val <= 16.0 and std_val <= 8.0 and chroma <= 12.0:
            return True
        return False

    max_top = int(h * max_trim_ratio)
    max_bot = int(h * max_trim_ratio)
    max_left = int(w * max_trim_ratio)
    max_right = int(w * max_trim_ratio)

    top = 0
    while top < max_top and (h - top) > min_remain_px and _is_border_line(arr[top]):
        top += 1

    bottom = h
    while (h - bottom) < max_bot and (bottom - top) > min_remain_px and _is_border_line(arr[bottom - 1]):
        bottom -= 1

    left = 0
    while left < max_left and (w - left) > min_remain_px and _is_border_line(arr[top:bottom, left]):
        left += 1

    right = w
    while (w - right) < max_right and (right - left) > min_remain_px and _is_border_line(arr[top:bottom, right - 1]):
        right -= 1

    if top > 0 or bottom < h or left > 0 or right < w:
        return rgb.crop((left, top, right, bottom))
    return rgb


def _is_poster_like_image(rgb_im: Image.Image, faces: List[Tuple[int, int, int, int]]) -> bool:
    """
    영화 포스터·타이틀 로고 그래픽처럼 정중앙 제목 보호가 필요한 이미지인지 판별합니다.
    - 중앙 가로대(y: 25%~75%, x: 20%~80%)에 고대비 타이포/로고 엣지가 밀집해 있거나
    - 얼굴이 여러 명 분산되어 있어 한쪽 얼굴에 맞추면 중앙이 잘리는 경우 True.
    """
    arr = np.array(rgb_im.convert("RGB"))
    h, w = arr.shape[:2]
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 80, 180)
    center_band = edges[int(h * 0.25):int(h * 0.75), int(w * 0.20):int(w * 0.80)]
    center_density = float(np.mean(center_band > 0)) if center_band.size else 0.0
    if center_density >= 0.075 and len(faces) <= 2:
        return True
    if len(faces) >= 3:
        return True
    return False


def check_face_safe_crop(
    im: Image.Image,
    target_w: int = CARD_W,
    target_h: int = CARD_H,
    margin_ratio: float = 0.10,
    prefer_upper_shift: bool = False,
    center_crop: bool = False,
) -> Tuple[Image.Image, bool]:
    """
    100% 풀블리드(cover) 크롭 + 얼굴 안전 여백(x: 10% ~ 90%) 검증:
    - 크롭 전 auto_trim_borders()로 상하좌우 단색 여백을 자동 제거합니다.
    - 포스터·타이틀 로고 이미지는 정중앙(center crop) 기준으로 배치합니다.
    - 크롭 좌표(left, top)는 [0, max_x], [0, max_y] 범위로 엄격히 clamp하여 빈 여백이 생기지 않게 합니다.
    """
    src = auto_trim_borders(im.convert("RGB"))
    sw, sh = src.size
    faces = detect_faces(src)

    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    nw = max(target_w, int(round(sw * scale)))
    nh = max(target_h, int(round(sh * scale)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS)

    max_x = max(0, nw - target_w)
    max_y = max(0, nh - target_h)
    safe_min_x = target_w * margin_ratio
    safe_max_x = target_w * (1.0 - margin_ratio)
    safe_span_x = safe_max_x - safe_min_x

    use_center = center_crop or _is_poster_like_image(src, faces)
    is_safe = True
    if use_center:
        left = max_x // 2
        top = max_y // 2
    elif faces:
        min_fx = min(f[0] for f in faces) * scale
        max_fx2 = max(f[0] + f[2] for f in faces) * scale
        min_fy = min(f[1] for f in faces) * scale
        max_fy2 = max(f[1] + f[3] for f in faces) * scale
        max_fh = max(f[3] for f in faces) * scale
        cx = (min_fx + max_fx2) / 2.0

        left = int(round(cx - target_w / 2.0))
        if (max_fx2 - min_fx) <= safe_span_x:
            min_allowed_left = int(round(max_fx2 - safe_max_x))
            max_allowed_left = int(round(min_fx - safe_min_x))
            if left < min_allowed_left:
                left = min_allowed_left
            elif left > max_allowed_left:
                left = max_allowed_left
        else:
            is_safe = False
            left = max_x // 2

        left = max(0, min(max_x, left))

        for f in faces:
            fx_rel = f[0] * scale - left
            fx2_rel = (f[0] + f[2]) * scale - left
            if fx_rel < safe_min_x - 2 or fx2_rel > safe_max_x + 2:
                is_safe = False
                break

        head_top = max(0.0, min_fy - max_fh * 0.42)
        top = int(round(head_top - target_h * 0.08))
        if (max_fy2 - top) > target_h * 0.72:
            top = min(int(round(max_fy2 - target_h * 0.72)), int(round(head_top)))
        if prefer_upper_shift and max_y > 0:
            tight_head_top = max(0.0, min_fy - max_fh * 0.18)
            safe_upper_top = int(round(max(top, tight_head_top)))
            if (max_fy2 - safe_upper_top) > target_h * 0.45:
                top = safe_upper_top
        top = max(0, min(max_y, top))
    else:
        left = max_x // 2
        top = min(max_y, int(round(max_y * 0.12)))

    left = max(0, min(max_x, left))
    top = max(0, min(max_y, top))
    return resized.crop((left, top, left + target_w, top + target_h)), is_safe


def render_face_aware_cover(
    im: Image.Image,
    target_w: int = CARD_W,
    target_h: int = CARD_H,
    prefer_upper_shift: bool = False,
    center_crop: bool = False,
) -> Image.Image:
    """
    100% 풀블리드(cover) 크롭:
    - 가장자리 단색 여백을 자동 제거한 뒤, 포스터/로고 이미지는 정중앙 크롭을 유지하고
      인물 사진은 좌우 안전 여백(10% ~ 90%) 안에 들어오도록 보정합니다.
    """
    cropped, _ = check_face_safe_crop(
        im,
        target_w=target_w,
        target_h=target_h,
        prefer_upper_shift=prefer_upper_shift,
        center_crop=center_crop,
    )
    return cropped


def render_split_pair_4x5(
    im1: Image.Image,
    im2: Image.Image,
    split_mode: str = "auto",
) -> Image.Image:
    """
    2장의 사진을 1080x1350 (4:5) 풀블리드 분할 카드로 합성합니다.
    - 상하 2단 시네마 컷 ('split_v' / 'horizontal' / 가로 와이드 2장 auto):
      1080x675 상단 + 1080x675 하단, 가운데 3px 흰색 가로선
    - 좌우 2분할 컷 ('split_h' / 'vertical' / 세로 인물 2장 auto):
      540x1350 좌측 + 540x1350 우측, 가운데 3px 흰색 세로선
    """
    w1, h1 = im1.size
    w2, h2 = im2.size
    mode_norm = str(split_mode or "auto").strip().lower()
    if mode_norm in ("split_v", "horizontal", "top_bottom", "tb"):
        use_horizontal = True
    elif mode_norm in ("split_h", "vertical", "left_right", "lr"):
        use_horizontal = False
    else:
        if (w1 > h1) and (w2 > h2):
            use_horizontal = True
        else:
            _, safe1 = check_face_safe_crop(im1, CARD_W // 2, CARD_H)
            _, safe2 = check_face_safe_crop(im2, CARD_W // 2, CARD_H)
            use_horizontal = not (safe1 and safe2)

    canvas = Image.new("RGB", (CARD_W, CARD_H))
    d = ImageDraw.Draw(canvas)

    if use_horizontal:
        half_h = CARD_H // 2  # 675
        top_im = render_face_aware_cover(im1, CARD_W, half_h)
        bot_im = render_face_aware_cover(im2, CARD_W, CARD_H - half_h, prefer_upper_shift=True)
        canvas.paste(top_im, (0, 0))
        canvas.paste(bot_im, (0, half_h))
        d.line([(0, half_h), (CARD_W, half_h)], fill=(255, 255, 255), width=3)
    else:
        half_w = CARD_W // 2  # 540
        left_im = render_face_aware_cover(im1, half_w, CARD_H)
        right_im = render_face_aware_cover(im2, CARD_W - half_w, CARD_H)
        canvas.paste(left_im, (0, 0))
        canvas.paste(right_im, (half_w, 0))
        d.line([(half_w, 0), (half_w, CARD_H)], fill=(255, 255, 255), width=3)

    return canvas
