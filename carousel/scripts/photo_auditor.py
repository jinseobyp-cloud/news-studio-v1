#!/usr/bin/env python3
"""
photo_auditor.py — news-carousel-v1 Gemini Vision 기반 사진 감별사
1) OpenCV 경계선 검출로 다단 합성이미지(검은 띠/구분선) 자동 분리 (분리 불가 시 탈락)
2) Gemini Vision API로 모든 후보 사진을 1장씩 판독:
   - is_relevant: 기사 주제/주인공과 실제 관련 여부 (타인·광고·관련기사 썸네일 탈락)
   - is_collage: 다단 합성이미지 여부
   - scene_desc: 인물 이름과 장면 한국어 1줄 묘사
   - cover_score (1~10): 표지 적합도 (주인공 얼굴 선명한 단일 컷만 8점 이상)
   - duplicate_group: 시각적 동일 장면 그룹화 -> 최고 화질 1장만 유지
3) 탈락 사진은 rejected_photos/로 격리하고, 통과 사진은 photo_manifest.json에 저장
"""

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import numpy as np
from dotenv import load_dotenv
from PIL import Image

SKILL_DIR = Path(__file__).resolve().parent.parent
load_dotenv(SKILL_DIR / ".env")


def _fast_flash_kwargs(model_name: str) -> dict:
    if "lite" in model_name:
        return {}
    from google.genai import types
    return {
        "config": types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
    }


def _get_gemini_client():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "여기에_키_입력":
        raise RuntimeError(
            f"GEMINI_API_KEY가 설정되지 않았습니다. '{SKILL_DIR / '.env'}' 파일을 확인해 주세요."
        )
    from google import genai
    return genai.Client(api_key=api_key)


def _extract_json_block(text: str) -> dict:
    raw = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.S)
    if m:
        raw = m.group(1)
    else:
        s = raw.find("{")
        e = raw.rfind("}")
        if s != -1 and e != -1 and e > s:
            raw = raw[s : e + 1]
    return json.loads(raw)


def _person_matches(name_a: str, name_b: str) -> bool:
    a = re.sub(r"\s+", "", str(name_a or "")).lower()
    b = re.sub(r"\s+", "", str(name_b or "")).lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 2 and len(b) >= 2 and (a in b or b in a):
        return True
    return False


def _classify_people_role(
    featured_people: List[str],
    main_protagonists: List[str],
    supporting_people: List[str],
) -> Tuple[bool, bool]:
    """(has_main_protagonist, is_supporting_only) 반환."""
    has_main = any(_person_matches(fp, mp) for fp in featured_people for mp in main_protagonists)
    has_sup = any(_person_matches(fp, sp) for fp in featured_people for sp in supporting_people)
    is_supporting_only = (not has_main) and (has_sup or (bool(main_protagonists) and bool(featured_people)))
    return has_main, is_supporting_only


def _compute_upscale_metrics(w: int, h: int) -> dict:
    """1080x1350 단독 4:5, 1080x675 상하 2단, 540x1350 좌우 2분할의 확대 배율·크롭 원본폭 계산."""
    sw, sh = max(1, int(w)), max(1, int(h))
    scale_4x5 = max(1080.0 / sw, 1350.0 / sh)
    crop_w_4x5 = 1080.0 / scale_4x5
    scale_split_v = max(1080.0 / sw, 675.0 / sh)
    crop_w_split_v = 1080.0 / scale_split_v
    scale_split_h = max(540.0 / sw, 1350.0 / sh)
    can_fullbleed_4x5 = (sw >= 600) and (crop_w_4x5 >= 600.0) and (scale_4x5 <= 1.8)
    can_split_v = (sw >= 590) and (crop_w_split_v >= 590.0) and (scale_split_v <= 1.85)
    can_split_h = (sw >= 340) and (scale_split_h <= 1.85)
    return {
        "upscale_4x5": round(scale_4x5, 2),
        "crop_w_4x5": int(round(crop_w_4x5)),
        "can_fullbleed_4x5": can_fullbleed_4x5,
        "upscale_split_v": round(scale_split_v, 2),
        "can_split_v": can_split_v,
        "upscale_split_h": round(scale_split_h, 2),
        "can_split_h": can_split_h,
    }


def _measure_laplacian_sharpness(path: Path) -> float:
    bgr = _imread_unicode(path)
    if bgr is None or bgr.size == 0:
        return 0.0
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _extract_protagonists_and_supporting(client, topic: str, summary_facts: str) -> Tuple[List[str], List[str], str]:
    """기사의 진짜 주인공(main_protagonists), 게스트/조연(supporting_people), 기사 성격(article_type)을 분리 추출."""
    prompt = f"""아래 기사의 제목과 핵심 내용을 보고 JSON으로만 답하세요.
1. main_protagonists: 기사의 '진짜 주인공/공동 주연' 이름 목록 (예: 커플 기사면 ["정유미", "강타"], 예능이면 ["이서진", "김광규"])
2. supporting_people: 게스트/조연/부차 인물 이름 목록 (예: ["장한나"], 없으면 [])
3. article_type:
   - "scene_report": 방송 회차 예고·방영 리뷰·사건 현장 르포처럼 특정 회차/현장 스틸컷이 핵심인 기사
   - "person_issue": 열애설·결혼설·공식 입장·컴백·근황·인터뷰처럼 인물의 공식석상/보도 프로필 사진도 정상 활용해야 하는 인물 이슈 기사

[기사 제목]
{topic}

[기사 핵심 내용]
{summary_facts[:1200]}

JSON만 출력:
{{"main_protagonists": ["이름1"], "supporting_people": ["이름2"], "article_type": "person_issue"}}"""
    for model_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
        try:
            resp = client.models.generate_content(model=model_name, contents=prompt, **_fast_flash_kwargs(model_name))
            parsed = _extract_json_block(resp.text or "")
            mains = [str(x).strip() for x in (parsed.get("main_protagonists") or []) if str(x).strip()]
            sups = [str(x).strip() for x in (parsed.get("supporting_people") or []) if str(x).strip()]
            atype = str(parsed.get("article_type") or "scene_report").strip()
            if atype not in ("scene_report", "person_issue"):
                atype = "scene_report"
            if mains or sups:
                return mains, sups, atype
        except Exception:
            continue
    return [], [], "scene_report"


def _imread_unicode(path: Path) -> np.ndarray | None:
    try:
        arr = np.fromfile(str(path), dtype=np.uint8)
        if arr.size == 0:
            return None
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _imwrite_unicode(path: Path, bgr: np.ndarray, quality: int = 94) -> bool:
    try:
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        buf.tofile(str(path))
        return True
    except Exception:
        return False


def _trim_solid_borders(bgr: np.ndarray) -> np.ndarray:
    """단색(검정/흰색) 외곽 레터박스 테두리를 제거한다."""
    if bgr is None or bgr.size == 0:
        return bgr
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    row_std = gray.std(axis=1)
    row_mean = gray.mean(axis=1)
    col_std = gray.std(axis=0)
    col_mean = gray.mean(axis=0)

    def _is_border(m, s):
        return (s < 10.0) and (m < 32.0 or m > 240.0)

    top = 0
    while top < h // 3 and _is_border(row_mean[top], row_std[top]):
        top += 1
    bot = h - 1
    while bot > (2 * h) // 3 and _is_border(row_mean[bot], row_std[bot]):
        bot -= 1
    left = 0
    while left < w // 3 and _is_border(col_mean[left], col_std[left]):
        left += 1
    right = w - 1
    while right > (2 * w) // 3 and _is_border(col_mean[right], col_std[right]):
        right -= 1

    if bot - top >= 180 and right - left >= 180:
        return bgr[top : bot + 1, left : right + 1]
    return bgr


def _find_divider_runs(means: np.ndarray, stds: np.ndarray, total_len: int, min_band: int = 4) -> List[Tuple[int, int]]:
    """검은 띠 또는 흰색 구분선 구간(start, end)을 찾는다."""
    is_div = (stds < 11.0) & ((means < 34.0) | (means > 240.0))
    runs: List[Tuple[int, int]] = []
    start = None
    margin = max(24, int(total_len * 0.08))
    for i, flag in enumerate(is_div):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if (i - start) >= min_band and start > margin and i < (total_len - margin):
                runs.append((start, i))
            start = None
    if start is not None and (total_len - start) >= min_band and start > margin and start < (total_len - margin):
        runs.append((start, total_len))
    return runs


def _detect_and_split_collage(img_path: Path, out_dir: Path) -> List[Path]:
    """
    OpenCV로 검은 띠/흰 선 구분선을 검출해 다단 합성이미지이면 깨끗한 단일 컷들로 분리한다.
    분리가 일어나지 않으면 빈 리스트를 반환한다.
    """
    bgr = _imread_unicode(img_path)
    if bgr is None:
        return []
    bgr = _trim_solid_borders(bgr)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape

    h_runs = _find_divider_runs(gray.mean(axis=1), gray.std(axis=1), h, min_band=4)
    v_runs = _find_divider_runs(gray.mean(axis=0), gray.std(axis=0), w, min_band=4)

    segments_y: List[Tuple[int, int]] = []
    if h_runs:
        prev = 0
        for s, e in h_runs:
            if s - prev >= 180:
                segments_y.append((prev, s))
            prev = e
        if h - prev >= 180:
            segments_y.append((prev, h))
    if len(segments_y) < 2 and (h / max(1, w)) >= 1.55 and w >= 600:
        # 구분선 띠 없이 16:9 패널이 위아래로 밀착 적층된 세로 합성이미지 경계선 검출
        gf = gray.astype(np.float32)
        row_diff = np.abs(gf[1:, :] - gf[:-1, :]).mean(axis=1)
        med_diff = float(np.median(row_diff))
        thresh = max(25.0, med_diff * 3.2)
        min_gap = max(240, int(w * 0.35))
        margin_y = max(220, int(h * 0.12))
        seams: List[int] = []
        # 내림차순 피크 탐지 (인접 40px 억제)
        order = np.argsort(row_diff)[::-1]
        for idx_r in order:
            y_pos = int(idx_r) + 1
            if row_diff[idx_r] < thresh:
                break
            if y_pos < margin_y or y_pos > (h - margin_y):
                continue
            if any(abs(y_pos - s) < min_gap for s in seams):
                continue
            seams.append(y_pos)
        seams.sort()
        if seams:
            cand_y = []
            prev = 0
            for sy in seams:
                if sy - prev >= min_gap:
                    cand_y.append((prev, sy))
                prev = sy
            if h - prev >= min_gap:
                cand_y.append((prev, h))
            if len(cand_y) >= 2:
                segments_y = cand_y

    if len(segments_y) < 2:
        segments_y = [(0, h)]

    segments_x: List[Tuple[int, int]] = []
    if v_runs:
        prev = 0
        for s, e in v_runs:
            if s - prev >= 180:
                segments_x.append((prev, s))
            prev = e
        if w - prev >= 180:
            segments_x.append((prev, w))
    if len(segments_x) < 2:
        segments_x = [(0, w)]

    if len(segments_y) == 1 and len(segments_x) == 1:
        return []

    saved_cuts: List[Path] = []
    cut_idx = 1
    for y0, y1 in segments_y:
        for x0, x1 in segments_x:
            crop = _trim_solid_borders(bgr[y0:y1, x0:x1])
            ch, cw = crop.shape[:2]
            if cw < 300 or ch < 220:
                continue
            out_file = out_dir / f"split_{img_path.stem}_{cut_idx:02d}.jpg"
            if _imwrite_unicode(out_file, crop):
                saved_cuts.append(out_file)
                cut_idx += 1
    return saved_cuts


