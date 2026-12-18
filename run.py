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
from pathlib import Path
from typing import List, Optional

STUDIO_DIR = Path(__file__).resolve().parent
CAROUSEL_DIR = STUDIO_DIR / "carousel"
REELS_DIR = STUDIO_DIR / "reels"
WORK_ROOT = STUDIO_DIR / "work"


def _run_step(cmd: List[str], cwd: Path, desc: str) -> None:
    print(f"\n[실행] {desc}")
    proc = subprocess.run(cmd, cwd=str(cwd))
    if proc.returncode != 0:
        raise RuntimeError(f"단계 실패 ({desc}, exit={proc.returncode})")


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

    # 1) 기사/이미지 수집
    ingest_cmd = [
        py,
        str(CAROUSEL_DIR / "scripts" / "news_ingestor.py"),
        "--category",
        args.category,
        "--photo-mode",
        args.photo_mode,
        "--out",
        str(raw_json),
    ]
    if args.input_url.strip():
        ingest_cmd.extend(["--input-url", args.input_url.strip()])
    if args.input_text.strip():
        ingest_cmd.extend(["--input-text", args.input_text.strip()])
    if args.capture_img.strip():
        ingest_cmd.extend(["--capture-img", args.capture_img.strip()])
    _run_step(ingest_cmd, CAROUSEL_DIR, "1/5 뉴스 본문 및 보도사진 수집")

    # 2) AI 비전 사진 감별 (press_photo)
    if args.photo_mode == "press_photo" and not manifest_json.exists():
        audit_cmd = [
            py,
            str(CAROUSEL_DIR / "scripts" / "photo_auditor.py"),
            str(raw_json),
            "--out",
            str(manifest_json),
        ]
        _run_step(audit_cmd, CAROUSEL_DIR, "2/5 AI 비전 사진 감별 및 중복/제3자 차단")

    # --cards 미지정 시: 고유 사진 장수 기반 추천 출력 후 중단 (대화형 확인 규칙 준수)
    if args.cards <= 0:
        raw_doc = json.loads(raw_json.read_text(encoding="utf-8")) if raw_json.exists() else {}
        pm_doc = json.loads(manifest_json.read_text(encoding="utf-8")) if manifest_json.exists() else {}
        unique_cnt = len(pm_doc.get("approved") or []) or len(raw_doc.get("press_photos") or [])
        rec_cards = min(9, unique_cnt + 1) if unique_cnt >= 1 else 1
        title = raw_doc.get("title") or "(제목 확인)"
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

    # 3) 스토리보드/대본 생성
    build_cmd = [
        py,
        str(CAROUSEL_DIR / "scripts" / "news_bible_builder.py"),
        str(raw_json),
        "--cards",
        str(args.cards),
        "--lang",
        args.lang,
        "--theme",
        "magazine_fullbleed",
        "--photo-mode",
        args.photo_mode,
        "--out",
        str(bible_json),
    ]
    _run_step(build_cmd, CAROUSEL_DIR, f"3/5 {args.cards}장 매거진 대본 작성")

    # 4) 사전 점검 + 카드뉴스 렌더링 + 내보내기 + 사후 QA
    if args.output_type in ("all", "carousel"):
        _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "pipeline.py"), "preflight", str(bible_json)],
            CAROUSEL_DIR,
            "4-1/5 카드뉴스 14대 QA 사전 점검",
        )
        _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "card_renderer.py"), str(bible_json)],
            CAROUSEL_DIR,
            "4-2/5 4:5 매거진 카드뉴스 렌더링",
        )
        _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "exporters.py"), str(bible_json)],
            CAROUSEL_DIR,
            "4-3/5 캡션·고정댓글·미리보기 내보내기",
        )
        _run_step(
            [py, str(CAROUSEL_DIR / "scripts" / "pipeline.py"), "qa", str(bible_json)],
            CAROUSEL_DIR,
            "4-4/5 카드뉴스 최종 QA 검증",
        )

    # 5) 릴스 자동 변환 및 렌더링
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
        _run_step(reels_cmd, REELS_DIR, f"5/5 9:16 릴스·쇼츠 렌더링 ({args.reels_mode})")

    print("\n[완료] news-studio-v1 작업이 모두 끝났습니다!")


if __name__ == "__main__":
    main()
