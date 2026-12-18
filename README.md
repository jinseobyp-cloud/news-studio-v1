# news-studio-v1 — 카드뉴스(4:5) + 릴스·쇼츠(9:16) 통합 제작 스튜디오

`news-carousel-v1`(인스타그램 4:5 매거진 카드뉴스)과 `news-reels-v1`(9:16 릴스·쇼츠 영상)을 하나로 통합한 프로젝트입니다.
계정 정보(`local_profile/`)는 GitHub에 올라가지 않으므로, 가족이나 다른 PC에서도 안전하게 각자의 채널명과 로고로 사용할 수 있습니다.

---

## 1. 다른 PC에서 처음 설치하고 내 계정으로 설정하기

### ① 저장소 내려받기 (`git clone`)
터미널(PowerShell)에서 원하는 폴더로 이동한 뒤 아래 명령어를 실행합니다.
```powershell
git clone <저장소_URL> news-studio-v1
cd news-studio-v1
pip install -r carousel/requirements.txt
pip install -r reels/requirements.txt
```

### ② 개인 프로필·로고 설정 (`local_profile/` 만들기)
1. `local_profile.example` 폴더를 복사해서 같은 위치에 **`local_profile`** 이름으로 붙여넣습니다.
2. `local_profile/profile.example.json` 파일 이름을 **`profile.json`**으로 바꾸고, 메모장으로 열어 본인 인스타그램 계정 정보로 수정합니다.
   - `channel_handle`: `@내_인스타_아이디`
   - `brand_label`: `my_brand` (표지·엔딩 대칭 바 좌측 문구)
   - `channel_name_ko`: `내 채널 한글 이름`
3. `local_profile/channel_logo.png`(흰색 라인 투명 로고)와 `channel_logo_dark.png`(어두운 라인 로고)를 본인 채널 로고 이미지로 교체합니다.
4. `carousel/.env.example`을 참고해 루트 폴더에 `.env` 파일을 만들고 `GEMINI_API_KEY`를 입력합니다.

> **안심하세요!** `local_profile/` 폴더와 `.env` 파일은 `.gitignore`로 차단되어 있어, 나중에 `git push`를 해도 내 계정명·로고·API 키는 GitHub에 절대 올라가지 않습니다.

---

## 2. 한 줄로 실행하기 (`run.py`)

### ① 카드뉴스 + 릴스 한 번에 만들기 (기본값 `--output-type all`)
```powershell
# 1단계: 고유 사진 장수 먼저 확인하기 (--cards 생략)
python run.py --category entertainment --input-url "기사URL"

# 2단계: 추천받은 장수로 카드뉴스 + 25초 릴스 한 번에 생성하기
python run.py --category entertainment --input-url "기사URL" --cards 6
```

### ② 카드뉴스만 또는 릴스만 만들기
```powershell
# 카드뉴스만 만들기
python run.py --category economy --input-url "기사URL" --cards 5 --output-type carousel

# 7초 루프형 릴스까지 만들기
python run.py --category culture --input-url "기사URL" --cards 5 --reels-mode 7s_loop_hook

# 원하는 배경음악(BGM) 직접 지정하기
python run.py --category sports --input-url "기사URL" --cards 4 --bgm "C:\경로\음악.mp3"
```
> `--bgm`을 지정하지 않으면 `reels/assets/bgm/` 폴더에서 현재 분야(`entertainment`, `economy`, `culture`, `politics`, `variety`, `sports`) 이름이 포함된 곡을 우선 찾고, 없으면 전체 곡 중 무작위로 1곡을 자동 선택합니다.

---

## 3. 최신 기능 업데이트 받기 (`git pull`)

기능이 개선되었을 때 다른 PC에서 최신 코드를 받으려면 `news-studio-v1` 폴더에서 아래 한 줄만 실행하면 됩니다.
```powershell
git pull
```
(`local_profile/`과 `.env`는 Git 추적 대상이 아니므로 덮어쓰이지 않고 그대로 유지됩니다.)
