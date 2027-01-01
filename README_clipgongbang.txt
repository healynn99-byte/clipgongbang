클립공방 개인용 서버

1) Python 3.11 이상과 ffmpeg가 설치된 서버에서 실행
2) pip install -r requirements_clipgongbang.txt
3) 환경변수 YOUTUBE_API_KEY에 Google Cloud에서 발급한 YouTube Data API v3 키 설정
4) 환경변수 CLIP_ALLOWED_ORIGINS에 실제 배포한 클립공방 웹앱 주소 설정
5) uvicorn clipgongbang_server:app --host 0.0.0.0 --port 8000
6) 웹앱의 다운로드 서버 주소에 배포 서버 HTTPS 주소 입력

검색은 최근 30일, Creative Commons 필터, 조회수 내림차순으로 표시합니다.
주의: API 검색 결과의 Creative Commons 표시는 업로더의 권리 보유를 보증하지 않습니다. 재사용 전 권리와 라이선스를 직접 확인하세요. yt-dlp 다운로드는 본인 소유 또는 별도 허락을 받은 영상에만 사용하세요.
서버 공개 배포 시 API 키는 반드시 서버 환경변수로만 보관하고, 인증/요청 제한을 추가하세요.
