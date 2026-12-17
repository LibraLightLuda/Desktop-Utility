# Desktop Utility

Windows용 키 입력과 커서 이동 자동화 유틸리티입니다. 실행 후 시작 버튼을 눌러야 입력을 시작합니다.

## 다운로드

[최신 GitHub 릴리스](https://github.com/LibraLightLuda/Desktop-Utility/releases/latest)에서 Windows 실행 파일을 내려받을 수 있습니다. 프로그램을 시작하면 Windows가 관리자 권한을 요청합니다.

## 빌드 및 배포

Windows에서 Python을 설치하고 `build.bat`를 실행하면 자동 검사 후 `dist\Desktop Utility.exe`를 생성합니다.

배포는 저장소 소유자가 명시적으로 요청할 때만 GitHub 릴리스로 진행합니다. 커밋과 푸시는 배포를 실행하지 않습니다.

## 로컬 데이터

사용자가 변경한 설정과 오류 로그는 `%LOCALAPPDATA%\DesktopUtility`에 저장됩니다. 내장 프리셋은 키, 주기, 홀딩 등의 동작 설정으로 구성되어 있습니다. 프로그램에는 설정이나 오류 로그를 외부로 전송하는 기능이 없습니다.

[기능 명세서](g_macro_기능명세서.md)
