# news-reels-v1 — 6대 분야 뉴스 릴스·쇼츠 자동 제작기

`news-carousel-v1`로 만든 카드뉴스(`news_bible.json` 및 보도사진)를 불러와 **인스타그램 릴스(9:16)**와 **유튜브 쇼츠(9:16)** 영상(`1080×1920`, `30fps`, `H.264`)으로 자동 제작하는 독립형 파이썬 엔진입니다.

---

## 1. 다른 PC에서 처음 사용할 때 (계정명 & 로고 설정)

GitHub에는 내 계정 정보와 로고가 올라가지 않으므로, 처음 내려받은 PC에서는 아래 2단계만 설정하면 바로 내 채널로 영상을 만들 수 있습니다.

1. `news-reels-v1` 폴더 안에 있는 **`local_profile.example` 폴더를 복사해서 `local_profile`이라는 이름으로 새 폴더를 만듭니다.**
2. `local_profile` 폴더 안의 `profile.example.json` 파일 이름을 **`profile.json`** 으로 바꾸고, 메모장으로 열어 본인 채널 정보로 수정합니다:
   - `"channel_handle"`: 영상 상단에 표시될 인스타그램 아이디 (예: `"@my_news_channel"`)
   - `"brand_label"`: 엔딩 팔로우 배지 가운데 표시될 영문/브랜드명 (예: `"my_news_channel"`)
   - `"channel_name_ko"`: 엔딩 화면에 표시될 한글 채널명 (예: `"마이 뉴스 매거진"`)
3. 본인 채널의 흰색 로고 이미지 파일을 **`local_profile/channel_logo.png`** 이름으로 넣어 줍니다. (투명 배경 PNG 권장)

> 참고: `news-reels-v1/local_profile/` 폴더가 없으면 자동으로 같은 상위 폴더의 `news-carousel-v1/local_profile/` 설정을 읽어옵니다.

---

## 2. 필수 프로그램 설치

1. Python 패키지 설치:
   ```powershell
   pip install -r requirements.txt
   ```
2. 시스템 **FFmpeg**가 설치되어 있어야 합니다. (PowerShell에서 `ffmpeg -version`이 실행되면 준비 완료)

---

## 3. 한 줄 실행 방법

PowerShell에서 `news-reels-v1` 폴더로 이동한 뒤 아래 명령어를 실행하세요.

### ① 25초 뉴스 브리핑 릴스 (기본값)
```powershell
python scripts/pipeline.py --from-carousel "카드뉴스_작업폴더_경로" --mode 25s_press_briefing
```

### ② 7초 초고속 루프형 릴스
```powershell
python scripts/pipeline.py --from-carousel "카드뉴스_작업폴더_경로" --mode 7s_loop_hook
```

### ③ 배경음악(BGM) 넣기
- `assets/bgm/` 폴더에 `.mp3` 파일을 넣어 두면 `--bgm` 옵션 없이도 자동으로 `-16 LUFS`로 입혀집니다.
- 특정 음악을 쓰고 싶으면 `--bgm "음악파일경로.mp3"`를 추가하세요.

---

## 4. 결과물 저장 위치
- 기본 저장 경로: `E:\인스타릴스\완성본\<날짜>_<분야>_<슬러그>\<모드>\` (E 드라이브가 없는 PC에서는 `news-reels-v1/output/` 아래에 저장됩니다.)
- 생성 파일: `final_reels.mp4`, `reels_caption_ko.txt`, `debug_safezone_grid.jpg`, `reels_bible.json`