def _split_two_panel_center_seam(img_path: Path, out_dir: Path) -> List[Path]:
    """Gemini가 2분할 합성이미지로 판정한 사진에서 중앙 경계선(0.40~0.60)을 찾아 좌/우 또는 상/하 단일 컷으로 분리한다."""
    bgr = _imread_unicode(img_path)
    if bgr is None:
        return []
    bgr = _trim_solid_borders(bgr)
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)

    # 1) 상하 2분할 (세로형 또는 정사각 합성이미지)
    if h >= 440 and w >= 600 and (h / max(1, w)) >= 0.95:
        y_start = int(h * 0.42)
        y_end = int(h * 0.58)
        row_diff = np.abs(gray[y_start:y_end, :] - gray[y_start - 1 : y_end - 1, :]).mean(axis=1)
        seam_y = y_start + int(np.argmax(row_diff))
        if seam_y >= 220 and (h - seam_y) >= 220:
            top_crop = _trim_solid_borders(bgr[: max(1, seam_y - 2), :])
            bot_crop = _trim_solid_borders(bgr[min(h - 1, seam_y + 2) :, :])
            v_cuts: List[Path] = []
            for idx, crop in enumerate((top_crop, bot_crop), 1):
                ch, cw = crop.shape[:2]
                if cw < 600 or ch < 220:
                    continue
                out_file = out_dir / f"split2v_{img_path.stem}_{idx:02d}.jpg"
                if _imwrite_unicode(out_file, crop):
                    v_cuts.append(out_file)
            if len(v_cuts) == 2:
                return v_cuts

    # 2) 좌우 2분할 (가로형 합성이미지)
    if w < 640 or h < 220 or (w / max(1, h)) < 1.25:
        return []
    x_start = int(w * 0.42)
    x_end = int(w * 0.58)
    # 인접 열 간 평균 절대 차이(경계선에서 급격한 불연속 발생)
    col_diff = np.abs(gray[:, x_start:x_end] - gray[:, x_start - 1 : x_end - 1]).mean(axis=0)
    seam_x = x_start + int(np.argmax(col_diff))
    if seam_x < 300 or (w - seam_x) < 300:
        return []
    left_crop = _trim_solid_borders(bgr[:, : max(1, seam_x - 2)])
    right_crop = _trim_solid_borders(bgr[:, min(w - 1, seam_x + 2) :])
    cuts: List[Path] = []
    for idx, crop in enumerate((left_crop, right_crop), 1):
        ch, cw = crop.shape[:2]
        if cw < 280 or ch < 220:
            continue
        out_file = out_dir / f"split2_{img_path.stem}_{idx:02d}.jpg"
        if _imwrite_unicode(out_file, crop):
            cuts.append(out_file)
    return cuts if len(cuts) == 2 else []


def _audit_single_image_with_gemini(
    client,
    img_path: Path,
    topic: str,
    summary_facts: str,
    article_type: str = "scene_report",
    cut_context: str = "",
) -> dict:
    from google.genai import types

    img_bytes = img_path.read_bytes()
    ext = img_path.suffix.lower()
    mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")

    prompt = f"""당신은 뉴스 카드뉴스 제작팀의 엄격한 '수석 사진 감별사'입니다.
아래 기사 주제/요약과 첨부된 이미지를 실제 눈으로 보고 JSON으로만 정확히 판정하세요.

[기사 주제]
{topic}

[기사 핵심 내용]
{summary_facts[:1200]}
{f"{chr(10)}[배정 대상 컷 대본 맥락]{chr(10)}{cut_context}" if cut_context else ""}

[판정 기준 — 엄격 적용]
1. is_relevant (boolean):
   - 이 사진이 위 기사의 핵심 주제·작품 및 주인공과 실제로 직접 관련된 공식 보도사진/스틸컷/포스터인가?
   - **영화·드라마·공연·음반 등 작품 흥행·개봉·화제성 기사**라면 해당 작품의 공식 스틸컷, 공식 포스터, 해당 작품의 공식 제작발표회·프리미어·행사 보도사진은 모두 `is_relevant: true`로 정상 허용하세요.
   - 다른 연예인/다른 작품 사진, 마스크팩/화장품 셀카, 관련기사 썸네일, 배너 광고, 기사와 무관한 인물 사진이면 무조건 false.
2. is_collage (boolean):
   - 언론사가 여러 장면을 검은 띠·흰 선·경계선으로 이어 붙여 한 파일로 만든 2단/3단 합성이미지 또는 분할 캡처인가?
   - 여러 컷이 한 이미지 안에 붙어 있으면 무조건 true (단일 장면이면 false).
3. scene_desc (string):
   - 사진에 등장하는 인물 이름(알 수 없으면 외형)과 실제 행동을 한국어 1줄로 구체적 묘사.
   - 예: "아이유와 배우 허남준이 발코니에서 마주 보는 티저 장면", "빨간 안경을 쓴 이동진 평론가가 놀란 표정으로 바라보는 클로즈업"
4. cover_eligible (boolean) & cover_score (integer 1~10):
   - cover_eligible은 주인공의 눈과 표정이 정면 또는 반측면으로 선명하게 살아 있고, **인물이 화면 중앙(x축 35~65% 영역)에 안정적으로 배치 가능한** 단일 컷일 때만 true.
   - **고개를 푹 숙여 눈이 안 보이고 정수리만 보이는 사진, 뒷모습, 초점 나간 캡처, 합성이미지, 인물이 화면 한쪽 끝에 치우쳐 빈 의자·배경이 화면의 절반 이상을 차지하는 구석 사진**은 무조건 cover_eligible: false, cover_score: 1~3으로 판정(표지·엔딩 사용 영구 금지).
   - 8~10점: 눈과 표정이 선명한 정면·반측면 중앙 구도 단일 히어로 컷. 4~7점: 본문용 스틸컷.
4-1. is_head_down_or_crown (boolean):
   - 사진 속 주요 인물이 고개를 완전히 숙여 눈·코·입 등 얼굴 앞면이 전혀 보이지 않고 정수리/머리카락 위쪽만 보이거나, 완전한 뒷모습이거나, 초점이 심하게 무너져 얼굴 이목구비가 뭉개져 있으면 무조건 true (표지뿐만 아니라 본문·상하2단 카드에서도 전면 탈락).
   - 시선이 약간 아래를 향하더라도 눈·코·입 등 얼굴 표정이 선명하게 식별 가능하면 false.
   - **중요**: 사진에 사람이 아예 등장하지 않는 **매장 전경·제품·음식·자료 화면 등 사물/풍경 컷(`featured_people: []`)**은 정수리 사진이 아니므로 반드시 `is_head_down_or_crown: false`로 판정하세요.
5. is_archive_mismatch (boolean):
   - {"현재 기사는 열애설·결혼설·공식 입장·근황 등 '인물 이슈(person_issue)' 기사입니다. 기사의 주인공뿐만 아니라 관련 상대방(예: 커플·열애설 상대)이 선명하게 나온 깨끗한 공식석상·포토월·보도 프로필 사진 및 기사와 직접 관련된 매장·제품·브랜드 공간 사진(`featured_people: []`)도 관련 있음(`is_relevant: true`, `is_archive_mismatch: false`)으로 정상 허용하세요. 단, 기사 주인공이 아닌 다른 사람(셰프·게스트·제3자) 단독 컷이나 무관한 다인 그룹 사진은 무조건 `is_relevant: false`로 탈락시키세요." if article_type == "person_issue" else "방송 장면·사건 현장 기사인데 해당 방송/현장(의상·배경)과 무관한 **과거 행사 포토월·기자회견·인터뷰 스튜디오 등에서 다른 옷차림으로 웃거나 포즈를 취한 자료사진(예: 마이데일리 포토월)**이면 무조건 true (현장 스틸컷이면 false)."}
6. featured_people (array of strings):
   - 사진에 실제로 얼굴/모습이 등장하는 인물 이름 배열 (예: ["이서진"], ["이서진", "김광규"], ["장한나"]).
7. evidence_score (integer 1~10):
   - 8~10점: 기사의 핵심 사건·현장 상황·물증(예: 회의실 실수, 반창고, 탕비실·출근 현장 등)을 직접 보여주는 결정적 현장 사진
   - 4~7점: 기사와 관련된 일반 인물/근황 사진
   - 1~3점: 무관하거나 사건 가치가 없는 사진
8. has_bottom_text (boolean):
   - 사진의 하단 35% 영역(우리 카드뉴스 제목·본문이 들어갈 자리)에 인스타 스토리 원문 글씨, 방송 자막, 영상 자막, 큰 워터마크 텍스트가 박혀 있으면 무조건 true (깨끗하면 false).
8-1. has_watermark_or_video_ui (boolean):
   - 유튜버 로고/캐릭터 워터마크(예: '무비띵크' 등 캐릭터/채널 로고), 좌상단·우상단 등 모서리에 잘린 영상 로고/배지, 하단 영상 자막, 유튜브 플레이어 UI, 블로그 워터마크가 이미지 어디에든 포함되어 있으면 무조건 true.
   - 영화·연예 기사의 경우 반드시 공식 언론사 보도사진이나 공식 스틸컷·공식 포스터만 통과시키세요. 유튜버 리뷰/블로그 캡처 이미지로 보이면 무조건 true.
8-2. is_out_of_focus_or_silhouette (boolean):
   - 화면 대부분이 초점 나간(아웃포커싱·모션 블러) 흐릿한 컷이거나, 역광·어둠 등으로 인물의 얼굴 이목구비를 알아볼 수 없는 실루엣 컷이면 무조건 true.
   - 바닥 동판·명판·소품 등 전경 일부에만 초점이 맞고 뒤쪽 건물 전체나 주요 피사체가 심하게 흐릿하게(아웃포커싱) 날아간 사진도 cover_score를 3점 이하로 낮추고 is_out_of_focus_or_silhouette=true로 판정하세요.
   - 단, 배경만 흐리고 전경 주인공의 얼굴·눈이나 핵심 피사체가 또렷한 정상 스틸컷은 false.
8-3. is_distracting_closeup_or_gesture (boolean):
   - 얼굴이 화면을 지나치게 꽉 채우는 어색한 초근접(extreme close-up) 사진이거나, 손으로 코·입·턱·얼굴을 가리는 산만한 제스처 사진이면 화질이 좋아도 무조건 true(탈락 대상).
9. duplicate_group (string):
   - 시각적으로 같은 영상 장면/구도를 나타내는 짧은 영문 snake_case 키. 같은 의상·같은 배경의 연속 프레임도 동일 그룹으로 작성.
   - 다른 사진과 겹치지 않는 고유 장면이면 "unique_<특징>" 형태로 작성.
10. gaze_direction (string):
   - 사진 속 주요 인물의 얼굴/시선 방향을 판독해 `"left"`, `"right"`, `"front"` 중 하나로만 작성.
   - 인물이 화면 왼쪽을 향하거나 왼쪽을 바라보면 `"left"`, 화면 오른쪽을 향하거나 오른쪽을 바라보면 `"right"`, 정면/거의 정면을 바라보면 `"front"`.
11. identity_confidence (integer 1~10):
   - 사진 속 인물이 기사 속 해당 인물 본인(예: 정유미, 강타)임이 정면 또는 반측면에서 누구나 한눈에 알아볼 수 있을 만큼 확실하면 **8~10점**.
   - 다른 인물 의심, 극단적 측면, 조명 왜곡, 과도한 탈색/분장으로 본인 식별이 불명확하면 **1~7점** (즉시 탈락 대상).
   - 사진에 인물이 전혀 없는 매장 전경·제품·음식·자료 화면(`featured_people: []`)은 인물 식별 대상이 아니므로 **10점**을 부여하세요.
12. context_relevance_score (integer 1~5) & context_reason (string):
   - 이 사진이 위 기사의 본질적 주제(및 배정 대상 컷 대본 맥락)와 내용·분위기·상황 면에서 얼마나 일치하는지 **1~5점**으로 엄격히 평가하세요.
   - **컷 대본 맥락이 주어진 경우**, 그 컷의 핵심 키워드(예: '영화 스틸컷/장면', '아카데미 수상/트로피/시상식', '감독 촬영 현장', '서부극/총/모자' 등)가 사진 속에 실제로 보이는지 엄격히 채점하세요.
   - **1~2점 (즉시 탈락 대상)**: (a) 대본과 사진의 맥락이 어긋남 (예: 영화·추모·업적 기사인데 골프장·스포츠·무관한 사적 행사 사진), 또는 (b) '아카데미 수상/트로피'·'영화 스틸컷' 등 특정 장면 컷인데 그와 무관한 단순 행사 얼굴 클로즈업/포토월 사진만 있는 경우.
   - 5점: 해당 컷/기사의 핵심 사건·영화 장면·시상식과 100% 일치. 4점: 맥락에 잘 어울리는 공식 보도사진/스틸컷. 3점: 일반 인물/부고 컷으로 무난히 사용 가능.
12-1. topic_relevance (integer 1~10):
   - 이 사진이 **기사 제목·핵심 주제(Topic Lock)**와 실제로 일치하는지 **1~10점**으로 냉정하게 채점하세요.
   - **동명이인 교차 검증 필수**: 이름만 보지 말고, **기사의 분야·직업(예: 영화 제작사 대표 vs 검사/정치인)**과 **출처 기사 제목·맥락**이 실제로 일치하는지 함께 확인하세요.
   - **3점 이하 (무조건 탈락 대상)**: 사진 속 인물이 기사 본문에 언급된 감독·배우·관계자·핵심 인물이 아니거나, 영화·드라마·기업·작품 기사인데 전혀 무관한 정장 차림의 제3자(정치인·검사·공무원 등 동명이인 또는 추천기사 썸네일) 단독 사진이면 **반드시 1~3점**을 매기세요.
   - 8~10점: 작품 공식 포스터/스틸컷 또는 기사 핵심 인물 본인의 확실한 공식 사진. 4~7점: 주제와 관련 있는 일반 현장/보도 사진.
13. rejection_reason (string):
   - 탈락 사유가 있으면 한국어로 1줄 작성, 정상이면 "".

[출력 JSON 형식]
{{
  "is_relevant": true,
  "is_collage": false,
  "cover_eligible": true,
  "is_head_down_or_crown": false,
  "is_archive_mismatch": false,
  "featured_people": ["이서진"],
  "has_bottom_text": false,
  "has_watermark_or_video_ui": false,
  "is_out_of_focus_or_silhouette": false,
  "is_distracting_closeup_or_gesture": false,
  "scene_desc": "...",
  "cover_score": 8,
  "evidence_score": 9,
  "gaze_direction": "front",
  "identity_confidence": 9,
  "context_relevance_score": 5,
  "topic_relevance": 9,
  "context_reason": "기사의 핵심 영화/시상식 맥락과 정확히 일치",
  "duplicate_group": "...",
  "rejection_reason": ""
}}"""

    models = ("gemini-3.5-flash-lite", "gemini-3.5-flash")
    last_err = None
    for model_name in models:
        for wait_s in (0, 1):
            if wait_s:
                time.sleep(wait_s)
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=img_bytes, mime_type=mime),
                        prompt,
                    ],
                    **_fast_flash_kwargs(model_name),
                )
                parsed = _extract_json_block(resp.text or "")
                cov_elig = bool(parsed.get("cover_eligible", True))
                head_down = bool(parsed.get("is_head_down_or_crown", False))
                has_wm_ui = bool(parsed.get("has_watermark_or_video_ui", False))
                bad_focus_sil = bool(parsed.get("is_out_of_focus_or_silhouette", False))
                bad_closeup_gest = bool(parsed.get("is_distracting_closeup_or_gesture", False))
                cov_sc = int(parsed.get("cover_score") or 1)
                if not cov_elig or head_down or has_wm_ui or bad_focus_sil or bad_closeup_gest:
                    cov_elig = False
                    cov_sc = min(3, cov_sc)
                gaze_raw = str(parsed.get("gaze_direction") or "front").strip().lower()
                if gaze_raw not in ("left", "right", "front"):
                    gaze_raw = "front"
                id_conf = int(parsed.get("identity_confidence") or 8)
                ctx_score = int(parsed.get("context_relevance_score") or 4)
                topic_rel = int(parsed.get("topic_relevance") or 7)
                ctx_reason = str(parsed.get("context_reason") or "").strip()
                return {
                    "is_relevant": bool(parsed.get("is_relevant", False)),
                    "is_collage": bool(parsed.get("is_collage", False)),
                    "cover_eligible": cov_elig,
                    "is_head_down_or_crown": head_down,
                    "is_archive_mismatch": bool(parsed.get("is_archive_mismatch", False)),
                    "featured_people": [str(x).strip() for x in (parsed.get("featured_people") or []) if str(x).strip()],
                    "has_bottom_text": bool(parsed.get("has_bottom_text", False)),
                    "has_watermark_or_video_ui": has_wm_ui,
                    "is_out_of_focus_or_silhouette": bad_focus_sil,
                    "is_distracting_closeup_or_gesture": bad_closeup_gest,
                    "scene_desc": str(parsed.get("scene_desc") or "").strip(),
                    "cover_score": cov_sc,
                    "evidence_score": int(parsed.get("evidence_score") or 5),
                    "gaze_direction": gaze_raw,
                    "identity_confidence": id_conf,
                    "context_relevance_score": ctx_score,
                    "topic_relevance": topic_rel,
                    "context_reason": ctx_reason,
                    "duplicate_group": re.sub(r"[^a-z0-9_]", "_", str(parsed.get("duplicate_group") or "unique").lower()).strip("_") or "unique",
                    "rejection_reason": str(parsed.get("rejection_reason") or "").strip(),
                }
            except Exception as e:
                last_err = e
                continue
    raise RuntimeError(f"Gemini Vision 판독 실패 ({img_path.name}): {last_err}")


