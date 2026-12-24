#!/usr/bin/env python3
"""
pipeline.py — news-reels-v1 원패스 실행기
명령어 한 줄로 카드뉴스 변환(reels_bible.json) -> 9:16 MP4 렌더링(final_reels.mp4)
-> 캡션 파일(reels_caption_ko.txt) -> 안전구역 점검표(debug_safezone_grid.jpg)까지 한 번에 완료합니다.
"""

import argparse
import json
import random
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS_DIR.parent
DEFAULT_OUTPUT_ROOT = Path(r"E:\인스타릴스\완성본")
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from carousel_adapter import convert_carousel_to_reels
from reels_renderer import render_reels_video


def main() -> None:
    parser = argparse.ArgumentParser(
        description="news-reels-v1 원패스 릴스·쇼츠 자동 제작기",
    )
    parser.add_argument(
        "--from-carousel",
        required=True,
        help="기존 news-carousel-v1 작업 폴더 또는 카드뉴스 완성본 폴더 경로",
    )
    parser.add_argument(
        "--mode",
        default="25s_press_briefing",
        choices=["25s_press_briefing", "7s_loop_hook"],
        help="릴스 제작 모드 (기본값: 25s_press_briefing)",
    )
    parser.add_argument(
        "--bgm",
        default="",
        help="배경음악 파일 경로 (선택 사항, 미지정 시 무음 오디오 자동 합성)",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="결과물 저장 폴더 (미지정 시 E:\\인스타릴스\\완성본\\<날짜_분야_슬러그>\\<모드>\\)",
    )
    parser.add_argument(
        "--no-preroll",
        action="store_true",
        help="맨 앞 0.13초 커버 프리롤 비활성화",
    )
    args = parser.parse_args()

    from_path = Path(args.from_carousel)
    print(f"[1/3] 카드뉴스 데이터 읽는 중... ({from_path})")
    reels_bible, caption_text = convert_carousel_to_reels(from_path, mode=args.mode)

    if args.output_dir.strip():
        out_dir = Path(args.output_dir.strip())
    else:
        date_s = reels_bible.get("date") or "unknown"
        cat_s = reels_bible.get("category") or "news"
        slug_s = reels_bible.get("slug") or "reels"
        base_root = DEFAULT_OUTPUT_ROOT if DEFAULT_OUTPUT_ROOT.parent.exists() else (SCRIPTS_DIR.parent / "output")
        out_dir = base_root / f"{date_s}_{cat_s}_{slug_s}" / args.mode

    out_dir.mkdir(parents=True, exist_ok=True)

    bible_path = out_dir / "reels_bible.json"
    caption_path = out_dir / "reels_caption_ko.txt"
    bible_path.write_text(json.dumps(reels_bible, ensure_ascii=False, indent=2), encoding="utf-8")
    caption_path.write_text(caption_text, encoding="utf-8")
    print(f"[2/3] 릴스 대본 및 캡션 생성 완료 -> {out_dir}")
    print(f"      총 {len(reels_bible['cuts'])}컷 / 예상 길이 {reels_bible['total_duration_sec']}초 (모드: {args.mode})")

    bgm_dir = SKILL_DIR / "assets" / "bgm"
    bgm_dir.mkdir(parents=True, exist_ok=True)
    if args.bgm.strip():
        bgm_path = Path(args.bgm.strip())
        print(f"[BGM] 선택된 음악: {bgm_path.name}")
    else:
        auto_bgms = sorted(
            [p for p in bgm_dir.iterdir() if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".m4a")]
        )
        cat_key = str(reels_bible.get("category") or "").strip().lower()
        matched_bgms = [p for p in auto_bgms if cat_key and cat_key in p.name.lower()]
        pool = matched_bgms if matched_bgms else auto_bgms
        bgm_path = random.choice(pool) if pool else None
        if bgm_path:
            print(f"[BGM] 선택된 음악: {bgm_path.name}")

    print("[3/3] 9:16 풀HD(1080x1920, 30fps) MP4 영상 렌더링 중...")
    render_info = render_reels_video(
        reels_bible,
        out_dir=out_dir,
        bgm_path=bgm_path,
        disable_preroll=args.no_preroll,
    )

    print("\n=== 제작 완료 ===")
    print(f"- 완성 영상: {render_info['final_reels_mp4']}")
    print(f"- 릴스 커버: {render_info['reels_cover_jpg']}")
    print(f"- 안전구역 점검표: {render_info['debug_safezone_grid_jpg']}")
    print(f"- 인스타/쇼츠 캡션: {caption_path}")
    print(f"- 총 길이: {render_info['duration_sec']}초 ({render_info['total_frames']}프레임)")
    print(f"- 컷별 레이아웃: {', '.join(render_info['cut_layouts'])}")


if __name__ == "__main__":
    main()
