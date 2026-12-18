---
name: news-studio-v1
description: news-carousel-v1(4:5 매거진 카드뉴스)과 news-reels-v1(9:16 릴스·쇼츠)을 공용 local_profile/ 기반으로 통합 실행하는 원패스 뉴스 콘텐츠 제작 스튜디오.
---

# news-studio-v1 통합 실행 규칙

## 1. 폴더 구조
- `carousel/`: `news-carousel-v1` 엔진 (14대 QA 게이트, 복수 주인공 개별 Anchor + 제3자 혼입 원천 차단, 네이트판 `#contentArea` 수집, `magazine_fullbleed` 단일 테마, 표지 **98px**(최소 90px, 줄간격 1.18) / 본문 **50px·35px** 타이포그래피).
- `reels/`: `news-reels-v1` 엔진 (`25s_press_briefing` / `7s_loop_hook`, 표지 **98px**(최소 90px, 줄간격 1.18, `x=64`, 최대 폭 `840px`) / 본문 **50px·35px** 통일 타이포그래피, `y=42%~100%` alpha `245` `bottom_scrim`, 분야별/랜덤 BGM 자동 선택).
- `local_profile/`: 공용 프로필(`profile.json`, `channel_logo.png`, `channel_logo_dark.png`). `carousel/`과 `reels/` 모두 이 폴더를 최우선으로 참조하며, 없으면 `local_profile.example/`로 fallback한다.

## 2. 통합 실행기 (`run.py`)
- `--input-url` / `--input-text` / `--capture-img`: 뉴스 소스 입력
- `--category`: `politics | economy | culture | entertainment | variety | sports`
- `--cards`: `1~9` (미지정 시 고유 보도사진 장수 확인 후 추천 장수를 안내하고 종료)
- `--output-type`: `all`(기본값, 카드뉴스+릴스 연속 제작) | `carousel` | `reels`
- `--reels-mode`: `25s_press_briefing`(기본값) | `7s_loop_hook`
- `--bgm`: 배경음악 경로 (미지정 시 `reels/assets/bgm/`에서 자동 선택)