def _verify_same_person_as_anchor(
    client,
    anchor_path: Path,
    candidate_path: Path,
    protagonist_name: str,
) -> Tuple[bool, int, str]:
    """단독 주인공 기사에서 후보 사진 속 인물이 기준 사진(Anchor)과 동일 인물인지 Gemini Vision으로 교차 검증합니다."""
    from google.genai import types

    def _mime(p: Path) -> str:
        ext = p.suffix.lower()
        return "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")

    a_bytes = anchor_path.read_bytes()
    c_bytes = candidate_path.read_bytes()
    prompt = f"""당신은 뉴스 사진 인물 동일성 감별사입니다.
첫 번째 이미지는 기사 주인공 '{protagonist_name}'의 기준 사진(Anchor Photo)입니다.
두 번째 이미지에 등장하는 사람이 첫 번째 이미지의 '{protagonist_name}' 본인과 동일 인물인지 얼굴 이목구비·연령대·외형을 엄격하게 비교하세요.

[판정 규칙]
- 두 번째 이미지에 다른 사람(예: 셰프, 게스트, 전혀 다른 연령/얼굴의 인물)이 단독으로 나오면 무조건 `same_person_as_anchor: false`, `anchor_confidence: 1~3`으로 판정하세요.
- 두 번째 이미지에 주인공 본인이 분명히 등장하면 `same_person_as_anchor: true`, `anchor_confidence: 8~10`으로 판정하세요.

JSON으로만 응답하세요:
{{"same_person_as_anchor": true, "anchor_confidence": 9, "reason": "이유 1줄"}}"""

    for model_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=a_bytes, mime_type=_mime(anchor_path)),
                    types.Part.from_bytes(data=c_bytes, mime_type=_mime(candidate_path)),
                    prompt,
                ],
                **_fast_flash_kwargs(model_name),
            )
            parsed = _extract_json_block(resp.text or "")
            same = bool(parsed.get("same_person_as_anchor", False))
            conf = int(parsed.get("anchor_confidence") or 1)
            reason = str(parsed.get("reason") or "").strip()
            return same, conf, reason
        except Exception:
            continue
    return True, 8, ""


def _quarantine_photo(src_path: Path, rejected_dir: Path) -> str:
    rejected_dir.mkdir(parents=True, exist_ok=True)
    dst = rejected_dir / src_path.name
    if dst.exists():
        dst = rejected_dir / f"{src_path.stem}_{int(time.time() * 1000) % 10000}{src_path.suffix}"
    if src_path.exists():
        shutil.copy2(src_path, dst)
    return str(dst)


def _fetch_anchor_reference_photo(
    client,
    protagonist: str,
    other_people: List[str],
    temp_dir: Path,
) -> Path | None:
    """기사 내 캡션 확인 단독 사진이 없을 때 '주인공 포토/프로필' 단독 보도기사에서 기준 사진(Anchor) 1장 확보."""
    try:
        from news_ingestor import _search_naver_news_urls, _extract_article_and_photo, _download_valid_press_photos
    except Exception:
        return None

    queries = [f"{protagonist} 포토", f"{protagonist} 프로필"]
    seen_u = set()
    seen_h = set()
    for q in queries:
        urls = _search_naver_news_urls(q, max_urls=10)
        for u in urls:
            art = _extract_article_and_photo(u)
            if not art.get("ok"):
                continue
            title_t = art.get("title") or ""
            if protagonist not in title_t:
                continue
            if any(op in title_t for op in other_people):
                continue
            meta_map = art.get("photo_meta_map") or {}
            good_cands = []
            for cu in (art.get("photo_candidates") or []):
                m = meta_map.get(cu) or {}
                cap_s = f"{m.get('img_desc', '')} {m.get('alt', '')} {m.get('caption', '')}"
                if protagonist in cap_s and not any(op in cap_s for op in other_people):
                    good_cands.append(cu)
            if not good_cands:
                continue
            saved = _download_valid_press_photos(
                good_cands[:3], temp_dir, start_idx=90, seen_hashes=seen_h, seen_urls=seen_u, max_count=2, referer=u
            )
            for s in saved:
                cand_p = Path(s["local_path"])
                safe_tag = re.sub(r"[^0-9A-Za-z가-힣]+", "_", protagonist).strip("_") or "p"
                anchor_p = temp_dir / f"anchor_ref_{safe_tag}.jpg"
                try:
                    verdict = _audit_single_image_with_gemini(client, cand_p, title_t, title_t, article_type="person_issue")
                    if (
                        verdict.get("is_relevant")
                        and not verdict.get("is_collage")
                        and not verdict.get("is_head_down_or_crown")
                        and len(verdict.get("featured_people") or []) <= 1
                        and int(verdict.get("cover_score", 0)) >= 7
                    ):
                        shutil.copy2(cand_p, anchor_p)
                        try:
                            cand_p.unlink()
                        except OSError:
                            pass
                        print(f"  [Anchor 확보] 외부 단독 보도기사({art.get('outlet', '')})에서 '{protagonist}' 기준 사진 확정")
                        return anchor_p
                except Exception:
                    continue
    return None


def _select_anchor_photo(
    client,
    passed_pool: List[dict],
    protagonist: str,
    other_people: List[str],
    temp_dir: Path,
) -> Tuple[Path | None, str]:
    """
    1단계 Anchor 확정:
    HTML 캡션(img_desc/alt)과 기사 제목 모두에 주인공 이름이 명시되고 타인 이름이 없는
    가장 선명한 단독 정면 컷 1장을 anchor_photo로 지정한다.
    """
    strict_cands = []
    relaxed_cands = []
    for it in passed_pool:
        if it.get("is_collage") or it.get("is_head_down_or_crown"):
            continue
        f_people = it.get("featured_people") or []
        if len(f_people) > 1:
            continue
        if f_people and not any(_person_matches(fp, protagonist) for fp in f_people):
            continue
        if f_people and any(_person_matches(fp, op) for fp in f_people for op in other_people):
            continue
        cap_str = f"{it.get('img_desc', '')} {it.get('alt', '')} {it.get('caption', '')}"
        title_str = str(it.get("article_title") or "")
        cap_has_main = protagonist in cap_str
        cap_no_other = not any(op in cap_str for op in other_people)
        title_has_main = protagonist in title_str
        title_no_other = not any(op in title_str for op in other_people)

        lp = Path(str(it.get("local_photo_path") or ""))
        if not lp.exists():
            continue
        sharp = _measure_laplacian_sharpness(lp)
        score_key = (
            1 if title_no_other else 0,
            1 if it.get("gaze_direction") == "front" else 0,
            int(it.get("cover_score", 0)),
            sharp,
            int(it.get("width", 0)) * int(it.get("height", 0)),
        )
        if cap_has_main and cap_no_other and title_has_main:
            strict_cands.append((score_key, it, lp))
        elif title_has_main and title_no_other and int(it.get("cover_score", 0)) >= 8:
            relaxed_cands.append((score_key, it, lp))

    if strict_cands:
        strict_cands.sort(key=lambda x: x[0], reverse=True)
        _, win_it, win_lp = strict_cands[0]
        print(f"  [Anchor 확정] 캡션+제목 본인 검증 완료 -> {win_lp.name} ({win_it.get('outlet', '')})")
        return win_lp, "article_caption_verified"

    ext_anchor = _fetch_anchor_reference_photo(client, protagonist, other_people, temp_dir)
    if ext_anchor and ext_anchor.exists():
        return ext_anchor, "external_photo_profile_search"

    if relaxed_cands:
        relaxed_cands.sort(key=lambda x: x[0], reverse=True)
        _, win_it, win_lp = relaxed_cands[0]
        print(f"  [Anchor 차선] 단독 제목+고화질 검증 -> {win_lp.name} ({win_it.get('outlet', '')})")
        return win_lp, "solo_title_verified"

    return None, "none"


