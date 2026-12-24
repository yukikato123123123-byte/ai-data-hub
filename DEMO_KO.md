# 주문 읽기 시연 (demo6) — Windows 실행 방법

1. Python 3.10 이상 설치
2. Tesseract OCR 설치 (UB Mannheim 배포판). 설치 중 추가 언어에서 **Japanese** 선택
3. 이 폴더에서 PowerShell 실행:

       python -m venv .venv
       .venv\Scripts\Activate.ps1
       pip install -e ".[web]"
       $env:TESSERACT_CMD="C:\Program Files\Tesseract-OCR\tesseract.exe"
       python -m uvicorn server.orders_demo:app --host 127.0.0.1 --port 8010

4. 브라우저에서 http://127.0.0.1:8010 접속, demo_data/orders 의 파일을 올립니다.

- 마스터: demo_data/master (다른 폴더는 $env:ORDERS_MASTERS)
- 배운 별칭: demo_data/aliases.csv (시연을 처음 상태로 돌리려면 삭제)
- 이 화면에는 로그인이 없습니다. 127.0.0.1 외에는 열지 마십시오.
- PDF/이미지는 '품명·규격·수량·단위' 4열 표 양식, 1페이지만 지원합니다.

## 조선어 주문서 (demo6)
- PDF·이미지를 읽으려면 kor.traineddata 가 필요합니다. 프로젝트 폴더에서:

       Invoke-WebRequest "https://github.com/tesseract-ocr/tessdata_best/raw/main/kor.traineddata" -OutFile tessdata\kor.traineddata
       $env:TESSDATA_PREFIX="$PWD\tessdata"

- 화면의 '주문자료'에서 '조선어 주문서'를 고른 뒤 demo_data\orders_ko 의 파일을 올립니다.
