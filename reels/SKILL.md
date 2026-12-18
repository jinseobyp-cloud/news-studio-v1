---
name: news-reels-v1
description: 정치·경제·문화·연예·예능·스포츠 6대 분야 뉴스를 인스타그램 릴스(9:16)와 유튜브 쇼츠(9:16)로 자동 제작하는 독립형 순수 Pillow+fonttools+FFmpeg 영상 엔진. 기존 news-carousel-v1 카드뉴스 결과물을 읽기 전용으로 변환해 1사진 1컷 25초 브리핑형(25s_press_briefing) 및 7초 루프형(7s_loop_hook) MP4를 생성한다.
---

# news-reels-v1 — 6대 분야 뉴스 릴스·쇼츠 자동 제작 스킬

기존 `news-carousel-v1` 카드뉴스를 원소스 멀티유즈(OSMU)로 변환하여 **인스타그램 릴스(9:16)** 및 **유튜브 쇼츠(9:16)** 영상을 자동으로 만들어 주는 독립 실행 스킬입니다.

## 절대 보호 규칙
1. **원본 폴더 읽기 전용**: `news-carousel-v1`과 `artwork-shorts-v6.2` 폴더의 파일은 단 한 줄도 수정하거나 삭제하지 않습니다.
2. **무래퍼 순수 엔진**: `MoviePy`, `ffmpeg-python` 같은 무거운 래퍼 라이브러리 없이 `Pillow + fonttools + OpenCV + NumPy + 시스템 FFmpeg(subprocess rawvideo 파이프)`만 사용합니다.
3. **AI 음성·이미지 변형 금지**: AI TTS 음성과 원본 보도사진의 AI 변형(인페인팅/아웃페인팅/생성)을 사용하지 않습니다.

---

## 지원 모드 (`--mode`)

| 모드 | 길이 | 구성 | 용도 |
|---|---|---|---|
| `25s_press_briefing` (기본값) | 20~30초 | `0.13초` 커버 프리롤(`frame0_flash`) + 고유 보도사진 4~6컷 빠른 전환 + `2.5초` 엔딩 카드 | 인스타 릴스 & 유튜브 쇼츠 동시 업로드용 쾌속 브리핑 |
| `7s_loop_hook` | 7~9초 | 가장 강한 보도사진 1~2컷 + 2줄 호기심 헤드라인 + 하단 `"자세한 내막은 캡션 확인 👇"` (엔딩 없음) | 무한 루프 재생·저장/캡션 유도 극대화 |

---

## 한 줄 실행 방법 (초보자용)

터미널(PowerShell)에서 `news-reels-v1` 폴더로 이동한 뒤 아래 명령어 한 줄만 실행하면 됩니다.

### 1) 기본 25초 뉴스 브리핑 릴스 만들기
```powershell
python scripts/pipeline.py --from-carousel "C:\Users\jinse\OneDrive\바탕 화면\카드봇\news-carousel-v1\work\run_economy" --mode 25s_press_briefing
```

### 2) 7초 초고속 루프형 릴스 만들기
```powershell
python scripts/pipeline.py --from-carousel "C:\Users\jinse\OneDrive\바탕 화면\카드봇\news-carousel-v1\work\run_economy" --mode 7s_loop_hook
```

### 3) 배경음악(BGM) 넣어서 만들기 (선택)
```powershell
python scripts/pipeline.py --from-carousel "C:\Users\jinse\OneDrive\바탕 화면\카드봇\news-carousel-v1\work\run_economy" --mode 25s_press_briefing --bgm "C:\경로\배경음악.mp3"
```
> BGM을 넣지 않으면 인스타그램·유튜브 업로드 오류가 나지 않도록 무음 스테레오 오디오 트랙이 자동으로 들어갑니다.

---

## 생성되는 결과물
실행이 끝나면 `E:\인스타릴스\완성본\<날짜>_<분야>_<슬러그>\<모드>\` 폴더에 아래 파일들이 저장됩니다.
- `final_reels.mp4`: 1080×1920, 30fps, H.264(`yuv420p`, `+faststart`) 완성 영상
- `reels_bible.json`: 릴스 전용으로 변환된 컷별 대본·레이아웃·사진 경로 데이터
- `reels_caption_ko.txt`: 바로 복사해 붙여넣을 수 있는 인스타/쇼츠용 캡션 + 해시태그 + 언론사 출처
- `debug_safezone_grid.jpg`: 자막과 UI가 안전구역 안에 들어갔는지 눈으로 점검하는 그리드 이미지

---

## 핵심 설계 규격
- **1사진 1컷 원칙**: 한 영상 안에서 같은 보도사진을 중복 사용하지 않습니다.
- **자동 레이아웃 분기**:
  - **세로 인물 사진**: OpenCV 얼굴 감지로 얼굴 중심을 보호한 9:16 풀블리드 + 부드러운 줌인(`1.00 -> 1.06`).
  - **가로 16:9 또는 1.8배 초과 확대 사진**: 원본 비율을 해치지 않도록 `ambient_blur_bg` 블러 배경 위에 둥근 모서리 매거진 프레임으로 배치하고 미세 줌/수평 패닝 적용.
- **안전구역 (Safe Zone)**:
  - 상단 여백: `y >= 220px` (우측 상단 `©사진 출처`만 `y = 235px`에 은은한 그림자와 함께 표시, 좌측 `@계정명` 제거)
  - 하단 자막 한계: `y <= 1380px` (본문 마지막 줄 `y <= 1320px`)
  - 우측 UI 회피: `x <= 900px` (텍스트 영역 `x: 70 ~ 890px`, 최대 폭 `820px`)
  - 3:4 프로필 그리드 안전선: `y: 240 ~ 1680px`
- **카드뉴스 미니멀 타이포그래피 통일 규격 (`news-carousel-v1` 매거진 포맷 100% 동일)**:
  - **표지(Cut 1 & Frame 0)**: `Pretendard ExtraBold` **`98px`** 고정(`min_font_size = 90px`), 순백색 `#FFFFFF`, 줄간격 `1.18`, `x = 64px`, 최대 폭 `840px`(`64 ~ 904px`), 외곽선 제거 + 은은한 드롭 섀도우, 노란색 카테고리 박스 제거. 표지 하단 `y = 1335px`에 `[brand_label] ····· [channel_logo.png] ····· [소문자 카테고리]` 대칭 점선 바 배치.
  - **본문 컷(Cut 2~N)**: `#01`/`#02` 번호 라벨 제거. 소제목 `Pretendard ExtraBold` **`50px`**(`#FFFFFF`), 본문 `Pretendard Regular` **`35px`**(`#F2F2F5`, 줄간격 `1.48`, 소제목-본문 간격 `22px`). 하단 중앙(`x = 540px, y = 1355px`) `36×36px` 반투명(`65%`) 미니 로고 배치.
  - **하단 암부 그라데이션(`bottom_scrim`)**: 글씨가 있는 컷에 `y = 42% ~ 100%` 선형 검은색 그라데이션(바닥 alpha `245`) 적용. 제목·본문이 모두 없는 순수 사진 컷은 그라데이션과 미니 로고 자동 생략.
- **엔딩 카드 (`25s_press_briefing`)**: 표지 사진 45% 반투명 실루엣 배경 + `transparent_outline` 팔로우 배지(`channel_logo.png` + 계정명 + 파란 팔로우 버튼) + 댓글 유도 질문 1줄(이모지 깨짐 방지).