def _verify_pool_against_multi_anchors(
    client,
    anchors: List[Tuple[str, Path]],
    main_protagonists: List[str],
    passed_pool: List[dict],
    work_dir: Path,
    rejected_dir: Path,
    rejected_records: List[dict],
) -> List[dict]:
    """
    복수 주인공(2인 이상) 기사 전용 '제3자 혼입 원천 차단' 비교 모음판 일괄 대조:
    - 각 주인공마다 개별 기준 사진(Anchor)을 비교 모음판 상단에 배치한다.
    - 단독 컷: 사진 속 유일한 인물이 주인공 중 1명의 기준 사진과 일치(확신도 8점↑)해야 통과.
    - 2인 이상 사진(커플/단체 컷): 사진 속에 등장하는 '모든 인물'이 main_protagonists의 기준 사진들과
      일치(확신도 8점↑)해야만 통과시키며, 주인공 중 1명만 일치하고 제3자가 섞인 사진은 즉시 탈락시킨다.
    """
    from PIL import ImageDraw
    from google.genai import types

    if not anchors or not passed_pool:
        return passed_pool

    anchor_resolved_set = {str(p.resolve()) for _, p in anchors if p and p.exists()}
    batch_size = max(1, 9 - len(anchors))
    kept: List[dict] = []
    protagonist_list_str = ", ".join(main_protagonists)

    for b_idx in range(0, len(passed_pool), batch_size):
        batch = passed_pool[b_idx : b_idx + batch_size]
        cells: List[Tuple[str, Path]] = [(f"ANCHOR:{name}", p) for name, p in anchors] + [
            (f"{i:02d}", Path(str(it["local_photo_path"]))) for i, it in enumerate(batch, 1)
        ]
        cell_w, cell_h = 420, 480
        cols = min(3, len(cells))
        rows = (len(cells) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (20, 22, 26))
        sd = ImageDraw.Draw(sheet)

        for idx_c, (label, img_p) in enumerate(cells):
            r_i, c_i = divmod(idx_c, cols)
            x0, y0 = c_i * cell_w, r_i * cell_h
            is_anchor = label.startswith("ANCHOR:")
            if is_anchor:
                sd.rectangle([x0 + 2, y0 + 2, x0 + cell_w - 3, y0 + cell_h - 3], outline=(0, 220, 255), width=4)
            try:
                with Image.open(img_p) as cim:
                    thumb = cim.convert("RGB")
                    thumb.thumbnail((cell_w - 20, cell_h - 52), Image.Resampling.LANCZOS)
                    tx = x0 + (cell_w - thumb.width) // 2
                    ty = y0 + 38 + ((cell_h - 48) - thumb.height) // 2
                    sheet.paste(thumb, (tx, ty))
            except Exception:
                pass
            tag = f"[00-{idx_c + 1}] {label}" if is_anchor else f"[{label}] CANDIDATE"
            bg_col = (0, 120, 160) if is_anchor else (15, 15, 20)
            sd.rectangle([x0 + 8, y0 + 8, x0 + cell_w - 8, y0 + 34], fill=bg_col)
            sd.text((x0 + 14, y0 + 14), tag, fill=(255, 255, 255))

        sheet_path = work_dir / f"comparison_sheet_multi_{b_idx // batch_size + 1}.jpg"
        sheet.save(sheet_path, quality=92)
        sheet_bytes = sheet_path.read_bytes()

        anchor_desc = "\n".join(f"- [00-{i}] **{name}** 기준 사진(100% 본인)" for i, (name, _) in enumerate(anchors, 1))
        prompt = f"""당신은 복수 주인공 기사의 안면 식별 포렌식 감별사입니다.
이 기사의 진짜 주인공은 다음 {len(main_protagonists)}명뿐입니다: [{protagonist_list_str}]
첨부된 비교 모음판(Comparison Sheet) 상단의 기준 사진(ANCHOR)은 다음과 같습니다:
{anchor_desc}

[01]부터 [{len(batch):02d}]까지 각 후보 사진을 아래 절대 규칙에 따라 매우 엄격하게 판정하세요:
1. **단독 컷(1명 등장)**: 사진 속 인물이 위 기준 사진의 주인공 중 1명과 눈·코·입·얼굴형이 완전히 일치(확신도 8~10점)할 때만 `all_people_are_protagonists: true`.
2. **2인 이상 사진(커플·단체 컷)**:
   - **"주인공 중 1명만 일치"하면 절대 통과시키지 마세요!**
   - 사진 속에 보이는 **모든 인물(전원)**이 위 기준 사진의 주인공들({protagonist_list_str})과 물리적으로 일치(각각 확신도 8~10점)해야만 `all_people_are_protagonists: true, has_third_party: false`로 판정하세요.
   - 주인공 1명과 **제3자(다른 배우·동료·관계자·일반인 등 기준 사진에 없는 인물)**가 단 1명이라도 함께 찍혀 있으면 예외 없이 `all_people_are_protagonists: false, has_third_party: true`로 판정하세요!
3. 흐릿하거나 가려져 전원 동일인 확신이 없으면 `min_confidence`를 7 이하로 낮추고 `all_people_are_protagonists: false`로 판정하세요.

JSON으로만 출력하세요:
{{
  "results": [
    {{"index": 1, "all_people_are_protagonists": true, "has_third_party": false, "min_confidence": 9, "matched_protagonists": ["김선호", "고윤정"], "reason": "두 인물 모두 00-1, 00-2 기준 사진과 이목구비 완벽 일치"}},
    {{"index": 2, "all_people_are_protagonists": false, "has_third_party": true, "min_confidence": 2, "matched_protagonists": ["고윤정"], "reason": "여성은 고윤정이나 함께 찍힌 남성 2명이 김선호 기준 사진과 다른 제3자"}}
  ]
}}"""
        verdicts_by_idx = {}
        for m_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
            try:
                resp = client.models.generate_content(
                    model=m_name,
                    contents=[types.Part.from_bytes(data=sheet_bytes, mime_type="image/jpeg"), prompt],
                    **_fast_flash_kwargs(m_name),
                )
                parsed = _extract_json_block(resp.text or "")
                for row in (parsed.get("results") or []):
                    idx_r = int(row.get("index") or 0)
                    if 1 <= idx_r <= len(batch):
                        verdicts_by_idx[idx_r] = {
                            "all_ok": bool(row.get("all_people_are_protagonists", False)),
                            "has_third_party": bool(row.get("has_third_party", False)),
                            "min_confidence": int(row.get("min_confidence") or 1),
                            "matched_protagonists": [str(x).strip() for x in (row.get("matched_protagonists") or [])],
                            "reason": str(row.get("reason") or "").strip(),
                        }
                if verdicts_by_idx:
                    break
            except Exception:
                continue

        for i, it in enumerate(batch, 1):
            lp = Path(str(it.get("local_photo_path") or ""))
            if str(lp.resolve()) in anchor_resolved_set:
                it["same_person_as_anchor"] = True
                it["anchor_confidence"] = 10
                kept.append(it)
                continue
            v = verdicts_by_idx.get(i)
            if v is None:
                q_path = _quarantine_photo(lp, rejected_dir)
                rejected_records.append({
                    "original_filename": lp.name,
                    "outlet": it.get("outlet", ""),
                    "reason": "복수 주인공 기준 사진(Anchor) 대조 응답 누락으로 보수적 탈락",
                    "quarantine_path": q_path,
                    "scene_desc": it.get("scene_desc", ""),
                })
                print(f"    -> [복수 Anchor 대조 탈락] {lp.name} | 응답 누락")
                continue

            all_ok = v["all_ok"]
            has_third = v["has_third_party"]
            conf = v["min_confidence"]
            it["same_person_as_anchor"] = (all_ok and not has_third)
            it["anchor_confidence"] = conf
            it["anchor_reason"] = v["reason"]

            if not all_ok or has_third or conf < 8:
                q_path = _quarantine_photo(lp, rejected_dir)
                reason = f"복수 주인공 제3자 혼입/불일치 탈락 (all_ok={all_ok}, third_party={has_third}, conf={conf}/10): {v['reason']}"
                rejected_records.append({
                    "original_filename": lp.name,
                    "outlet": it.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": it.get("scene_desc", ""),
                })
                print(f"    -> [복수 Anchor 대조 탈락] {lp.name} | third_party={has_third}, conf={conf}/10 | {v['reason']}")
            else:
                kept.append(it)
                print(f"    -> [복수 Anchor 대조 통과] {lp.name} | conf={conf}/10 | {v['reason']}")
    return kept


def _verify_pool_against_anchor(
    client,
    anchor_path: Path,
    protagonist: str,
    passed_pool: List[dict],
    work_dir: Path,
    rejected_dir: Path,
    rejected_records: List[dict],
    strict_single_protagonist: bool = True,
) -> List[dict]:
    """
    2단계: anchor_photo를 맨 왼쪽 [00] 기준에 두고 나머지 후보를 번호 붙여 비교 모음판(Comparison Sheet)으로 만든 뒤
    Gemini Vision으로 눈·코·입·얼굴형·광대·치아 등 물리적 동일 인물 여부를 일괄 대조한다.
    """
    from PIL import ImageDraw
    from google.genai import types

    if not anchor_path or not anchor_path.exists() or not passed_pool:
        return passed_pool

    batch_size = 8
    kept: List[dict] = []
    face_check_pool: List[dict] = []
    inst_kws = ("헌법재판소", "대법원", "청사", "심판정", "법정", "국회", "전경")
    for it in passed_pool:
        sd_cap = f"{it.get('scene_desc', '')} {it.get('caption', '')}"
        if it.get("is_institution_exterior") or (not (it.get("featured_people") or []) and any(k in sd_cap for k in inst_kws)):
            kept.append(it)
            print(f"    -> [기관/장소 컷 Anchor 대조 면제] {Path(str(it.get('local_photo_path') or '')).name}")
        else:
            face_check_pool.append(it)

    anchor_resolved = str(anchor_path.resolve())

    for b_idx in range(0, len(face_check_pool), batch_size):
        batch = face_check_pool[b_idx : b_idx + batch_size]
        # [00] Anchor + [01..len(batch)] 후보
        cells = [("ANCHOR", anchor_path)] + [(f"{i:02d}", Path(str(it["local_photo_path"]))) for i, it in enumerate(batch, 1)]
        cell_w, cell_h = 420, 480
        cols = min(3, len(cells))
        rows = (len(cells) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (20, 22, 26))
        sd = ImageDraw.Draw(sheet)

        for idx_c, (label, img_p) in enumerate(cells):
            r_i, c_i = divmod(idx_c, cols)
            x0, y0 = c_i * cell_w, r_i * cell_h
            if idx_c == 0:
                sd.rectangle([x0 + 2, y0 + 2, x0 + cell_w - 3, y0 + cell_h - 3], outline=(0, 220, 255), width=4)
            try:
                with Image.open(img_p) as cim:
                    thumb = cim.convert("RGB")
                    thumb.thumbnail((cell_w - 20, cell_h - 52), Image.Resampling.LANCZOS)
                    tx = x0 + (cell_w - thumb.width) // 2
                    ty = y0 + 38 + ((cell_h - 48) - thumb.height) // 2
                    sheet.paste(thumb, (tx, ty))
            except Exception:
                pass
            tag = f"[00] ANCHOR ({protagonist})" if idx_c == 0 else f"[{label}] CANDIDATE"
            bg_col = (0, 120, 160) if idx_c == 0 else (15, 15, 20)
            sd.rectangle([x0 + 8, y0 + 8, x0 + cell_w - 8, y0 + 34], fill=bg_col)
            sd.text((x0 + 14, y0 + 14), tag, fill=(255, 255, 255))

        sheet_path = work_dir / f"comparison_sheet_{b_idx // batch_size + 1}.jpg"
        sheet.save(sheet_path, quality=92)
        sheet_bytes = sheet_path.read_bytes()

        prompt = f"""당신은 안면 식별 전문 포렌식 감별사입니다.
첨부된 비교 모음판(Comparison Sheet)의 맨 왼쪽 위 **[00] ANCHOR** 사진 속 인물('{protagonist}')이 절대적인 기준(100% 본인)입니다.
[01]부터 [{len(batch):02d}]까지 각 후보 사진 속 인물이 **[00] 기준 사진 속 인물과 눈·눈썹·코끝·콧볼·입술·치아·광대뼈·턱선·얼굴형 등 이목구비상 물리적으로 완전히 같은 사람(`same_person_as_anchor`)인지** 매우 엄격하게 대조 판정하세요.

주의:
- 한국 여배우·연예인은 헤어스타일이나 메이크업이 비슷해 보여도 이목구비(눈매, 코 길이, 광대, 하관)가 다르면 완전히 다른 사람입니다.
- 조금이라도 다른 사람 같거나(예: 다른 순위 배우), 얼굴이 너무 흐릿해 동일인 확신이 서지 않으면 무조건 `same_person_as_anchor: false` 또는 `anchor_confidence: 1~7`로 판정하세요.
- `anchor_confidence`: 8~10점은 이목구비가 물리적으로 100% 동일 인물임이 확실할 때만 부여하세요.

JSON으로만 출력하세요:
{{
  "results": [
    {{"index": 1, "same_person_as_anchor": true, "anchor_confidence": 9, "reason": "눈매·코·하관이 00번 기준 사진과 완전히 동일"}},
    {{"index": 2, "same_person_as_anchor": false, "anchor_confidence": 2, "reason": "얼굴형과 눈매·광대 구조가 00번과 다른 인물"}}
  ]
}}"""
        verdicts_by_idx = {}
        for m_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
            try:
                resp = client.models.generate_content(
                    model=m_name,
                    contents=[types.Part.from_bytes(data=sheet_bytes, mime_type="image/jpeg"), prompt],
                    **_fast_flash_kwargs(m_name),
                )
                parsed = _extract_json_block(resp.text or "")
                for row in (parsed.get("results") or []):
                    idx_r = int(row.get("index") or 0)
                    if 1 <= idx_r <= len(batch):
                        verdicts_by_idx[idx_r] = {
                            "same_person_as_anchor": bool(row.get("same_person_as_anchor", False)),
                            "anchor_confidence": int(row.get("anchor_confidence") or 1),
                            "reason": str(row.get("reason") or "").strip(),
                        }
                if verdicts_by_idx:
                    break
            except Exception:
                continue

        for i, it in enumerate(batch, 1):
            lp = Path(str(it.get("local_photo_path") or ""))
            if str(lp.resolve()) == anchor_resolved:
                it["same_person_as_anchor"] = True
                it["anchor_confidence"] = 10
                kept.append(it)
                continue
            v = verdicts_by_idx.get(i)
            if v is None:
                # 대조 응답 누락 시 보수적 유지(단독 기사가 아닐 때만) 또는 탈락
                if strict_single_protagonist:
                    q_path = _quarantine_photo(lp, rejected_dir)
                    rejected_records.append({
                        "original_filename": lp.name,
                        "outlet": it.get("outlet", ""),
                        "reason": "기준 사진(Anchor) 대조 응답 누락으로 보수적 탈락",
                        "quarantine_path": q_path,
                        "scene_desc": it.get("scene_desc", ""),
                    })
                    print(f"    -> [Anchor 대조 탈락] {lp.name} | 응답 누락")
                else:
                    kept.append(it)
                continue

            same = v["same_person_as_anchor"]
            conf = v["anchor_confidence"]
            it["same_person_as_anchor"] = same
            it["anchor_confidence"] = conf
            it["anchor_reason"] = v["reason"]

            if strict_single_protagonist and (not same or conf < 8):
                q_path = _quarantine_photo(lp, rejected_dir)
                reason = f"기준 사진(Anchor) 동일 인물 대조 탈락 (same={same}, 확신도={conf}/10): {v['reason']}"
                rejected_records.append({
                    "original_filename": lp.name,
                    "outlet": it.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": it.get("scene_desc", ""),
                })
                print(f"    -> [Anchor 대조 탈락] {lp.name} | same={same}, conf={conf}/10 | {v['reason']}")
            else:
                kept.append(it)
                print(f"    -> [Anchor 대조 통과] {lp.name} | same={same}, conf={conf}/10 | {v['reason']}")
    return kept


