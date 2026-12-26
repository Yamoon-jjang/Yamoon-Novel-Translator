<div align="center">

# 야문 Novel Translator

**치장하지 않는다. 각색하지 않는다. 빠뜨리지 않는다.**

중국어 · 일본어 · 영어 소설과 문서(TXT · PDF · EPUB)를 원문의 의미와 문체를 충실하게 한국어로 옮기는<br>
**로컬 LLM 중심**의 Windows 소설 번역 프로그램

<sub>A local-LLM-first Windows app that translates Chinese, Japanese and English novels (TXT · PDF · EPUB) into Korean — with a focus on faithful translation. · <a href="#english">English summary</a></sub>

[![Release](https://img.shields.io/github/v/release/Yamoon-jjang/Yamoon-Novel-Translator?label=%EB%B0%B0%ED%8F%AC%EB%B3%B8&color=2f5aa8)](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)
![Engine](https://img.shields.io/badge/%EC%A3%BC%20%EC%97%94%EC%A7%84-%EB%A1%9C%EC%BB%AC%20LLM%20(Ollama)-7c3aed)
![Languages](https://img.shields.io/badge/%EC%A4%91%20%C2%B7%20%EC%9D%BC%20%C2%B7%20%EC%98%81%20%E2%86%92%20%ED%95%9C%EA%B5%AD%EC%96%B4-0f766e)
![Platform](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

<img src="docs/screenshots/01-main-result.png" alt="야문 Novel Translator 번역 결과 화면" width="100%">

</div>

---

## 프로그램 소개

야문 Novel Translator는 장편 소설을 한국어로 번역하고 읽기 편하게 다듬기 위한 무료 Windows 프로그램입니다. 로컬 LLM을 중심으로 설계했으며, Gemini와 OpenAI도 필요에 따라 함께 사용할 수 있습니다.

번역의 목표는 단순히 자연스러운 한국어 문장을 만드는 데 그치지 않습니다. 원문의 의미, 작가의 문체, 사건의 흐름과 인물 관계를 충실하게 보존하면서 한국어 소설로 읽기 좋은 결과를 만드는 것입니다.

- **원문 충실도** — 원문에 없는 내용을 덧붙이거나 각색하지 않고, 원문의 표현과 분위기를 살리는 것을 목표로 합니다.
- **장편 번역** — 인명·지명·용어 및 인물의 말투와 호칭을 일관되게 관리합니다.
- **작업 연속성** — 중단된 번역을 이어가고, 실패하거나 미완료된 부분을 다시 처리할 수 있습니다.
- **한국어 재정비** — 이미 번역된 소설의 어순, 조사, 직역투와 대사 흐름을 자연스럽게 다듬습니다.

**[최신 Windows Portable 다운로드](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)** · [전체 버전 및 변경 내역](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases) · [사용 설명서](app/docs/사용설명서.html)

## 주요 기능

| 기능 | 설명 |
| --- | --- |
| 지원 언어 | 중국어 · 일본어 · 영어 → 한국어. 언어별 번역 프로필과 표기 옵션 제공 |
| 입력 형식 | TXT · PDF · EPUB · 텍스트 붙여넣기 |
| 번역 엔진 | 로컬 LLM(Ollama) · Google Gemini · OpenAI, 사용 순서 선택 |
| 문체 | 보통 / 자연스럽게, 사용자 번역 지침과 작품 메모 |
| 용어 관리 | 인명·지명·용어 자동 추출, 확정 용어집, 공용 용어집 |
| 인물 말투 | 인물 관계에 따른 존댓말·반말·호칭 분석 및 적용 옵션 |
| 장편 번역 | 단일 파일·폴더 번역, 일시정지, 중지, 이어 번역 및 재번역 |
| 번역 검증 | 문단 대응, 누락·중복·문단 밀림·미번역 문자 등 검사와 복구 |
| 한국어 재정비 | 번역문 또는 기존 한국어 TXT의 문장 다듬기와 검증 |
| 저장 및 내보내기 | 자동 TXT 저장, 읽기용 PDF·EPUB 내보내기 |

## 원문에 충실한 소설 번역

<img src="docs/screenshots/02-source-vs-translation.png" alt="원문과 번역문 문단 대응 비교" width="100%">

원문의 문단에 식별 번호를 부여하고 번역 결과와 대응시켜 누락, 중복, 순서 오류 및 일부 문단 밀림을 확인합니다. 문제가 있는 문단은 가능한 경우 따로 복구하여 정상적으로 번역된 부분을 보존합니다. 로컬 LLM에서는 구조화 출력도 활용합니다.

언어별 번역 프로필은 각 언어의 특성을 고려합니다. 중국어의 인명·친족·사제 관계와 무협 용어, 일본어의 생략 주어·경어·호칭, 영어의 시점·관용구·다의어 등을 문맥에 맞게 번역하도록 지원합니다. 작품에서 확정한 용어를 우선합니다.

번역 모델에 따라 오역이나 누락이 생길 수 있으며, 프로그램의 자동 검사가 모든 의미 오류를 발견하거나 완벽한 번역을 보장하는 것은 아닙니다. 최종적으로 해결되지 않은 문단은 작업 기록에서 확인할 수 있습니다.

## 인명·용어·인물 말투 관리

<table>
<tr>
<td width="50%"><img src="docs/screenshots/03-glossary.png" alt="확정 용어집 화면"></td>
<td width="50%"><img src="docs/screenshots/04-speech-levels.png" alt="인물 말투표 화면"></td>
</tr>
<tr>
<td><b>확정 용어집</b></td>
<td><b>인물 말투표</b></td>
</tr>
</table>

- **확정 용어집** — 인명, 지명, 문파, 주요 용어 등을 자동 추출하고 사용자가 검토·수정합니다. 한국어 이름이 겹치는 경우 확인할 수 있으며, 이름 표기만 바꿀 때는 가능한 경우 저장된 번역에도 반영합니다.
- **공용 용어집** — 여러 작품에서 사용할 용어를 관리하고 오래 사용하지 않은 항목을 정리할 수 있습니다.
- **인물 말투표** — 화자와 청자의 관계를 분석하여 존댓말·반말·호칭 등을 관리합니다. 말투표대로 적용하거나 모델에 맡기는 방식을 선택할 수 있습니다.
- **작품 개요 및 작품 메모** — 장르·배경·인물 관계를 참고하여 번역의 일관성을 높입니다. 작품 개요는 결말을 제외하도록 설계되어 있으며 수정하거나 사용하지 않을 수도 있습니다.
- **작품 태그와 줄거리** — 번역이 끝나면 결과 맨 위에 장르·소재·관계 등을 나타내는 태그와 간략한 줄거리를 넣습니다. 결말은 드러내지 않습니다.
- **사용자 번역 지침** — 작품이나 언어별 번역 선호 사항을 설정할 수 있습니다.

## 장편 및 폴더 번역

장시간 작업에서도 진행 상황을 저장하고 중단 후 이어갈 수 있도록 설계했습니다.

- **단일·폴더 번역** — 여러 TXT·PDF·EPUB 파일을 순서대로 처리하고, 독립 작품과 한 작품의 연속 파일을 구분하여 용어·말투를 관리합니다.
- **이어 번역** — 정상 번역된 문단을 재사용하고 미완료·실패 문단을 우선 처리합니다. 번역 설정이 변경된 경우 기존 결과를 유지할지 처음부터 다시 할지 선택할 수 있습니다.
- **작업 기록 관리** — 원본 경로, 원문 해시, 고유 작업 ID로 번역 작업을 구분합니다. 원문 스냅샷을 보관하고 출력 파일의 소유권을 확인하여 다른 작업의 결과나 외부에서 수정한 결과를 보호합니다.
- **기록 정리** — 보존 기간과 수동 정리 기능으로 DB의 번역 기록을 관리합니다. 원본 파일 및 저장된 결과 TXT는 삭제하지 않습니다.
- **장시간 작업 편의** — 실시간 번역 결과와 진행률, 예상 완료 시간, 작업 기록, 자동 재정비 및 작업 완료 후 PC 종료 옵션을 제공합니다.

> v2.7.9.1부터 새 작업 기록 DB를 사용합니다. 그 이전 버전의 DB는 자동 이관하지 않습니다. 업데이트 전 데이터 폴더를 백업하고 [릴리스 안내](.github/release-notes/v2.7.9.1.md)를 확인하세요.

## 한국어 소설 재정비

<img src="docs/screenshots/06-korean-refinement.png" alt="한국어 소설 재정비 화면" width="85%">

이미 번역된 한국어 소설이나 기존 한국어 TXT를 읽기 좋은 소설 문장으로 다듬는 독립 기능입니다.

- 직역투·어순·조사·문장 및 대사 흐름을 개선합니다.
- 줄거리·인물 이름·관계·말투를 보존하는 것을 목표로 하며, 의심되는 내용 변경을 확인하고 문제가 있는 문단은 원래 문장을 유지합니다.
- 기존 번역의 확정 용어와 말투표를 활용할 수 있습니다.
- 중단 후 이어서 재정비하거나 미완료 부분을 다시 처리할 수 있습니다.
- 번역 완료 후 자동으로 재정비하도록 설정할 수 있으며, 결과는 [야문 클린리더](https://github.com/Yamoon-jjang/Yamoon-CleanReader)에서 바로 열 수 있습니다.

## 번역 엔진 및 권장 환경

<img src="docs/screenshots/05-engine-settings-local-llm.png" alt="API 설정 및 로컬 LLM 엔진 선택" width="100%">

| 구분 | 로컬 LLM (Ollama) | Google Gemini / OpenAI |
| --- | --- | --- |
| 실행 환경 | 사용자 PC 또는 지정한 로컬 서버 | 서비스 서버 |
| 비용 | API 사용료 없음(자체 장비·전력 필요) | 서비스 요금 및 한도에 따름 |
| 번역 속도 | 모델과 하드웨어에 따라 다름 | 모델·서버 상태 및 요청 한도에 따라 다름 |
| 원문 처리 | 로컬 실행 시 외부 서비스로 전송하지 않음 | API 서비스로 전송 |
| 용도 | 주 번역 엔진, 용어·말투 분석 및 재정비 | 선택 가능한 번역·분석·보조 엔진 |

사용할 엔진과 순서를 지정할 수 있습니다. 엔진이 번역에 실패할 경우 정상 결과를 보존하고 설정한 후속 엔진으로 미완료 부분을 처리할 수 있습니다. 외부 API 이용 시 각 서비스의 정책과 요금이 적용되며, 모델 선택과 라이선스 준수는 사용자의 책임입니다. 미성년자가 관련된 성적 내용은 번역 대상에서 제외합니다.

**권장 환경:** Windows 10 / 11 (64비트), 로컬 LLM 사용 시 VRAM 16GB 권장. Gemma 4 26B 계열 등 한국어 번역에 적합한 모델을 사용할 수 있으며, 메모리가 부족한 환경에서는 더 작은 모델이나 적절한 양자화 모델을 선택하세요. 실제 메모리 사용량은 모델·양자화·컨텍스트 설정에 따라 달라집니다.

## 내려받기 및 사용 방법

1. [최신 릴리스](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)에서 Windows Portable ZIP을 다운로드합니다.
2. ZIP을 원하는 폴더에 풉니다. 별도의 프로그램 설치 과정은 없습니다.
3. `NovelTranslator.exe`를 실행합니다. 개인 제작 프로그램으로 코드 서명이 되어 있지 않으므로 Windows 보안 경고가 나타날 수 있습니다. 다운로드 출처를 확인하세요.
4. 로컬 LLM을 이용하려면 [Ollama](https://ollama.com)를 설치하고 모델을 받은 뒤, 프로그램의 API 설정에서 로컬 LLM을 설정합니다. Gemini·OpenAI를 사용하려면 해당 API 설정을 입력합니다.
5. 원문을 열고 언어·번역 방식·출력 폴더를 선택한 뒤 번역을 시작합니다.

PDF는 텍스트가 포함된 문서를 지원하며 이미지로만 구성된 스캔 PDF는 OCR이 필요합니다. EPUB은 DRM이 없는 파일을 지원합니다. 자동 저장 형식은 TXT이며 읽기용 PDF·EPUB 내보내기도 지원합니다.

설치, 모델 설정, 용어집, 말투표, 재정비, DB 백업 및 복구에 관한 자세한 내용은 프로그램에 포함된 **사용설명서.html**을 참고하세요.

## 개발 및 빌드

<details>
<summary>소스에서 Windows Portable 빌드하기</summary>

Windows의 Python 3.12 환경에서 실행합니다.

```bat
cd app
python -m pip install -r requirements-build.txt -c constraints-build.txt
build_windows.bat
```

빌드 과정은 기존 자동 회귀 검증 및 실행 파일 점검을 수행합니다. GitHub Actions도 동일한 빌드 절차를 사용합니다. 버전별 변경 사항과 배포 내역은 [Releases](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases)에서 확인할 수 있습니다.

</details>

---

<a id="english"></a>

## English

**Yamoon Novel Translator** is a free Windows desktop application for translating Chinese, Japanese and English novels and documents into Korean. It is designed around a local LLM via [Ollama](https://ollama.com), with Google Gemini and OpenAI as optional engines.

Its primary goal is faithful, readable Korean translation while preserving the original meaning, narrative voice and character relationships.

- TXT, PDF and EPUB input; TXT output and reader-friendly PDF/EPUB export.
- Language-specific translation profiles, automatic terminology extraction, confirmed and shared glossaries, character speech-level tables and book context.
- Paragraph-level checks, recovery of incomplete translations, resumable single-file and folder jobs, source and output protection.
- Korean prose refinement with content-preservation checks and resumable progress.
- Local-first operation with configurable engine order and optional cloud providers. Translation quality and speed vary by model and hardware; automatic checks cannot guarantee error-free results.
- Sexual content involving minors is excluded from translation.

**[Download the latest portable release](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)**. Windows 10/11 (64-bit); 16 GB VRAM recommended for local models. The interface and manual are in Korean.

---

## 라이선스 · 이용 안내 / License & Terms of use

[MIT License](LICENSE) — 누구나 무료로 사용 · 수정 · 재배포할 수 있습니다. 재배포하거나 고쳐서 배포할 때는 `LICENSE`의 원작자(야문 짱)와 출처 주소를 그대로 남겨 주세요.
배포본에 포함된 Qt(PySide6, LGPL-3.0), pypdf(BSD-3-Clause) 등 외부 구성 요소의 라이선스는 [THIRD_PARTY_NOTICES.txt](app/THIRD_PARTY_NOTICES.txt)에 있습니다.

- 이 프로그램은 번역 **도구**입니다. 번역할 작품의 저작권과, 번역 결과를 공유 · 배포하는 데 따르는 책임은 사용자에게 있습니다.
- 이 프로그램은 있는 그대로 제공되며, 사용으로 생긴 문제에 대해 제작자는 책임지지 않습니다. 중요한 파일은 미리 백업해 두세요.

**English** — Released under the [MIT License](LICENSE): free to use, modify and redistribute, provided the copyright notice and source link are kept.
Licenses of the external components included in the release, such as Qt (PySide6, LGPL-3.0) and pypdf (BSD-3-Clause), are listed in [THIRD_PARTY_NOTICES.txt](app/THIRD_PARTY_NOTICES.txt).

- This program is a translation **tool**. You are responsible for the copyright of the works you translate and for sharing or distributing the translated results.
- Provided "as is", without warranty of any kind; the author is not liable for any problems arising from its use. Back up important files beforehand.

<div align="center"><sub>제작 · 야문 짱 &amp; Claude (협동작)</sub></div>
