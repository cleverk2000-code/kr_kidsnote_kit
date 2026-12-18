# KR Kidsnote Kit

[한국어](README.md) | [English](README.en.md)

[![HACS Validate](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hacs.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hassfest.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hassfest.yml)
[![Tests](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/test.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/redchupa/kr_kidsnote_kit?label=release)](https://github.com/redchupa/kr_kidsnote_kit/releases)
[![License](https://img.shields.io/github/license/redchupa/kr_kidsnote_kit)](LICENSE)

어린이집·유치원 키즈노트의 알림장, 앨범, 공지사항, 식단표, 일정표, 투약의뢰서, 귀가동의서, 체온기록과 사진·영상·첨부문서를 Home Assistant 로컬에 자동으로 백업하고, 사이드바 보관함에서 바로 열어볼 수 있는 HACS 커스텀 통합입니다.

별도 Docker 애드온 없이 Home Assistant 내부에서 바로 실행되며, 기존 `kidsnote-ha-backup` 애드온의 보관함 뷰어와 자동 백업, 준비물·일정 추출, 통계분석 기능을 그대로 통합했습니다.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=redchupa&repository=kr_kidsnote_kit&category=integration)

## 포크 설치 및 보관함 조회

- 포크: [cleverk2000-code/kr_kidsnote_kit](https://github.com/cleverk2000-code/kr_kidsnote_kit). 원본: [redchupa/kr_kidsnote_kit](https://github.com/redchupa/kr_kidsnote_kit) (AGPL-3.0).
- 목록 탭은 Home Assistant 날짜 기준으로 오늘부터 한 달 전까지 기본 표시합니다. **날짜 → 전체 기간** 또는 특정 월로 과거 기록을 조회할 수 있습니다. 월 단위 체온 기록은 기간과 겹치는 월 묶음을 표시합니다.
- 첫 조회에서는 목록을 만들고, 이후 같은 탭은 메모리에 있는 목록을 재사용합니다. 백업 결과가 바뀌거나 캐시가 만료되면 다시 읽습니다. 보관함 원본·백업 범위·로그인·경로 설정은 변경하지 않습니다.
- 이미 설치했다면 HACS에서 이 포크를 열어 **다시 다운로드 → 기본 브랜치(main)** 를 선택한 뒤 Home Assistant를 한 번 재시작하세요. 같은 `kr_kidsnote_kit` 통합을 덮어쓰므로 **설정 → 기기 및 서비스의 기존 통합 항목은 삭제하거나 다시 추가하지 마세요.** 아래 원본 설치 안내는 신규 설치용입니다.

## 주요 기능

- 8가지 키즈노트 기록(알림장, 앨범, 공지사항, 식단표, 일정표, 투약의뢰서, 귀가동의서, 체온기록)과 원본 사진·영상·문서 첨부파일을 로컬에 영구 보관합니다.
- PDF, HWP, HWPX, PPTX, DOCX 첨부문서의 텍스트를 추출해 검색과 준비물·일정 보드에 함께 반영합니다.
- 선생님 알림장과 공지에서 준비물 요청과 다가오는 일정을 자동 추출하고, Home Assistant 기본 `calendar` 엔티티로도 바로 확인할 수 있습니다.
- 사이드바 보관함 패널(7가지 테마: 자동/화이트/블랙/블루/아이보리/귀여운 컨셉/미래지향적)에서 월별 사진·영상 ZIP 다운로드, 가정 메모, 작성 시각·반복 문구 통계분석을 지원합니다.
- `sensor`(백업 상태, 전체 보관 기록 수, 미확인 준비물 수, 보관함 사용 용량), `calendar`(어린이집 일정), `button`(지금 동기화) 엔티티를 제공합니다.
- 새 기록이 저장되면 `kr_kidsnote_kit_backup_completed` 이벤트를 발행해 자동화·알림에 활용할 수 있습니다.
- 기존 애드온에서 백업해 둔 폴더를 `/share`나 `/media`에 두었다면, 설정의 보관함 경로에 지정해 기존 기록을 이어서 볼 수 있습니다.

## 설치 및 설정

1. 위 MY HACS 버튼을 누르거나 HACS에서 `https://github.com/redchupa/kr_kidsnote_kit` (Integration)를 추가해 다운로드합니다.
2. Home Assistant를 재시작합니다.
3. 설정 → 기기 및 서비스 → 통합 추가에서 `KR Kidsnote Kit`을 추가합니다.
4. 키즈노트 앱에서 쓰는 아이디·비밀번호만 입력하면 끝입니다. 백업은 24시간마다, 모든 아이·모든 항목으로 시작합니다.
   - 2단계 인증 계정은 아이디·비밀번호를 비워 두고 접힌 **고급 설정**을 열어 `sessionid` 쿠키 값을 넣습니다. 쿠키 복사 방법은 입력란 아래에 안내됩니다.
   - 백업 주기, 백업할 아이, 백업 항목, 보관 폴더는 설치 후 통합 페이지의 **구성** 버튼에서 바꿀 수 있고, 항목마다 설명과 예시가 표시됩니다.

### 보관 폴더와 Home Assistant 백업

보관 폴더를 비워 두면 사진과 영상이 설정 폴더 안(`.storage/kr_kidsnote_kit/archive`)에 저장됩니다. 이 위치는 Home Assistant 전체 백업에 그대로 포함되므로, 앨범이 많으면 백업 파일이 크게 늘어납니다. 사진이 많다면 통합 옵션의 보관 폴더를 `/media/kidsnote`처럼 `/media` 아래로 지정하는 것을 권장합니다. 폴더를 바꾸면 기존 파일은 자동으로 옮겨지지 않으니, 필요하면 직접 옮긴 뒤 경로를 바꿔 주세요.

### 기존 `kidsnote-ha-backup` 애드온에서 옮겨오기

애드온은 기록을 `/addon_configs/<애드온 ID>_kidsnote_backup/backup` 폴더에 저장합니다. 이 폴더는 Home Assistant 본체가 읽을 수 없는 위치라서 통합에서 바로 지정할 수 없습니다.

1. Samba·File editor 같은 애드온으로 위 `backup` 폴더를 통째로 `/share/kidsnote`(또는 `/media/kidsnote`)에 복사합니다.
2. 통합 옵션의 보관 폴더를 `/share/kidsnote`로 지정합니다. 폴더 구조(`children/…`)가 같아 기존 알림장·앨범·준비물·일정이 그대로 보입니다.
3. 두 쪽에 모두 키즈노트 로그인을 해 두면 같은 기록을 두 번씩 받아 키즈노트 서버 요청이 늘어납니다. 통합으로 옮겼다면 애드온은 중지하거나 삭제하세요.

애드온과 통합은 사이드바 메뉴, 엔티티, 이벤트 이름(`kidsnote_backup_completed` / `kr_kidsnote_kit_backup_completed`)이 서로 달라 함께 설치해도 충돌하지 않습니다. 애드온 이벤트를 쓰던 자동화는 이벤트 이름만 바꿔 주세요.

## 보안 및 서버 부하 방지

- 비밀번호와 세션 쿠키는 Home Assistant 비밀번호 입력 필드로만 받으며, 옵션 화면 재열기·진단 리포트·로그 어디에도 평문으로 출력하지 않습니다.
- 세션 쿠키는 정확히 `www.kidsnote.com` 호스트에만 전송하고 외부 CDN에는 전달하지 않습니다.
- 모든 뷰어 API는 Home Assistant 인증이 필수이며, 사진·영상·ZIP 파일은 짧은 유효기간의 서명 토큰과 경로 이탈(`..`·심볼릭 링크) 차단 검증을 거칩니다.
- 키즈노트 서버에 부담을 주지 않도록 API 요청 최소 1초·첨부파일 최소 2초 간격, 최소 동기화 주기 6시간, 수동 동기화 15분 쿨다운, 재시작 시 최대 30분 분산 지연, HTTP 429/503 응답 시 최소 60분 자동 대기가 기본 적용됩니다.

## 문의 및 라이선스

- 버그 제보 및 문의: <https://github.com/redchupa/kr_kidsnote_kit/issues>
- 라이선스: AGPL-3.0 — [LICENSE](LICENSE)

---

## ☕ 후원

유용하게 쓰고 계시다면 커피 한 잔으로 응원해 주세요 ☕
프로젝트를 꾸준히 유지하고 개선하는 데 큰 힘이 됩니다.

<table>
  <tr>
    <td align="center">
      <b>Toss (토스)</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/kr_kidsnote_kit/main/images/toss-donation.png" alt="Toss 후원 QR" width="200"/>
    </td>
    <td align="center">
      <b>PayPal</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/kr_kidsnote_kit/main/images/paypal-donation.png" alt="PayPal 후원 QR" width="200"/>
    </td>
  </tr>
</table>

<p align="center">
  <a href="https://github.com/sponsors/redchupa"><img src="https://img.shields.io/badge/GitHub_Sponsors-❤️-pink?style=for-the-badge&logo=githubsponsors" alt="GitHub Sponsors"></a>
  <a href="https://www.paypal.com/redchupa"><img src="https://img.shields.io/badge/PayPal-후원-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="PayPal"></a>
</p>

도움이 되셨다면 저장소 우측 상단 ⭐ Star도 한 번 눌러 주세요.

<!-- ai-policy:start -->
## 🛡️ AI 사용 및 서버 보호 정책

이 저장소의 코드는 **Kidsnote (키즈노트)** 서버에 부담을 주지 않도록 요청 간격·대기·쿨다운 같은 **서버 보호 로직**을 포함하고 있습니다.
코드를 일부만 가져가거나 AI 도구로 재작성하더라도 이 로직을 제거·우회·단축하는 것은 허용되지 않습니다.
AI 코딩 도구와 에이전트는 [AGENTS.md](AGENTS.md)의 규칙을 따라야 합니다. 재사용 조건은 [LICENSE](LICENSE)(AGPL-3.0: 수정본·서비스 제공 시 전체 소스 공개 의무)를 확인하세요.
<!-- ai-policy:end -->

### 지금 동기화

관리자는 보관함 상단의 **지금 동기화**로 키즈노트 서버에서 새 내용을 가져올 수 있습니다. 기존 요청 간격, 최근 완료 후 15분의 재요청 제한, 서버가 보낸 재시도 대기 조건을 그대로 지킵니다. 자동 백업 간격은 통합의 **구성**에서 지정한 기존 값이 유지되며, 고정 시각이 아니라 백업 종료 시점과 분산 대기(최대 30분)를 기준으로 계산합니다. 보관함 상단에서 다음 예정 시각을 확인할 수 있습니다.
