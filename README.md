# 연예인 유튜브 채널

https://youngdoolee-create.github.io/Celebrity-YouTube/

연예인 개인 유튜브 채널 모아보기. 사이트를 여는 사람은 API 키가 필요 없습니다.

- `channels.json` — 채널 명단 (남자/여자, 이름, 핸들)
- `collect.py` — 매일 아침 GitHub Actions가 실행해서 유튜브 공식 API로 정보를 모읍니다
- `.github/workflows/update.yml` — 매일 한국 시간 오전 6시 17분 자동 실행, Actions 화면에서 바로 실행도 가능
- 모은 데이터는 `data` 브랜치에 저장되고, 사이트가 그 파일을 읽습니다
- API 키는 저장소 Settings → Secrets and variables → Actions 의 `YT_API_KEY` 에만 있습니다
