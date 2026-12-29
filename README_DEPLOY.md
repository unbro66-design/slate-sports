# SLATE SPORTS 배포 안내

1. 이 폴더의 파일들을 GitHub 새 저장소에 업로드합니다.
2. https://render.com 로그인 -> New -> Web Service -> 해당 GitHub 저장소 선택
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `gunicorn server:app --bind 0.0.0.0:$PORT --workers 1 --threads 4`
5. Create Web Service 클릭 -> 몇 분 뒤 발급된 `https://slate-sports-xxxx.onrender.com` 주소를 친구들에게 공유하면 회원가입·로그인·C.V 베팅·문의·관리자 화면이 모두 작동합니다.