def _verify_caption_person_match(
    cap_text: str,
    main_protagonists: List[str],
    supporting_people: List[str],
    is_institution_exterior: bool = False,
) -> Tuple[bool, bool, str]:
    """
    사진 캡션(설명글) 기반 인물 검증 하드 룰:
    1) 캡션에 주인공 외 다른 인물(조연/타인 또는 이름+직함 패턴)이 명시되어 있으면 무조건 탈락(reject).
    2) 주인공이 지정된 기사에서는 캡션에 주인공 이름이 직접 포함된 사진만 표지 후보로 통과.
    반환: (is_rejected, cover_eligible_by_caption, reason)
    """
    cap = str(cap_text or "").strip()
    hits: List[str] = []
    for sp in (supporting_people or []):
        if sp and sp not in (main_protagonists or []) and sp in cap and sp not in hits:
            hits.append(sp)
    title_pat = re.compile(
        r"(?:^|[\s,·'\"(\[])([가-힣]{2,4})\s+(?:전\s+|현\s+)?(?:대법원장|대법관|헌법재판소장|헌법재판관|재판관|법원행정처장|"
        r"국회의원|의원|위원장|대표|대변인|장관|차관|총리|대통령|변호사|교수|단장|소추위원|판사|검사|시장|지사)(?:이|가|은|는|도|와|과|\s|$)"
    )
    skip_words = {
        "국회", "사법", "헌재", "대법", "정부", "여당", "야당", "법원", "경찰", "검찰", "재판", "당시", "이후", "이번", "관련",
        "민주당", "국민의힘", "혁신당", "개혁신당", "진보당", "무소속", "소속", "동료", "선배", "후배", "현직", "전직",
        "원내", "당내", "초선", "재선", "중진", "다선", "탄핵", "소추", "수석", "상임", "비례", "지역", "해당", "일부",
    }
    for m in title_pat.finditer(cap):
        cand = m.group(1)
        if cand not in (main_protagonists or []) and cand not in skip_words and not cand.endswith(("민주당", "의힘", "혁신당", "진보당", "당", "단", "부", "원")) and cand not in hits:
            hits.append(cand)
    has_main_in_cap = any(mp in cap for mp in (main_protagonists or []))
    if hits:
        if has_main_in_cap:
            non_event_others = []
            for op in hits:
                event_pat = re.compile(rf"{re.escape(op)}(?:\s+(?:전\s+|현\s+)?(?:대법원장|대법관|대통령|장관|대표|의원))?\s*(?:탄핵|소추|발의|심판|파면|반대|규탄|사퇴|기소|수사|재판)")
                if not event_pat.search(cap):
                    non_event_others.append(op)
            if non_event_others:
                return True, False, f"캡션 타인 명시 탈락({', '.join(non_event_others)} — 주인공과 다른 인물 오보 차단)"
        else:
            return True, False, f"캡션 타인 명시 탈락({', '.join(hits)} — 주인공과 다른 인물 오보 차단)"

    if main_protagonists and not is_institution_exterior:
        has_main_in_cap = any(mp in cap for mp in main_protagonists)
        if not has_main_in_cap:
            msg = "캡션 없음 — 표지 불가" if not cap else "캡션에 주인공 이름 미포함 — 표지 불가"
            return False, False, msg
        return False, True, "캡션 주인공 이름 일치 확인"
    return False, True, "기관 전경 폴백 또는 일반 이슈 통과"


def _fast_single_satisfied(pool: List[dict], main_protagonists: List[str]) -> bool:
    """1장 카드뉴스 Fast Track 조기 종료 조건: 단독=A급 1장, 2인=각 인물당 A급 1장씩(총 2장)."""
    if not pool:
        return False
    prots = [p for p in (main_protagonists or [])[:2] if str(p).strip()]
    if len(prots) >= 2:
        matched_ids = set()
        for name in prots:
            found = None
            for it in pool:
                pid = str(it.get("local_photo_path") or it.get("original_filename") or id(it))
                if pid in matched_ids:
                    continue
                fp = [str(x) for x in (it.get("featured_people") or [])]
                cap_s = f"{it.get('caption', '')} {it.get('scene_desc', '')}"
                if (any(name in x for x in fp) or name in cap_s) and int(it.get("context_relevance_score", 3)) >= 3 and int(it.get("identity_confidence", 8)) >= 8:
                    found = pid
                    break
            if not found:
                return False
            matched_ids.add(found)
        return True
    # 단독 또는 일반 이슈: A급(문맥 4↑ 또는 표지 6↑) 1장 이상 확보 시 즉시 종료
    return any(
        int(it.get("cover_score", 0)) >= 6 or int(it.get("context_relevance_score", 0)) >= 4
        for it in pool
    )


