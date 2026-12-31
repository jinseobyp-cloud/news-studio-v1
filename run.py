#!/usr/bin/env python3
"""
run.py — news-studio-v1 통합 원패스 실행기
카드뉴스(4:5, carousel/)와 릴스·쇼츠(9:16, reels/)를 한 줄 명령어로 제작합니다.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

STUDIO_DIR = Path(__file__).resolve().parent
CAROUSEL_DIR = STUDIO_DIR / "carousel"
REELS_DIR = STUDIO_DIR / "reels"
WORK_ROOT = STUDIO_DIR / "work"


def _run_step(cmd: List[str], cwd: Path, desc: str, stage_label: str = "") -> float:
    print(f"\n[실행] {desc}", flush=True)
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(cwd))
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"단계 실패 ({desc}, exit={proc.returncode}, {elapsed:.1f}초)")
    if stage_label:
        print(f"[{stage_label}: {elapsed:.1f}초]", flush=True)
    return elapsed


def _make_work_dir(args: argparse.Namespace) -> Path:
    if args.work_dir.strip():
        w = Path(args.work_dir.strip()).resolve()
    else:
        seed = args.input_url or args.input_text or args.capture_img or "run"
        short_hash = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8]
        w = WORK_ROOT / f"run_{args.category}_{short_hash}"
    w.mkdir(parents=True, exist_ok=True)
    return w


def main() -> None:
    parser = argparse.ArgumentParser(
        description="news-studio-v1 통합 원패스 뉴스 카드뉴스 + 릴스 제작기",
    )
    parser.add_argument("--input-url", default="", help="기사 또는 커뮤니티 게시글 URL")
    parser.add_argument("--input-text", default="", help="기사 본문 텍스트 또는 파일 경로")
    parser.add_argument("--capture-img", default="", help="캡처 이미지 경로")
    parser.add_argument("--from-carousel", default="", help="기존 카드뉴스 작업/완성본 폴더 경로 (릴스 단독 변환 시)")
    parser.add_argument(
        "--category",
        default="society",
        choices=["politics", "economy", "culture", "entertainment", "variety", "sports"],
        help="뉴스 분야 (기본값: society)",
    )
    parser.add_argument("--cards", type=int, default=0, help="카드뉴스 장수 (1~9, 미지정 시 고유 사진 수 확인 후 추천)")
    parser.add_argument(
        "--cover-type",
        default="type_a",
        choices=["type_a", "type_b", "type_c", "type_d", "auto"],
        help="표지 레이아웃 타입: type_a(기본값, 2줄) | type_b(3줄 브리핑형) | type_c(인용구/발언형) | type_d(속보/수치 배지형) | auto(기사 성격 자동 선정)",
    )
    parser.add_argument(
        "--output-type",
        default="all",
        choices=["all", "carousel", "reels"],
        help="출력 형식: all(카드뉴스+릴스), carousel(카드뉴스만), reels(릴스만)",
    )
    parser.add_argument(
        "--reels-mode",
        default="25s_press_briefing",
        choices=["25s_press_briefing", "7s_loop_hook"],
        help="릴스 제작 모드 (기본값: 25s_press_briefing)",
    )
    parser.add_argument("--bgm", default="", help="배경음악 파일 경로 (미지정 시 reels/assets/bgm/에서 자동 선택)")
    parser.add_argument(
        "--photo-mode",
        default="press_photo",
        choices=["press_photo", "ai_editorial"],
        help="사진 모드 (기본값: press_photo)",
    )
    parser.add_argument("--lang", default="ko", help="언어 코드 (기본값: ko)")
    parser.add_argument("--work-dir", default="", help="중간 작업 폴더 경로 (선택)")
    args = parser.parse_args()

    py = sys.executable

    # 기존 카드뉴스 폴더에서 릴스만 바로 만드는 경우
    if args.output_type == "reels" and args.from_carousel.strip():
        reels_cmd = [
            py,
            str(REELS_DIR / "scripts" / "pipeline.py"),
            "--from-carousel",
            str(Path(args.from_carousel.strip()).resolve()),
            "--mode",
            args.reels_mode,
        ]
        if args.bgm.strip():
            reels_cmd.extend(["--bgm", args.bgm.strip()])
        _run_step(reels_cmd, REELS_DIR, f"릴스 제작 ({args.reels_mode})")
        return

    if not any((args.input_url.strip(), args.input_text.strip(), args.capture_img.strip())):
        parser.error("--input-url, --input-text, --capture-img 중 하나를 입력해 주세요. (또는 --output-type reels --from-carousel <경로>)")

    work_dir = _make_work_dir(args)
    raw_json = work_dir / "raw_sources.json"
    manifest_json = work_dir / "photo_manifest.json"
    bible_json = work_dir / "news_bible.json"

    # 1) 기사/이미지 수집 + 2) AI 비전 사진 감별 (속도 최적화 + 1장 Fast Track 적용)
    is_fast_single = (args.cards == 1)
    TARGET_PHOTOS = 2 if is_fast_single else 6
    EARLY_STOP_MIN = 1 if is_fast_single else 5
    MAX_EXTRA_OUTLETS = 2

    def _build_ingest_cmd(extra_flags: List[str]) -> List[str]:
        cmd = [
            py,
            str(CAROUSEL_DIR / "scripts" / "news_ingestor.py"),
            "--category",
            args.category,
            "--photo-mode",
            args.photo_mode,
            "--out",
            str(raw_json),
        ]
        if is_fast_single:
            cmd.append("--fast-single")
        if args.input_url.strip():
            cmd.extend(["--input-url", args.input_url.strip()])
        if args.input_text.strip():
            cmd.extend(["--input-text", args.input_text.strip()])
        if args.capture_img.strip():
            cmd.extend(["--capture-img", args.capture_img.strip()])
        cmd.extend(extra_flags)
        return cmd

    def _approved_cnt() -> int:
        if not manifest_json.exists():
            return 0
        try:
            doc = json.loads(manifest_json.read_text(encoding="utf-8"))
            return int(doc.get("approved_count", len(doc.get("approved") or [])))
        except Exception:
            return 0

    def _fast_single_ready() -> bool:
        if not is_fast_single or not manifest_json.exists():
            return False
        try:
            doc = json.loads(manifest_json.read_text(encoding="utf-8"))
            ap_list = doc.get("approved") or []
            mains = [str(m).strip() for m in (doc.get("main_protagonists") or [])[:2] if str(m).strip()]
            if len(mains) >= 2:
                used = set()
                for name in mains:
                    hit = None
                    for it in ap_list:
                        pid = str(it.get("photo_id") or it.get("original_filename") or "")
                        if pid in used:
                            continue
                        fp = [str(x) for x in (it.get("featured_people") or [])]
                        cap_s = f"{it.get('caption', '')} {it.get('scene_desc', '')}"
                        if any(name in x for x in fp) or name in cap_s:
                            hit = pid
                            break
                    if not hit:
                        return False
                    used.add(hit)
                return True
            return len(ap_list) >= 1
        except Exception:
            return False

    t_ingest_total = 0.0
    t_audit_total = 0.0
    if args.photo_mode == "press_photo" and not manifest_json.exists():
        # 1차: 대표 기사 단독 수집(--seed-only) 또는 기본 수집(최대 3개 언론사)
        first_flags = ["--seed-only"] if args.input_url.strip() else ["--max-articles", str(1 + MAX_EXTRA_OUTLETS)]
        t_ingest_total += _run_step(_build_ingest_cmd(first_flags), CAROUSEL_DIR, "1/5 대표 기사 본문 및 보도사진 수집", "1. 수집")
        audit_cmd_1 = [
            py,
            str(CAROUSEL_DIR / "scripts" / "photo_auditor.py"),
            str(raw_json),
            "--out",
            str(manifest_json),
            "--target-photos",
            str(TARGET_PHOTOS),
        ]
        if is_fast_single:
            audit_cmd_1.append("--fast-single")
        t_audit_total += _run_step(
            audit_cmd_1,
            CAROUSEL_DIR,
            f"2/5 AI 비전 병렬 사진 감별 ({'Fast Track 1장' if is_fast_single else f'목표 {TARGET_PHOTOS}장, 5장↑ 즉시 중단'})",
            "2. 사진감별",
        )

        # 2차: 합격 사진 부족 시 URL 입력 모드인 경우, 최대 2개 언론사까지만 누적 재수집 + 부족분만 추가 감별
        need_more = (not _fast_single_ready()) if is_fast_single else (_approved_cnt() < EARLY_STOP_MIN)
        if args.input_url.strip() and need_more:
            for extra_idx in range(1, MAX_EXTRA_OUTLETS + 1):
                if is_fast_single and _fast_single_ready():
                    print(f"\n[Fast Track Early Exit] 1장 제작 필수 사진 확보 완료 -> 추가 언론사 탐색 중단")
                    break
                cur_cnt = _approved_cnt()
                if not is_fast_single and cur_cnt >= EARLY_STOP_MIN:
                    print(f"\n[Early Stop] 합격 사진 {cur_cnt}장 확보 -> 추가 언론사 탐색 중단")
                    break
                print(f"\n[추가 탐색 {extra_idx}/{MAX_EXTRA_OUTLETS}] 합격 사진 {cur_cnt}장 -> 부족분 보충을 위해 새 언론사 1곳 추가 수집")
                t_ingest_total += _run_step(
                    _build_ingest_cmd(["--append", "--max-articles", str(1 + extra_idx)]),
                    CAROUSEL_DIR,
                    f"1-{extra_idx}/5 추가 언론사 1곳 누적 수집",
                    "1. 수집(누적)",
                )
                audit_cmd_n = [
                    py,
                    str(CAROUSEL_DIR / "scripts" / "photo_auditor.py"),
                    str(raw_json),
                    "--out",
                    str(manifest_json),
                    "--target-photos",
                    str(TARGET_PHOTOS),
                    "--existing-manifest",
                    str(manifest_json),
                ]
                if is_fast_single:
                    audit_cmd_n.append("--fast-single")
                t_audit_total += _run_step(
                    audit_cmd_n,
                    CAROUSEL_DIR,
                    f"2-{extra_idx}/5 부족분만 AI 비전 병렬 추가 감별 (기존 {cur_cnt}장 유지)",
                    "2. 사진감별(누적)",
                )
            if not is_fast_single and _approved_cnt() < EARLY_STOP_MIN:
                print(f"\n[유연 분량 전환] 최대 {MAX_EXTRA_OUTLETS}개 언론사 재수집 완료 (확보 {_approved_cnt()}장) -> 확보된 사진 수에 맞춰 바로 제작 진행")
    elif not raw_json.exists():
        t_ingest_total += _run_step(_build_ingest_cmd([]), CAROUSEL_DIR, "1/5 뉴스 본문 및 소스 수집", "1. 수집")

    # --cards 미지정 시: 고유 사진 장수 기반 추천 출력 후 중단 (대화형 확인 규칙 준수)
    if args.cards <= 0:
        raw_doc = json.loads(raw_json.read_text(encoding="utf-8")) if raw_json.exists() else {}
        pm_doc = json.loads(manifest_json.read_text(encoding="utf-8")) if manifest_json.exists() else {}
        unique_cnt = len(pm_doc.get("approved") or []) or len(raw_doc.get("press_photos") or [])
        rec_cards = min(9, max(4, unique_cnt + 1)) if unique_cnt >= 1 else 4
        title = raw_doc.get("title") or raw_doc.get("topic") or "(제목 확인)"
        print("\n" + "=" * 60)
        print(f"[수집 요약] {title}")
        print(f"- 확보된 고유 사진 장수: {unique_cnt}장")
        print(f"- 추천 카드 장수: 최대 {rec_cards}장 (1카드 1고유 사진 원칙)")
        print(f"- 작업 폴더: {work_dir}")
        print(f"-> 몇 장으로 만들어 드릴까요? (다시 실행 시 --cards {rec_cards} --work-dir \"{work_dir}\" 를 지정하세요)")
        print("=" * 60)
        return

    if not (1 <= args.cards <= 9):
        parser.error("--cards는 1에서 9 사이여야 합니다.")

    # 확보된 사진 수에 맞춰 슬라이드 수를 유연하게 자동 조정 (단, Tribute 모드는 최소 6컷 우선 유지)
    effective_cards = args.cards
    if args.photo_mode == "press_photo" and manifest_json.exists():
        pm_doc = json.loads(manifest_json.read_text(encoding="utf-8"))
        raw_doc = json.loads(raw_json.read_text(encoding="utf-8")) if raw_json.exists() else {}
        is_tribute = (str(raw_doc.get("editorial_mode") or "").lower() == "tribute")
        unique_cnt = len(pm_doc.get("approved") or [])
        if is_tribute and unique_cnt >= 5:
            effective_cards = max(effective_cards, 6)
        elif unique_cnt >= 1 and effective_cards > unique_cnt + 1:
            adjusted = max(4, min(9, unique_cnt + 1))
            if adjusted < effective_cards:
                print(f"\n[유연 분량 조정] 확보 사진 {unique_cnt}장에 맞춰 카드 장수를 {args.cards}장 -> {adjusted}장으로 조정합니다 (최소 4장 보장).")
            effective_cards = adjusted
    if args.output_type in ("all", "carousel") and args.cards != 1:
        effective_cards = max(4, effective_cards)

    # 3) 스토리보드/대본 생성
    build_cmd = [
        py,
        str(CAROUSEL_DIR / "scripts" / "news_bible_builder.py"),
        str(raw_json),
        "--cards",
        str(effective_cards),
        "--lang",
        args.lang,
        "--theme",
        "magazine_fullbleed",
        "--photo-mode",
        args.photo_mode,
        "--cover-type",
        args.cover_type,
        "--out",
        str(bible_json),
    ]
    t_script = _run_step(build_cmd, CAROUSEL_DIR, f"3/5 {effective_cards}장 매거진 대본 작성", "3. 대본작성")

    # 4) 사전 점검 + 카드뉴스 렌더링 + 내보내기 + 사후 QA
    t_carousel = 0.0
    if args.output_type in ("all", "carousel"):
        t_carousel += _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "pipeline.py"), "preflight", str(bible_json)],
            CAROUSEL_DIR,
            "4-1/5 카드뉴스 14대 QA 사전 점검",
        )
        t_carousel += _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "card_renderer.py"), str(bible_json)],
            CAROUSEL_DIR,
            "4-2/5 4:5 매거진 카드뉴스 렌더링",
        )
        t_carousel += _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "exporters.py"), str(bible_json)],
            CAROUSEL_DIR,
            "4-3/5 캡션·고정댓글·미리보기 내보내기",
        )
        t_carousel += _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "pipeline.py"), "qa", str(bible_json)],
            CAROUSEL_DIR,
            "4-4/5 카드뉴스 최종 QA 검증",
        )
        print(f"[4. 캐러셀 렌더링: {t_carousel:.1f}초]", flush=True)

    # 5) 릴스 자동 변환 및 렌더링
    t_reels = 0.0
    reels_cover_note = ""
    if args.output_type in ("all", "reels"):
        reels_cmd = [
            py,
            str(REELS_DIR / "scripts" / "pipeline.py"),
            "--from-carousel",
            str(work_dir),
            "--mode",
            args.reels_mode,
        ]
        if args.bgm.strip():
            reels_cmd.extend(["--bgm", args.bgm.strip()])
        t_reels = _run_step(reels_cmd, REELS_DIR, f"5/5 9:16 릴스·쇼츠 렌더링 ({args.reels_mode})", "5. 릴스 렌더링")
        if bible_json.exists():
            try:
                b_doc = json.loads(bible_json.read_text(encoding="utf-8"))
                cover_p = Path(r"E:\인스타릴스\완성본") / f"{b_doc.get('date', '')}_{b_doc.get('category', '')}_{b_doc.get('slug', '')}" / args.reels_mode / "reels_cover.jpg"
                if cover_p.exists():
                    reels_cover_note = f"\n- 릴스 커버 이미지: {cover_p}"
            except Exception:
                pass

    print(
        f"\n[완료] news-studio-v1 작업이 모두 끝났습니다! "
        f"([1. 수집: {t_ingest_total:.1f}초] / [2. 사진감별: {t_audit_total:.1f}초] / "
        f"[3. 대본작성: {t_script:.1f}초] / [4. 캐러셀 렌더링: {t_carousel:.1f}초] / [5. 릴스 렌더링: {t_reels:.1f}초])"
        f"{reels_cover_note}",
        flush=True,
    )


if __name__ == "__main__":
    main()
