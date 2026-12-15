# 시그널 봇 - 탑스탁 실시간 알림

평일 장중(09:00~15:30) 5분마다 `screen.py --auto`를 실행해 탑스탁 첫 발산(S급)·이튿날 검증·낙폭과대 종목을 텔레그램으로 보냅니다.

필요한 Secrets (Settings → Secrets and variables → Actions):
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `DART_API_KEY` (선택, 공시 제목을 사유에 붙임)

수동 실행: Actions 탭 → topstock-alert → Run workflow