def audit_photos(
    raw_path: Path,
    out_path: Path | None = None,
    target_photos: int = 6,
    existing_manifest: Path | None = None,
    fast_single: bool = False,
) -> dict:
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    work_dir = raw_path.parent
    temp_dir = work_dir / "temp_press_photos"
    rejected_dir = work_dir / "rejected_photos"
    rejected_dir.mkdir(parents=True, exist_ok=True)

    press_photos = raw.get("press_photos") or []
    topic = str(raw.get("topic") or raw.get("search_keywords") or "").strip()
    facts_list = raw.get("facts") or []
    summary_facts = "\n".join(str(x) for x in facts_list[:6]) + "\n" + str(raw.get("source_excerpt") or "")[:900]

    # photo_meta.json 로드 (HTML 캡션·alt·직전/직후 문단·사전 하드컷 이력)
    photo_meta_path = work_dir / "photo_meta.json"
    photo_meta_by_file = {}
    pre_rejected_records: List[dict] = []
    meta_mains: List[str] = list(raw.get("main_protagonists") or [])
    meta_others: List[str] = list(raw.get("other_mentioned_people") or [])
    if photo_meta_path.exists():
        try:
            pm_doc = json.loads(photo_meta_path.read_text(encoding="utf-8"))
            if not meta_mains and pm_doc.get("main_protagonists"):
                meta_mains = list(pm_doc["main_protagonists"])
            if not meta_others and pm_doc.get("other_mentioned_people"):
                meta_others = list(pm_doc["other_mentioned_people"])
            for pm in (pm_doc.get("photos") or []):
                fn = str(pm.get("filename") or "")
                if fn:
                    photo_meta_by_file[fn] = pm
                if pm.get("caption_hard_cut"):
                    pre_rejected_records.append({
                        "original_filename": fn,
                        "outlet": pm.get("outlet", ""),
                        "reason": pm.get("caption_rejection_reason") or "HTML 캡션·alt 타인 이름표 하드컷",
                        "quarantine_path": pm.get("quarantine_path", ""),
                        "scene_desc": pm.get("caption", ""),
                    })
        except Exception:
            pass

    client = _get_gemini_client()
    main_protagonists, supporting_people, article_type = _extract_protagonists_and_supporting(client, topic, summary_facts)
    if meta_mains:
        main_protagonists = meta_mains
    for op in meta_others:
        if op not in supporting_people and op not in main_protagonists:
            supporting_people.append(op)
    print(f"  [인물/유형 잠금] 유형={article_type} | 진짜 주인공: {main_protagonists or ['(미지정)']} | 게스트/조연·타인: {supporting_people or ['(없음)']}")

    # 기존 감별 결과 누적 로드 (추가 기사 탐색 시 기존 합격 사진 재활용)
    existing_approved: List[dict] = []
    existing_rejected: List[dict] = []
    already_audited_paths: set = set()
    already_audited_urls: set = set()
    already_audited_names: set = set()
    manifest_src = existing_manifest if (existing_manifest and existing_manifest.exists()) else None
    if manifest_src is not None:
        try:
            prev_m = json.loads(manifest_src.read_text(encoding="utf-8"))
            for it in (prev_m.get("approved") or []):
                lp = str(it.get("local_photo_path") or "")
                if lp and Path(lp).exists():
                    existing_approved.append(dict(it))
                    already_audited_paths.add(str(Path(lp).resolve()))
                    if it.get("image_url"):
                        already_audited_urls.add(str(it["image_url"]))
                    if it.get("original_filename"):
                        already_audited_names.add(str(it["original_filename"]))
                    if it.get("split_from"):
                        already_audited_names.add(str(it["split_from"]))
            for rj in (prev_m.get("rejected") or []):
                existing_rejected.append(dict(rj))
                if rj.get("original_filename"):
                    already_audited_names.add(str(rj["original_filename"]))
            if existing_approved:
                print(f"  [누적 감별] 기존 합격 사진 {len(existing_approved)}장 유지 -> 부족분({max(0, target_photos - len(existing_approved))}장)만 추가 감별")
        except Exception:
            pass

    # 1단계: OpenCV 경계선 검출로 다단 합성이미지 자동 분리
    expanded_candidates: List[dict] = []
    rejected_records: List[dict] = list(existing_rejected)
    seen_rej_keys = {(r.get("original_filename", ""), r.get("reason", "")) for r in rejected_records}
    for pr in pre_rejected_records:
        k = (pr.get("original_filename", ""), pr.get("reason", ""))
        if k not in seen_rej_keys:
            rejected_records.append(pr)
            seen_rej_keys.add(k)

    print(f"  [감별 1/3] 후보 사진 {len(press_photos)}장 합성 여부 검사 및 분리 중...")
    for item in press_photos:
        p = Path(str(item.get("local_photo_path") or ""))
        if not p.exists():
            continue
        p_res = str(p.resolve())
        img_u = str(item.get("image_url") or "")
        if p_res in already_audited_paths or (img_u and img_u in already_audited_urls) or p.name in already_audited_names:
            continue
        split_cuts = _detect_and_split_collage(p, temp_dir)
        if split_cuts:
            q_path = _quarantine_photo(p, rejected_dir)
            rejected_records.append({
                "original_filename": p.name,
                "outlet": item.get("outlet", ""),
                "reason": f"다단 합성이미지 -> 단일 컷 {len(split_cuts)}장으로 자동 분리",
                "quarantine_path": q_path,
                "scene_desc": "",
            })
            print(f"    -> [분리] {p.name} ({item.get('outlet', '')}) => 단일 컷 {len(split_cuts)}장 추출")
            for cut_p in split_cuts:
                with Image.open(cut_p) as im:
                    cw, ch = im.size
                new_item = dict(item)
                new_item["local_photo_path"] = str(cut_p)
                new_item["original_filename"] = cut_p.name
                new_item["width"] = cw
                new_item["height"] = ch
                new_item["split_from"] = p.name
                expanded_candidates.append(new_item)
        else:
            expanded_candidates.append(dict(item))

    # 2단계: Gemini Vision API 병렬 판독 (ThreadPoolExecutor max_workers=4, 목표/Fast Track 달성 시 Early Exit)
    passed_pool: List[dict] = list(existing_approved)
    if fast_single and _fast_single_satisfied(passed_pool, main_protagonists):
        print(f"  [Fast Track Early Exit] 기존 합격 사진으로 1장 제작 조건 충족 ({len(passed_pool)}장) -> 추가 감별 생략")
        batch_queue: List[dict] = []
    elif target_photos > 0 and len(passed_pool) >= target_photos:
        print(f"  [Early Stop] 기존 합격 사진 {len(passed_pool)}/{target_photos}장 확보 완료 -> 추가 감별 생략")
        batch_queue = []
    else:
        # 1차: 로컬 캡션 검사를 먼저 수행하여 불필요한 API 호출 차단
        batch_queue = []
        for item in expanded_candidates:
            p = Path(str(item.get("local_photo_path") or ""))
            if not p.exists():
                continue
            target_cut_idx = int(item.get("target_cut_index") or 0)
            if target_cut_idx > 0 and any(
                int(pp.get("target_cut_index") or 0) == target_cut_idx and int(pp.get("context_relevance_score", 0)) >= 4
                for pp in passed_pool
            ):
                print(f"    -> [컷 {target_cut_idx} Early Stop] 문맥 일치 4점↑ 사진 이미 확보됨 -> {p.name} 스킵")
                continue
            pm_info = photo_meta_by_file.get(p.name) or {}
            cap_text = str(
                item.get("caption")
                or pm_info.get("caption")
                or item.get("img_desc")
                or item.get("alt")
                or ""
            ).strip()
            is_ext_fallback = bool(item.get("is_institution_exterior") or pm_info.get("is_institution_exterior"))
            if not is_ext_fallback and any(k in cap_text for k in ("헌법재판소", "대법원", "청사", "심판정", "법정", "국회", "전경")):
                if not any(mp in cap_text for mp in main_protagonists):
                    is_ext_fallback = True
            print(f"    -> [후보 캡션] {p.name} | caption='{cap_text or '(캡션 없음)'}'")
            cap_rej, cap_cover_ok, cap_msg = _verify_caption_person_match(
                cap_text, main_protagonists, supporting_people, is_institution_exterior=is_ext_fallback
            )
            if cap_rej:
                q_path = _quarantine_photo(p, rejected_dir)
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "caption": cap_text,
                    "reason": cap_msg,
                    "quarantine_path": q_path,
                    "scene_desc": cap_text,
                })
                print(f"    -> [캡션 탈락] {p.name} | {cap_msg}")
                continue
            prep = dict(item)
            prep["_p"] = p
            prep["_cap_text"] = cap_text
            prep["_is_ext_fallback"] = is_ext_fallback
            prep["_cap_cover_ok"] = cap_cover_ok
            prep["_audit_atype"] = "scene_report" if is_ext_fallback else article_type
            prep["_cut_ctx"] = str(item.get("cut_context") or "").strip()
            batch_queue.append(prep)

        if fast_single:
            max_fast_cands = 6 if len(main_protagonists) >= 2 else 3
            if len(batch_queue) > max_fast_cands:
                print(f"  [Fast Track] 1장 카드뉴스 후보 상한 적용: {len(batch_queue)}장 -> {max_fast_cands}장")
                batch_queue = batch_queue[:max_fast_cands]
        print(f"  [감별 2/3] Gemini Vision 병렬 판독 시작 ({len(batch_queue)}장, max_workers=4, 목표={target_photos}장)...")

    batch_size = 4
    stop_early = False
    for b_start in range(0, len(batch_queue), batch_size):
        if stop_early:
            break
        cur_batch = batch_queue[b_start:b_start + batch_size]
        verdicts_by_idx: dict = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            future_map = {
                ex.submit(
                    _audit_single_image_with_gemini,
                    client,
                    prep["_p"],
                    topic,
                    summary_facts,
                    prep["_audit_atype"],
                    prep["_cut_ctx"],
                ): bi
                for bi, prep in enumerate(cur_batch)
            }
            for fut in concurrent.futures.as_completed(future_map):
                bi = future_map[fut]
                try:
                    verdicts_by_idx[bi] = fut.result()
                except Exception as exc:
                    verdicts_by_idx[bi] = {
                        "is_relevant": False,
                        "is_collage": False,
                        "rejection_reason": f"병렬 판독 예외: {str(exc)[:80]}",
                        "scene_desc": "",
                        "context_relevance_score": 0,
                        "topic_relevance": 0,
                        "identity_confidence": 0,
                        "cover_score": 0,
                        "evidence_score": 0,
                    }

        for bi, prep in enumerate(cur_batch):
            if fast_single and _fast_single_satisfied(passed_pool, main_protagonists):
                print(f"  [Fast Track Early Exit] 필수 A급 사진 확보 완료 ({len(passed_pool)}장) -> 남은 후보 판독 즉시 중단")
                stop_early = True
                break
            if target_photos > 0 and len(passed_pool) >= target_photos:
                print(f"  [Early Stop] 목표 합격 사진 {len(passed_pool)}/{target_photos}장 달성 -> 남은 후보 감별 즉시 중단")
                stop_early = True
                break
            p = prep["_p"]
            cap_text = prep["_cap_text"]
            is_ext_fallback = prep["_is_ext_fallback"]
            cap_cover_ok = prep["_cap_cover_ok"]
            item = {k: v for k, v in prep.items() if not k.startswith("_")}
            verdict = verdicts_by_idx[bi]
            item_out = dict(item)
            item_out["caption"] = cap_text
            item_out["is_institution_exterior"] = is_ext_fallback
            item_out["caption_cover_verified"] = cap_cover_ok
            item_out.update(verdict)

            if int(verdict.get("topic_relevance", 7)) <= 3:
                q_path = _quarantine_photo(p, rejected_dir)
                reason = f"주제 일치(Topic Lock) 미달 탈락(topic_relevance={verdict.get('topic_relevance')}/10 <= 3): {verdict.get('context_reason') or verdict['rejection_reason']}"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [Topic Lock 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if int(verdict.get("context_relevance_score", 4)) < 3:
                q_path = _quarantine_photo(p, rejected_dir)
                reason = f"대본-사진 문맥 불일치 탈락(점수={verdict.get('context_relevance_score')}/5 < 3): {verdict.get('context_reason') or verdict['rejection_reason']}"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [문맥 불일치 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if not verdict["is_relevant"]:
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "기사 주제·주인공과 무관한 이미지"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [탈락] {p.name} | 무관함: {reason} ({verdict['scene_desc']})")
                continue

            if verdict.get("has_watermark_or_video_ui"):
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "유튜브·블로그 워터마크/잘린 로고/영상 자막 캡처 차단"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [워터마크/영상캡처 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if verdict.get("is_out_of_focus_or_silhouette"):
                rej_r = str(verdict.get("rejection_reason") or "")
                sd_r = str(verdict.get("scene_desc") or "")
                if is_ext_fallback and ("주요 인물이" in rej_r or "배경 건물에 초점" in rej_r) and not any(w in sd_r for w in ("동판", "바닥", "명판")):
                    verdict["is_out_of_focus_or_silhouette"] = False
                    item_out["is_out_of_focus_or_silhouette"] = False
            if verdict.get("is_out_of_focus_or_silhouette"):
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "화면 아웃포커싱·초점 불량 또는 얼굴 식별 불가 역광 실루엣 컷"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [초점불량/실루엣 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if verdict.get("is_distracting_closeup_or_gesture"):
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "어색한 초근접 또는 손으로 코·입·얼굴을 가리는 산만한 제스처 탈락"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [초근접/산만제스처 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if verdict.get("is_head_down_or_crown"):
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "고개 숙임·정수리·눈 안 보임/초점 불량 (표지 및 본문 사용 금지)"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [정수리/고개숙임 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if int(verdict.get("identity_confidence", 8)) < 8:
                q_path = _quarantine_photo(p, rejected_dir)
                reason = f"인물 본인 식별 불확실(identity_confidence={verdict.get('identity_confidence')}/10 < 8)"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [본인 식별 탈락] {p.name} | {reason} ({verdict['scene_desc']})")
                continue

            if verdict["is_collage"]:
                # 2분할 비교 합성 사진이면 중앙 경계선 기준으로 좌/우 단일 컷으로 자동 분리 후 재판독 시도
                split2_cuts = _split_two_panel_center_seam(p, temp_dir)
                if split2_cuts:
                    q_path = _quarantine_photo(p, rejected_dir)
                    rejected_records.append({
                        "original_filename": p.name,
                        "outlet": item.get("outlet", ""),
                        "reason": f"2분할 합성이미지 -> 단일 컷 {len(split2_cuts)}장으로 자동 분리",
                        "quarantine_path": q_path,
                        "scene_desc": verdict["scene_desc"],
                    })
                    print(f"    -> [2분할 분리] {p.name} => 단일 컷 {len(split2_cuts)}장 재판독")
                    for cut_p in split2_cuts:
                        sub_v = _audit_single_image_with_gemini(client, cut_p, topic, summary_facts, article_type=article_type)
                        if (
                            sub_v["is_relevant"]
                            and not sub_v["is_collage"]
                            and not sub_v.get("has_watermark_or_video_ui")
                            and not sub_v.get("is_out_of_focus_or_silhouette")
                            and not sub_v.get("is_head_down_or_crown")
                            and int(sub_v.get("identity_confidence", 8)) >= 8
                        ):
                            with Image.open(cut_p) as im:
                                cw, ch = im.size
                            up_m = _compute_upscale_metrics(cw, ch)
                            if not (up_m["can_split_v"] or up_m["can_split_h"]):
                                sq_path = _quarantine_photo(cut_p, rejected_dir)
                                rejected_records.append({
                                    "original_filename": cut_p.name,
                                    "outlet": item.get("outlet", ""),
                                    "reason": f"분리 컷 저해상도 탈락 ({cw}x{ch}, 상하2단 확대배율 {up_m['upscale_split_v']}x > 1.8x)",
                                    "quarantine_path": sq_path,
                                    "scene_desc": sub_v["scene_desc"],
                                })
                                print(f"      -> [저해상도 탈락] {cut_p.name} ({cw}x{ch}, split_v {up_m['upscale_split_v']}x)")
                                continue
                            sub_item = dict(item)
                            sub_item.update(sub_v)
                            sub_item.update(up_m)
                            sub_item["local_photo_path"] = str(cut_p)
                            sub_item["original_filename"] = cut_p.name
                            sub_item["width"] = cw
                            sub_item["height"] = ch
                            sub_item["split_from"] = p.name
                            passed_pool.append(sub_item)
                            print(f"      -> [분리 통과] {cut_p.name} | {cw}x{ch} | 표지={sub_v['cover_score']} | 물증={sub_v['evidence_score']} | {sub_v['scene_desc']}")
                            if target_photos > 0 and len(passed_pool) >= target_photos:
                                break
                        else:
                            sq_path = _quarantine_photo(cut_p, rejected_dir)
                            rejected_records.append({
                                "original_filename": cut_p.name,
                                "outlet": item.get("outlet", ""),
                                "reason": sub_v["rejection_reason"] or "분리 컷 부적합",
                                "quarantine_path": sq_path,
                                "scene_desc": sub_v["scene_desc"],
                            })
                    continue
                q_path = _quarantine_photo(p, rejected_dir)
                reason = verdict["rejection_reason"] or "다단 합성이미지(분리 불가)"
                rejected_records.append({
                    "original_filename": p.name,
                    "outlet": item.get("outlet", ""),
                    "reason": reason,
                    "quarantine_path": q_path,
                    "scene_desc": verdict["scene_desc"],
                })
                print(f"    -> [탈락] {p.name} | 합성이미지: {verdict['scene_desc']}")
                continue

            passed_pool.append(item_out)
            bt_flag = " | 하단글씨O" if verdict["has_bottom_text"] else ""
            print(f"    -> [판독] {p.name} | 표지={verdict['cover_score']} | 물증={verdict['evidence_score']}{bt_flag} | 그룹={verdict['duplicate_group']} | {verdict['scene_desc']}")
            if target_photos > 0 and len(passed_pool) >= target_photos:
                print(f"  [Early Stop] 목표 합격 사진 {len(passed_pool)}/{target_photos}장 달성 -> 남은 후보 감별 즉시 중단")
                stop_early = True
                break

    # 2.5단계: 주인공 기준 사진(Anchor Photo) 확정 + 비교 모음판(Comparison Sheet) 동일 인물 일괄 대조
    anchor_path = None
    anchor_source = "none"
    if main_protagonists and passed_pool:
        if len(main_protagonists) >= 2:
            multi_anchors: List[Tuple[str, Path]] = []
            anchor_sources: List[str] = []
            for prot in main_protagonists:
                other_for_prot = [o for o in (meta_others + supporting_people + main_protagonists) if o != prot]
                print(f"  [감별 2-2] 복수 주인공 '{prot}' 개별 기준 사진(Anchor) 확보 중...")
                ap, asrc = _select_anchor_photo(client, passed_pool, prot, other_for_prot, temp_dir)
                if ap and ap.exists():
                    multi_anchors.append((prot, ap))
                    anchor_sources.append(f"{prot}:{asrc}")
                    if anchor_path is None:
                        anchor_path = ap
                else:
                    print(f"  [경고] '{prot}' 개별 기준 사진(Anchor)을 확보하지 못했습니다.")
            anchor_source = ",".join(anchor_sources) if anchor_sources else "none"
            if multi_anchors:
                passed_pool = _verify_pool_against_multi_anchors(
                    client,
                    multi_anchors,
                    main_protagonists,
                    passed_pool,
                    work_dir,
                    rejected_dir,
                    rejected_records,
                )
        else:
            primary_protagonist = main_protagonists[0]
            other_people_pool = [o for o in (meta_others + supporting_people) if o not in main_protagonists]
            print(f"  [감별 2-2] '{primary_protagonist}' 기준 사진(Anchor) 확정 및 동일 인물 일괄 대조 중...")
            anchor_path, anchor_source = _select_anchor_photo(
                client, passed_pool, primary_protagonist, other_people_pool, temp_dir
            )
            if anchor_path and anchor_path.exists():
                passed_pool = _verify_pool_against_anchor(
                    client,
                    anchor_path,
                    primary_protagonist,
                    passed_pool,
                    work_dir,
                    rejected_dir,
                    rejected_records,
                    strict_single_protagonist=True,
                )
            else:
                print(f"  [안내] '{primary_protagonist}' 기준 사진(Anchor)을 확보하지 못해 개별 판독으로 진행합니다.")

    def _winner_sort_key(x: dict):
        # 하단 원문 글씨가 없는 깨끗한 컷 최우선 -> 해상도 -> 표지점수
        return (
            0 if x.get("has_bottom_text") else 1,
            int(x.get("width", 0)) * int(x.get("height", 0)),
            int(x.get("cover_score", 0)),
        )

    # 3단계: duplicate_group 기준 시각적 중복 제거 (최고 화질 1장만 유지)
    print("  [감별 3/3] 시각적 동일 장면 중복 제거 중...")
    group_map: Dict[str, List[dict]] = {}
    unique_items: List[dict] = []
    for it in passed_pool:
        grp = str(it.get("duplicate_group") or "unique").strip()
        if not grp or grp == "unique" or grp.startswith("unique_"):
            unique_items.append(it)
        else:
            group_map.setdefault(grp, []).append(it)

    approved_raw: List[dict] = list(unique_items)
    for grp, members in group_map.items():
        if len(members) == 1:
            approved_raw.append(members[0])
            continue
        members_sorted = sorted(members, key=_winner_sort_key, reverse=True)
        winner = members_sorted[0]
        approved_raw.append(winner)
        for loser in members_sorted[1:]:
            lp = Path(str(loser.get("local_photo_path") or ""))
            q_path = _quarantine_photo(lp, rejected_dir)
            rejected_records.append({
                "original_filename": lp.name,
                "outlet": loser.get("outlet", ""),
                "reason": f"시각적 중복 장면('{grp}', {Path(winner['local_photo_path']).name} 대비 저화질)",
                "quarantine_path": q_path,
                "scene_desc": loser.get("scene_desc", ""),
            })
            print(f"    -> [중복 탈락] {lp.name} (그룹 '{grp}' -> {Path(winner['local_photo_path']).name} 유지)")

    # 3-2단계: 분리된 컷 포함 전체 통과 풀에 대해 지각적 해시(dHash) 2차 시각 중복 제거
    def _dhash64(img_p: Path) -> int:
        try:
            with Image.open(img_p) as im:
                g = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
                px = list(g.get_flattened_data()) if hasattr(g, "get_flattened_data") else list(g.getdata())
            bits = 0
            for row in range(8):
                for col in range(8):
                    if px[row * 9 + col] > px[row * 9 + col + 1]:
                        bits |= 1 << (row * 8 + col)
            return bits
        except Exception:
            return 0

    approved_raw.sort(key=_winner_sort_key, reverse=True)
    dhash_kept: List[Tuple[int, dict]] = []
    final_approved_raw: List[dict] = []
    for it in approved_raw:
        lp = Path(str(it.get("local_photo_path") or ""))
        dh = _dhash64(lp)
        dup_winner = None
        if dh:
            for kh, k_it in dhash_kept:
                if (dh ^ kh).bit_count() <= 10:
                    dup_winner = k_it
                    break
        if dup_winner is not None:
            q_path = _quarantine_photo(lp, rejected_dir)
            rejected_records.append({
                "original_filename": lp.name,
                "outlet": it.get("outlet", ""),
                "reason": f"분리 후 시각 해시(dHash) 중복 ({Path(dup_winner['local_photo_path']).name} 유지)",
                "quarantine_path": q_path,
                "scene_desc": it.get("scene_desc", ""),
            })
            print(f"    -> [해시 중복 탈락] {lp.name} (유사 컷 -> {Path(dup_winner['local_photo_path']).name} 유지)")
        else:
            if dh:
                dhash_kept.append((dh, it))
            final_approved_raw.append(it)
    approved_raw = final_approved_raw

    # 3-3단계: Contact Sheet(썸네일 모음판) 기반 배치 시각 중복 제거 — 동일 원본 컷 1장 절대 제한
    # (--cards 1 Fast Track 모드에서 필요한 1~2장이 이미 확정됐다면 생략)
    if fast_single and len(approved_raw) <= 2 and _fast_single_satisfied(approved_raw, main_protagonists):
        print(f"  [Fast Track] 1장 제작 모드({len(approved_raw)}장 확정) -> Contact Sheet 배치 중복 제거 단계 생략")
    elif len(approved_raw) >= 2:
        from PIL import ImageDraw, ImageFont
        from google.genai import types

        print(f"  [감별 3-3] {len(approved_raw)}장 모음판(Contact Sheet) 배치 시각 중복 검수 중...")
        cell_w, cell_h = 300, 320
        cols = min(4, len(approved_raw))
        rows = (len(approved_raw) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (24, 24, 28))
        sd = ImageDraw.Draw(sheet)
        for idx_c, it in enumerate(approved_raw):
            r_i, c_i = divmod(idx_c, cols)
            x0, y0 = c_i * cell_w, r_i * cell_h
            try:
                with Image.open(it["local_photo_path"]) as cim:
                    thumb = cim.convert("RGB")
                    thumb.thumbnail((cell_w - 16, cell_h - 42), Image.Resampling.LANCZOS)
                    tx = x0 + (cell_w - thumb.width) // 2
                    ty = y0 + 30 + ((cell_h - 40) - thumb.height) // 2
                    sheet.paste(thumb, (tx, ty))
            except Exception:
                pass
            tag = f"[{idx_c + 1:02d}] {'TEXT!' if it.get('has_bottom_text') else 'CLEAN'}"
            sd.rectangle([x0 + 6, y0 + 4, x0 + 140, y0 + 26], fill=(0, 0, 0))
            sd.text((x0 + 10, y0 + 8), tag, fill=(255, 220, 80) if it.get("has_bottom_text") else (140, 255, 160))

        sheet_path = work_dir / "contact_sheet.jpg"
        sheet.save(sheet_path, quality=90)
        sheet_bytes = sheet_path.read_bytes()
        cs_prompt = f"""당신은 수석 사진 편집장입니다.
첨부된 모음판에는 [01]부터 [{len(approved_raw):02d}]까지 총 {len(approved_raw)}장의 사진이 나열되어 있습니다.
서로 다른 언론사에서 가져왔더라도 **완전히 동일한 원본 사진(크롭·확대/축소·화질만 다른 변형)이거나, 배경·카메라 각도·인물 자세가 거의 똑같은 연속 프레임**이라면 반드시 하나의 중복 그룹으로 묶으세요.
(단, 같은 인물·비슷한 정장이더라도 **정면 발언·본회의장 착석·기자회견 연단·옆모습 등 카메라 각도·자세·배경이 뚜렷하게 다른 사진**은 절대 중복으로 묶지 말고 별도 사진으로 유지하세요.)

JSON으로만 출력하세요:
{{
  "duplicate_groups": [
    {{"reason": "동일 이마 반창고 셀카 크롭 변형", "indices": [2, 4, 7]}}
  ]
}}
중복이 전혀 없으면 "duplicate_groups": [] 로 출력하세요."""
        try:
            cs_resp = None
            for m_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
                try:
                    cs_resp = client.models.generate_content(
                        model=m_name,
                        contents=[types.Part.from_bytes(data=sheet_bytes, mime_type="image/jpeg"), cs_prompt],
                        **_fast_flash_kwargs(m_name),
                    )
                    break
                except Exception:
                    continue
            if cs_resp:
                cs_parsed = _extract_json_block(cs_resp.text or "")
                drop_indices = set()
                for grp in (cs_parsed.get("duplicate_groups") or []):
                    idxs = [int(i) - 1 for i in (grp.get("indices") or []) if 1 <= int(i) <= len(approved_raw)]
                    idxs = [i for i in idxs if i not in drop_indices]
                    if len(idxs) < 2:
                        continue
                    grp_members = [(i, approved_raw[i]) for i in idxs]
                    grp_members.sort(key=lambda pair: _winner_sort_key(pair[1]), reverse=True)
                    win_i, win_it = grp_members[0]
                    for lose_i, lose_it in grp_members[1:]:
                        drop_indices.add(lose_i)
                        lp = Path(str(lose_it.get("local_photo_path") or ""))
                        q_path = _quarantine_photo(lp, rejected_dir)
                        rejected_records.append({
                            "original_filename": lp.name,
                            "outlet": lose_it.get("outlet", ""),
                            "reason": f"모음판 배치 중복('{grp.get('reason', '동일 원본 컷')}', {Path(win_it['local_photo_path']).name} 유지)",
                            "quarantine_path": q_path,
                            "scene_desc": lose_it.get("scene_desc", ""),
                        })
                        print(f"    -> [배치 중복 탈락] [{lose_i+1:02d}] {lp.name} => [{win_i+1:02d}] {Path(win_it['local_photo_path']).name} 유지")
                if drop_indices:
                    approved_raw = [it for i, it in enumerate(approved_raw) if i not in drop_indices]
        except Exception as e:
            print(f"  [안내] 모음판 배치 검수 생략: {str(e)[:80]}")

    # 3-4단계: 하단 원문 글씨 오염 사진이 남은 경우 상단 67% 클린 크롭 (불가 시 탈락)
    cleaned_raw: List[dict] = []
    for it in approved_raw:
        if not it.get("has_bottom_text"):
            cleaned_raw.append(it)
            continue
        lp = Path(str(it.get("local_photo_path") or ""))
        try:
            with Image.open(lp) as im:
                w, h = im.size
                new_h = int(h * 0.67)
                if new_h >= 340 and w >= 340:
                    clean_p = temp_dir / f"clean_{lp.stem}.jpg"
                    im.convert("RGB").crop((0, 0, w, new_h)).save(clean_p, quality=94)
                    it["local_photo_path"] = str(clean_p)
                    it["original_filename"] = clean_p.name
                    it["height"] = new_h
                    it["has_bottom_text"] = False
                    cleaned_raw.append(it)
                    print(f"    -> [클린 크롭] {lp.name} 하단 원문 글씨 제거 -> {clean_p.name}")
                else:
                    q_path = _quarantine_photo(lp, rejected_dir)
                    rejected_records.append({
                        "original_filename": lp.name,
                        "outlet": it.get("outlet", ""),
                        "reason": "하단 원문 글씨·자막 오염 (크롭 불가)",
                        "quarantine_path": q_path,
                        "scene_desc": it.get("scene_desc", ""),
                    })
                    print(f"    -> [글씨 오염 탈락] {lp.name}")
        except Exception:
            cleaned_raw.append(it)
    approved_raw = cleaned_raw

    # 3-5단계: 방송 현장 르포(scene_report)일 때만 과거 기자회견/포토월 자료사진(is_archive_mismatch) 차단 (인물 이슈는 정상 허용)
    on_scene_pool = [x for x in approved_raw if not x.get("is_archive_mismatch")]
    if article_type == "scene_report" and len(on_scene_pool) >= 2:
        for arch in [x for x in approved_raw if x.get("is_archive_mismatch")]:
            lp = Path(str(arch.get("local_photo_path") or ""))
            q_path = _quarantine_photo(lp, rejected_dir)
            rejected_records.append({
                "original_filename": lp.name,
                "outlet": arch.get("outlet", ""),
                "reason": "과거 행사·기자회견 자료사진 (현장 스틸컷 충분으로 차단)",
                "quarantine_path": q_path,
                "scene_desc": arch.get("scene_desc", ""),
            })
            print(f"    -> [자료사진 탈락] {lp.name} (현장 무관 과거 포토월/기자회견 컷)")
        approved_raw = on_scene_pool

    # 3-6단계: 해상도·확대 배율(1.8x) & 진짜 주인공 잠금 & 선명도 검사
    quality_checked: List[dict] = []
    for it in approved_raw:
        lp = Path(str(it.get("local_photo_path") or ""))
        try:
            with Image.open(lp) as im:
                iw, ih = im.size
        except Exception:
            iw, ih = int(it.get("width", 0)), int(it.get("height", 0))
        it["width"] = iw
        it["height"] = ih
        up_m = _compute_upscale_metrics(iw, ih)
        it.update(up_m)
        # split_h 초근접 클로즈업 하드 컷 (원본 얼굴 높이 > 40% 또는 540px 칸 폭 대비 얼굴 폭 > 65%)
        try:
            import face_guard
            with Image.open(lp) as _fim:
                sh_ok_face, sh_ratio, sh_faces = face_guard.check_split_h_face_ratio(
                    _fim, half_w=540, half_h=1350, max_face_w_ratio=0.65, max_orig_face_h_ratio=0.40
                )
                orig_fh_ratio = (sh_faces[0][3] / max(1, _fim.height)) if sh_faces else 0.0
            it["split_h_face_w_ratio"] = round(sh_ratio, 3)
            it["orig_face_h_ratio"] = round(orig_fh_ratio, 3)
            it["split_h_closeup_blocked"] = (not sh_ok_face)
            if not sh_ok_face:
                it["can_split_h"] = False
                if len(main_protagonists) >= 2:
                    q_path = _quarantine_photo(lp, rejected_dir)
                    rej_msg = f"split_h 초근접 클로즈업 하드 컷(원본 얼굴 높이={orig_fh_ratio:.0%}, 칸 폭 대비 얼굴 폭={sh_ratio:.0%}) -> 어깨/상반신 노출 사진만 허용"
                    rejected_records.append({
                        "original_filename": lp.name,
                        "outlet": it.get("outlet", ""),
                        "reason": rej_msg,
                        "quarantine_path": q_path,
                        "scene_desc": it.get("scene_desc", ""),
                    })
                    print(f"    -> [split_h 클로즈업 탈락] {lp.name} | {rej_msg}")
                    continue
        except Exception:
            pass
        lap_var = round(_measure_laplacian_sharpness(lp), 1)
        it["laplacian_var"] = lap_var

        if not (up_m["can_split_v"] or up_m["can_split_h"]):
            q_path = _quarantine_photo(lp, rejected_dir)
            rejected_records.append({
                "original_filename": lp.name,
                "outlet": it.get("outlet", ""),
                "reason": f"저해상도 탈락 ({iw}x{ih}, 1.8x 이하 기준 미달)",
                "quarantine_path": q_path,
                "scene_desc": it.get("scene_desc", ""),
            })
            print(f"    -> [저해상도 탈락] {lp.name} ({iw}x{ih}, split_v {up_m['upscale_split_v']}x)")
            continue

        if lap_var < 4.0:
            q_path = _quarantine_photo(lp, rejected_dir)
            rejected_records.append({
                "original_filename": lp.name,
                "outlet": it.get("outlet", ""),
                "reason": f"초점 불량·심한 블러 탈락 (Laplacian={lap_var})",
                "quarantine_path": q_path,
                "scene_desc": it.get("scene_desc", ""),
            })
            print(f"    -> [블러 탈락] {lp.name} (Laplacian={lap_var})")
            continue

        f_people = it.get("featured_people") or []
        has_main, is_sup_only = _classify_people_role(f_people, main_protagonists, supporting_people)
        it["has_main_protagonist"] = has_main
        it["is_supporting_only"] = is_sup_only
        cap_str = str(it.get("caption") or "").strip()
        is_ext_fb = bool(it.get("is_institution_exterior", False))
        sd_txt = str(it.get("scene_desc") or "")

        # 배경 아웃포커싱(바닥 동판·명판만 또렷하고 뒤쪽 건물 전체가 흐린 사진) 표지 감점 처리
        if any(w in sd_txt for w in ("흐리게", "흐릿", "아웃포커싱")) and any(w in sd_txt for w in ("동판", "바닥", "명판")):
            it["cover_eligible"] = False
            it["cover_score"] = min(3, int(it.get("cover_score", 3)))
            print(f"    -> [배경 아웃포커싱 감점] {lp.name} | cover_score={it['cover_score']} (표지 제외)")

        # 하드 룰: 주인공이 지정된 기사에서는 캡션에 주인공 이름이 직접 포함된 사진만 표지 자격 부여 (기관 전경 폴백 및 Anchor 검증 완료된 네이트판 무캡션 컷 제외)
        is_nate_anchor_ok = (str(it.get("outlet") or "") == "네이트 판" and not cap_str and has_main)
        if main_protagonists and not is_ext_fb and not is_nate_anchor_ok:
            if not any(mp in cap_str for mp in main_protagonists):
                it["cover_eligible"] = False
                it["cover_score"] = min(5, int(it.get("cover_score", 5)))
                print(f"    -> [표지 금지: 캡션 주인공 미포함] {lp.name} | caption='{cap_str[:60] or '(없음)'}'")
            else:
                it["has_main_protagonist"] = True
        elif is_ext_fb and up_m["can_fullbleed_4x5"]:
            it["cover_eligible"] = True
            it["cover_score"] = max(8, int(it.get("cover_score", 8)))
            it["is_supporting_only"] = False

        if is_sup_only and not is_ext_fb:
            it["cover_eligible"] = False
            it["cover_score"] = min(3, int(it.get("cover_score", 3)))
            print(f"    -> [표지 금지: 조연 단독] {lp.name} ({f_people}) -> 본문 최대 1~2장 한정")
        if not up_m["can_fullbleed_4x5"]:
            # 단독 4:5 시 1.8배 초과 확대 또는 크롭폭 600px 미만이면 상하 2단(split_v) 전용으로 제한
            it["prefer_split_v"] = True
            it["cover_eligible"] = False
            it["cover_score"] = min(6, int(it.get("cover_score", 6)))
        print(f"    -> [최종 통과] {lp.name} | cover_eligible={it.get('cover_eligible')} (score={it.get('cover_score')}) | caption='{cap_str[:60] or '(없음)'}'")
        quality_checked.append(it)
    # 주인공 인물 사진이 0장일 때, 타인 이름이 없는 깨끗한 관련 기관 전경 사진이 있으면 표지 폴백으로 승격
    if main_protagonists and not any(x.get("cover_eligible") for x in quality_checked):
        for x in quality_checked:
            sd = f"{x.get('scene_desc', '')} {x.get('caption', '')}"
            if (
                not x.get("is_supporting_only")
                and x.get("can_fullbleed_4x5", True)
                and any(k in sd for k in ("헌법재판소", "대법원", "청사", "전경", "외관"))
                and not (x.get("featured_people") or [])
            ):
                x["is_institution_exterior"] = True
                x["cover_eligible"] = True
                x["cover_score"] = max(8, int(x.get("cover_score", 8)))
                print(f"    -> [기관 전경 표지 승격] {Path(str(x.get('local_photo_path') or '')).name} | scene='{x.get('scene_desc', '')[:50]}'")
                break
    approved_raw = quality_checked

    # evidence_score / cover_score 균형 정렬 후 photo_id 부여 (진짜 주인공 사진 우선)
    approved_raw.sort(
        key=lambda x: (
            0 if x.get("is_supporting_only") else 1,
            1 if int(x.get("evidence_score", 0)) >= 8 else 0,
            int(x.get("cover_score", 0)),
            int(x.get("evidence_score", 0)),
            int(x.get("width", 0)) * int(x.get("height", 0)),
        ),
        reverse=True,
    )
    approved: List[dict] = []
    for i, it in enumerate(approved_raw, 1):
        pid = f"P{i:02d}"
        it["photo_id"] = pid
        approved.append(it)

    cover_qualified = sorted(
        [
            x for x in approved
            if x.get("cover_eligible", True)
            and not x.get("is_supporting_only", False)
            and x.get("can_fullbleed_4x5", True)
            and int(x.get("cover_score", 0)) >= 8
        ],
        key=lambda x: (
            1 if x.get("has_main_protagonist") else 0,
            int(x.get("cover_score", 0)),
            int(x.get("width", 0)) * int(x.get("height", 0)),
        ),
        reverse=True,
    )
    evidence_priority = [x["photo_id"] for x in approved if int(x.get("evidence_score", 0)) >= 8]
    best_cover_id = cover_qualified[0]["photo_id"] if cover_qualified else ""

    manifest = {
        "topic": topic,
        "category": raw.get("category", ""),
        "article_type": article_type,
        "main_protagonists": main_protagonists,
        "supporting_people": supporting_people,
        "anchor_photo_path": str(anchor_path) if anchor_path else "",
        "anchor_source": anchor_source,
        "approved_count": len(approved),
        "rejected_count": len(rejected_records),
        "cover_qualified_count": len(cover_qualified),
        "evidence_priority_ids": evidence_priority,
        "best_cover_photo_id": best_cover_id,
        "approved": approved,
        "rejected": rejected_records,
    }

    target_out = out_path or (work_dir / "photo_manifest.json")
    target_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # raw_sources.json에도 검증된 사진 목록 반영 (하위 호환)
    raw["press_photos"] = approved
    raw["unique_photo_count"] = len(approved)
    # 탄력적 5~7장 완결 원칙: 다장 카드뉴스는 최소 5장(표지1+본문3+엔딩1) 추천
    if len(approved) >= 5:
        raw["recommended_cards"] = min(7, len(approved) + 1)
    elif len(approved) >= 4:
        raw["recommended_cards"] = 5
    elif len(approved) >= 1:
        raw["recommended_cards"] = 5
    else:
        raw["recommended_cards"] = 0
    raw["photo_manifest_path"] = str(target_out)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[감별 완료] 통과 {len(approved)}장 (표지 자격 8점↑: {len(cover_qualified)}장) / "
        f"탈락 {len(rejected_records)}장 -> {target_out}"
    )
    return manifest


def main():
    ap = argparse.ArgumentParser(description="Gemini Vision 기반 보도사진 감별사")
    ap.add_argument("raw_json", help="raw_sources.json 경로")
    ap.add_argument("--out", default="", help="photo_manifest.json 출력 경로")
    ap.add_argument("--target-photos", type=int, default=6, help="목표 합격 사진 수 달성 시 즉시 감별 중단 (기본 6, 0 이하면 전체 감별)")
    ap.add_argument("--existing-manifest", default="", help="기존 photo_manifest.json 경로 (누적 감별 시)")
    ap.add_argument("--fast-single", action="store_true", help="1장 카드뉴스 전용 고속 모드 (후보 상한 제한, 필수 장수 확보 즉시 종료, Contact Sheet 생략)")
    args = ap.parse_args()

    raw_p = Path(args.raw_json).resolve()
    out_p = Path(args.out).resolve() if args.out else None
    ex_p = Path(args.existing_manifest).resolve() if args.existing_manifest.strip() else None
    audit_photos(raw_p, out_p, target_photos=args.target_photos, existing_manifest=ex_p, fast_single=args.fast_single)


if __name__ == "__main__":
    main()
