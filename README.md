<div align="center">

# 야문 Novel Translator

**치장하지 않는다. 각색하지 않는다. 빠뜨리지 않는다.**

중국어 · 일본어 · 영어 소설과 문서(TXT · PDF · EPUB)를 원문 그대로의 뜻과 수위, 문체로 한국어에 옮기는<br>
**로컬 LLM 중심**의 Windows 소설 번역 프로그램

<sub>A local-LLM-first Windows app that translates Chinese, Japanese and English novels (TXT · PDF · EPUB) into Korean — faithfully, without embellishment or omission. · <a href="#english">English summary</a></sub>

[![Release](https://img.shields.io/github/v/release/Yamoon-jjang/Yamoon-Novel-Translator?label=%EB%B0%B0%ED%8F%AC%EB%B3%B8&color=2f5aa8)](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)
![Engine](https://img.shields.io/badge/%EC%A3%BC%20%EC%97%94%EC%A7%84-%EB%A1%9C%EC%BB%AC%20LLM%20(Ollama)-7c3aed)
![Languages](https://img.shields.io/badge/%EC%A4%91%20%C2%B7%20%EC%9D%BC%20%C2%B7%20%EC%98%81%20%E2%86%92%20%ED%95%9C%EA%B5%AD%EC%96%B4-0f766e)
![Platform](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

<img src="docs/screenshots/01-main-result.png" alt="야문 Novel Translator 번역 결과 화면" width="100%">

</div>

---

## v2.7.9.1 — 번역 기록 관리 구조 개편

새 번역 DB를 사용하여 작업별 기록을 분리하고 원문 압축 스냅샷, 안전한 복구, 출력 파일 소유권, 작업별 재개 및 기록 정리를 개선했습니다. 기존 DB는 자동 이관하지 않고 보존합니다. 기존 중단 작업은 v2.7.9.0에서 계속할 수 있습니다. 자세한 내용은 [릴리스 안내](.github/release-notes/v2.7.9.1.md)를 참고하세요.

## v2.7.9.0 — 장편 번역 안정성 개선

실사용 PHASE8을 기준으로 용어·말투 분석, 편집 편의성, 문단 복구 및 이어 번역을 개선했습니다. 새 기본 말투 적용은 **모델에 맡김**이며 기존 설정은 유지합니다. 원문 잔존·문자 혼입·명시적 작가 주석 누락 후보는 가능한 경우 해당 부분만 복구하고 미해결 항목을 표시합니다. 모든 의미 누락이나 오역을 검출하는 것은 아닙니다. 자세한 내용은 [릴리스 안내](.github/release-notes/v2.7.9.0.md)를 참고하세요.

## 이 프로그램이 지키는 것

요즘 AI 번역은 막힘없이 매끄럽게 읽힙니다. 하지만 원문과 나란히 놓고 보면 다른 경우가 많습니다. **원문에 없는 수식이 덧붙고, 문장이 작가의 글과 다르게 각색되고, 때로는 원문에 없는 내용이 새로 만들어집니다.** 검열을 피하려고 단어를 가리거나 바꿔 보내는 방식은 뜻이 어긋날 위험을 더 키웁니다.

물론 그렇게 다듬어진 글은 읽기 편하고 부드럽게 느껴질 수 있고, 번역문만 자연스러우면 충분하다는 분도 많습니다. 다만 그 글은 **원문과 다릅니다.**

야문 Novel Translator는 작가가 쓴 그대로를 읽고 싶은 분을 위해, 이런 차이를 **최대한 줄이는 것**을 목표로 만들었습니다.

- **치장하지 않는다** — 원문에 없는 수식이나 미사여구를 붙이지 않고, 작가의 문체와 호흡을 그대로 옮깁니다.
- **각색하지 않는다** — 뜻과 수위를 바꾸지 않습니다. 거친 대사는 거칠게, 성인 장면은 원문의 수위 그대로 옮깁니다. 미성년자가 관련된 성적 내용만 번역에서 제외합니다.
- **없는 내용을 만들지 않고, 있는 내용을 빠뜨리지 않는다** — 모든 문단에 번호를 붙여 보내고, 같은 번호가 하나도 빠짐없이 그대로 돌아왔는지 검사합니다. 원문에 없는 생략 표기나 남은 한자 · 가나도 잡아냅니다.
- **원문을 바꿔 보내지 않는다** — 검열을 피하려고 단어를 가리거나 바꿔치기하거나 프롬프트로 속이지 않습니다. 원문은 원문 그대로 보냅니다. 그래서 온라인 AI에서는 거부되는 문단이 생길 수 있고, 이 때문에 **로컬 LLM을 주 엔진으로** 설계했습니다.

<img src="docs/screenshots/02-source-vs-translation.png" alt="원문과 번역문 문단 대응 비교" width="100%">

<sub>화면 예시 — 원문 문단 하나하나가 번역문 문단 하나하나와 그대로 대응합니다. 인명 · 지명 · 호칭은 확정 용어집대로, 사형↔사매 · 제자↔스승의 말투는 인물 말투표대로.</sub>

## 왜 로컬 LLM이 주인공인가

Gemini · GPT 같은 온라인 AI는 빠르고 똑똑하지만, 원문을 있는 그대로 보내면 서비스 정책에 걸리는 장면에서 번역을 거부하는 일이 잦습니다. 원문을 고쳐 보내지 않는 이 프로그램에서는 그만큼 원문으로 남는 문단이 생깁니다.

그래서 이 프로그램은 **내 PC에서 돌아가는 로컬 LLM([Ollama](https://ollama.com))을 주 엔진으로** 설계했습니다. Gemini · GPT는 속도가 필요할 때 거드는 보조 엔진입니다.

| | 로컬 LLM (주 엔진) | Gemini · GPT (보조) |
|---|---|---|
| 원문 그대로 보낼 때 | 모델에 따라 **거부 없이 끝까지** | 정책에 걸리는 장면은 거부되는 경우가 잦음 |
| 비용 | 없음 | 사용량만큼 요금 |
| 원고 | **PC 밖으로 나가지 않음** | 서비스 서버로 전송 |
| 하루 한도 · 서버 차단 | 없음 | 있음 |
| 속도 | 그래픽카드에 따라 다름 | 빠름 |

> **실측 예** — 거부가 많도록 일부러 고른 400KB 중국어 성인 소설: 67청크 중 **31청크가 Gemini에서 막혔지만**, 막힌 문단을 로컬 LLM이 이어받아 최종적으로 원문으로 남은 것은 **단 1문단**이었습니다.

**권장 모델: Gemma 4 26B 이상의 거부 해제(abliterated) 모델.** 응답 거부 성향을 줄인 모델이라 번역은 물론 인명 · 용어 추출, 인물 말투표, 한국어 소설 재정비까지 **거부 걱정 없이 끝까지 쓸 수 있습니다.** 개발 중 실제 번역과 재정비를 이 모델로 확인했으며 16GB 그래픽카드에서 동작합니다. 메모리가 부족하면 Gemma 4 12B도 쓸 수 있습니다.

> 거부된 문단은 원문 그대로 엔진 순서의 다음 엔진에 넘길 뿐, 단어 가리기 · 바꿔치기 · 가짜 대화 기록 같은 우회는 하지 않습니다. 어떤 모델이든 미성년자 관련 성적 내용은 번역에서 제외되며, 모델의 선택 · 사용과 라이선스 준수는 사용자의 책임입니다.

## 정확한 번역을 위한 장치

### 로컬 LLM이 문단을 빠뜨리지 못하게

Ollama에는 **보낸 문단 번호가 모두 들어간 형식(구조화 출력)으로만** 답하도록 지정합니다. 모델이 문단을 건너뛰거나 두 문단을 하나로 합치기 어렵게 만드는 장치입니다. 그래도 하나가 빠지면 나머지 번역은 살리고 **빠진 문단만** 다시 요청합니다. Gemma 계열에는 Google 권장 샘플링 값을 요청마다 적용합니다.

한 번에 보내는 문단은 **최대 30개**를 고르게 나눠 보냅니다(v2.7.5, 예전 20개). 요청 한 번마다 지침과 앞 문맥을 다시 읽는 시간이 들기 때문에, 짧은 대사가 많은 소설은 요청 횟수가 줄어든 만큼 빨라집니다 — 대사가 많은 곳에 잦은 21~30문단 청크가 이제 두 번이 아니라 한 번에 갑니다. 12문단이 넘는 요청은 번역이 한 줄씩 옆 문단 자리로 밀리지 않았는지 대사 따옴표 위치로 확인해 밀렸으면 나눠서 다시 받습니다. v2.7.52부터는 요청 크기와 엔진에 상관없이 **문단마다 번역 길이가 원문에 맞는지**, **같은 번역이 두 번 들어가지 않았는지**도 확인해, 문단을 건너뛰고 이웃 번역으로 채운 답을 잡아 다시 번역합니다(이어 번역 때는 이미 저장된 부분도 훑음). v2.7.53부터는 **대사 · 서술 단위**까지 대조합니다 — 원문 한 문단의 「대사」와 서술이 두 문단으로 나뉘어 뒤 번역이 한 칸씩 어긋난 답, 대사 뒤 서술 문장만 빠진 답, 확정 용어집 인물 이름이 이웃 원문과 맞는 답을 찾고, 청크가 끝난 뒤에는 걸린 문단만 한 문단씩 따로 다시 번역해 바로잡습니다(실제 장편 2,100청크 대조에서 정상 청크 오검출 0 · 다시 번역 약 0.2% 문단). v2.7.54부터는 **대사가 통째로 빠진 문단 · 한 마디로 줄어든 문단**도 찾고, 번역이 끝났다는 창이 뜨기 전에 **저장된 청크 전체를 한 번 더 훑어**(하단에 "최종 점검 중" 표시) 어긋난 문단을 한 문단씩 바로잡습니다 — 한 청크는 최대 두 번까지만 다시 번역해 되풀이가 없습니다. v2.7.6부터는 **장 제목이 빠진 자리**도 찾고, 긴 책에서 자주 나오는데 **말투표에서 빠진 인물**을 찾아 말투를 보태 인물 사이 말투가 장면마다 바뀌지 않게 합니다. v2.7.6.1부터는 장면에 나오는 인물의 말투만 골라 전달하고, 같은 장면에서 혼자 다른 말투로 튄 대사는 그 문단만 다시 번역합니다. v2.7.7.0부터 인물 말투 탭의 **말투 적용은 말투표대로(권장) / 모델에 맡김** 두 가지입니다 — 말투표대로는 모델이 같은 말투 실수를 몇 번 이어 해도 고침을 멈추지 않고, 말투표를 만들 때 책의 여러 곳에서 판정이 갈린 쌍은 **문맥대로**(말투는 장면대로 · 호칭만 고정)로 두어 잘못 뽑힌 말투가 책 전체에 굳지 않게 합니다(호칭은 언제나 고정). 21~30문단에서 밀림이 나오면 그 파일은 묶음 상한을 20까지 저절로 낮췄다가 오류 없이 이어지면 다시 30으로 올리고, 20문단에서도 문단 위치 오류가 잦은 모델은 그 파일만 12문단씩 보냅니다.

<img src="docs/screenshots/05-engine-settings-local-llm.png" alt="API 설정 화면 — 로컬 LLM을 주 엔진으로 지정" width="100%">

<sub>로컬 LLM을 1순위로, Gemini · OpenAI는 필요할 때만. 용어 · 말투 분석과 재정비 윤문 엔진도 따로 고를 수 있습니다.</sub>

### 이름은 끝까지 같게, 말투는 흔들리지 않게

<table>
<tr>
<td width="50%"><img src="docs/screenshots/03-glossary.png" alt="확정 용어집 화면"></td>
<td width="50%"><img src="docs/screenshots/04-speech-levels.png" alt="인물 말투표 화면"></td>
</tr>
<tr>
<td><sub><b>확정 용어집</b> — 번역을 시작할 때 인명 · 지명 · 문파 이름을 자동으로 뽑아 고정합니다. 책마다 쌓이는 <b>공용 용어집</b>은 다음 책에도 그대로 쓰입니다. 번역 뒤 한국어 표기만 고치면 다시 번역하지 않고 저장된 번역의 이름과 조사만 바꾸며, "하늘색"처럼 이름으로 시작하는 다른 낱말은 건드리지 않습니다.</sub></td>
<td><sub><b>인물 말투표</b> — 중국어 · 영어에는 존댓말 문법이 없어 청크마다 말투가 흔들립니다. 누가 누구에게 반말 · 해요체 · 합쇼체 · 하게체를 쓰는지 한 번 정해 책 전체에 적용합니다. 만드는 동안 엔진과 경과 시간이 표시되고, 기다리기 싫으면 건너뛰고 바로 번역할 수 있습니다. 1인칭 소설은 화자가 아들인지 딸인지에 따라 姐를 누나 · 언니로, 哥를 형 · 오빠로 맞춰 옮깁니다. v2.7.4부터는 <b>호칭 칸</b>(육침성 → 소견설: 누나)으로 3인칭 소설도 같은 인물의 호칭이 중간에 누나 ↔ 언니로 바뀌지 않게 고정합니다.</sub></td>
</tr>
</table>

### 어떤 소설인지 먼저 알고 번역 (v2.7.4)

- **작품 개요(간략 요약)** — 말투표를 만들 때 엔진이 원문 앞부분과 책 앞 70% 곳곳을 읽고, 어떤 소설인지(장르 · 시대와 배경 · 주요 인물과 관계, 마지막 문단에 분위기와 문체 — 코믹 · 서정 · 공포 · 비극처럼 색깔이 뚜렷한 책이면 그런 소설이라고 분명히)를 800~1,300자로 적습니다. **결말은 넣지 않습니다**(책의 마지막 30%는 읽지도 않음). 작품 메모 탭에서 보고 고칠 수 있고, 번역 요청마다 참고로 함께 가며, 결과 파일 맨 위에 `[간략 요약]`으로 들어가고(문장마다 줄바꿈), 그 아래에 원문의 크기 · 글자 수, 번역이 끝나면 결과 파일의 크기 · 총 글자 수 · 단어 수가 붙습니다. 고급 설정에서 끌 수 있고, 고쳐도 · 꺼도 다시 번역하지 않습니다.
- **누나 · 언니가 흔들리지 않게** — 개요와 함께 주요 인물의 성별을 받아, 말투표 **호칭** 칸의 누나/언니 · 형/오빠를 화자 성별에 맞추고 책 전체에서 바꾸지 말라고 함께 보냅니다. 개요가 없어도 남동생 · 오빠 · 할머니 같은 가족 호칭 화자나 "자매 · 형제" 관계로 바로잡습니다.
- **글자 모양만 다른 같은 이름** — 간체 · 번체(陆沉星 · 陸沉星), 이체자(錢枙 · 錢梔), 일본식 글자(銭 · 錢), 숨은 보이지 않는 문자만 다른 이름은 같은 인물로 보고 겹침 창에 넣지 않으며, 번체 문단도 간체 용어집 항목을 받습니다.
- **집안 · 호칭은 한국식으로** — `權家`(권씨 집안)가 사람 이름 `權嘉`(권가)와 겹치면 겹침 창이 **권씨 집안**을 미리 채워 둡니다. 家 · 氏 · 府 · 集團 · 總 · 董 · 少爺 · 四少 · 小姐 · 夫人 · 老爺 · 先生 · 老闆 · 教授 · 公子 · 姑娘 · 將軍 등 대표 형식을 모두 다루고, 寒家 · 韓家처럼 한국어로 같아지면 **한(韓)씨 집안**처럼 한자를 붙입니다.
- **중국에만 있는 것은 중국식으로** — 위챗 · 바이두 · 더우인 · 훠궈 · 가오카오. 한국 것으로 억지로 바꾸지 않습니다.
- **작품 제목 · 회차는 한글(원문), 작가는 원문** — `육침성전(陆沉星传)` · `제1장 귀환(第一章 归来)`(v2.7.7.0) · `작가: 陆沉`. 본문은 한글만이고, 원문은 결과 파일에만 붙어 이어 번역 때도 미번역으로 잡히지 않으며 재정비도 그 줄은 그대로 둡니다.

### 끊겨도, 거부돼도, 이어서

- **거부 대응 사다리** — 거부 · 차단이 나면 이전 문맥을 빼고 한 번 더, 그래도 막히면 문단 단위로 좁혀 **엔진 순서의 다음 엔진**이 이어받습니다. 성공한 문단은 절대 버리지 않습니다.
- **번역 기억** — 조금씩 저장하며 번역하므로 중간에 멈추거나 PC가 꺼져도 번역한 곳부터 이어집니다. 파일 이름을 바꿔도 내용이 같으면 이미 번역한 부분은 다시 요청하지 않습니다. 몇 번을 껐다 켜도 한 번에 번역한 것과 같은 결과가 나오고, 지난번에 막혔던 곳에서 다시 멈추지 않고 끝까지 이어 갑니다.
- **원문 언어는 알아서** — 파일을 열면 글자를 보고 중국어 · 일본어 · 영어를 맞춥니다. BOM이 붙은 큰 TXT(클린리더로 바꾼 EPUB 등)도 같습니다. 원문 언어 · 번역 방식 · 인코딩 칸은 클릭으로만 바뀌어(휠로는 안 바뀜) 스크롤하다 모르게 바뀌는 일이 없습니다.
- **남은 곳은 정확히 다시** — 원문으로 남은 문장은 그 문장만, 한국어 낱말에 붙어 남은 한자 한 글자(`철钳처럼`)와 번역문에 끼어든 뜻 없는 영어 조각(`ber`)도 찾아 다시 번역합니다. 중국어 · 일본어 소설 속 영어 대사처럼 원래 영어인 문장, `무림(武林)`처럼 괄호에 일부러 적은 한자는 미번역으로 오해하지 않아 같은 문단을 끝없이 다시 보내지 않습니다. 그래도 남은 곳은 문단 번호 · 앞뒤 글과 함께 미완료 목록에 적어 바로 찾을 수 있습니다.
- **번역 기록 정리** — 고급 설정의 **[번역 기록 정리]** 한 번으로, 다시 켤 때 "이전 작업을 열까요?"에 나오는 책(이어서 번역할 책)만 남기고 다 번역한 책 · 중단한 책의 기록을 지워 크기를 줄입니다. **DB만 정리하고 번역된 TXT는 지우지 않습니다**(v2.7.51). 앱을 닫을 때 90일 넘게 손대지 않은 기록이 저절로 정리되는 것도 그대로입니다.
- **번역 기록이 커져도 바로 열림** — 번역 기록(`data\translations.db`)이 수백 MB로 쌓여도 소설을 여는 시간이 늘지 않습니다. 예전에는 켜고 처음 여는 소설마다 기록 전체를 검사하느라 10초 넘게 걸리기도 했습니다. 기록이 디스크 고장 등으로 손상되면 원래 파일을 보존한 채 읽을 수 있는 기록을 새 기록으로 자동으로 옮기고, 일주일에 한 번 백그라운드에서 정밀 검사합니다(v2.7.0).
- **결과에 문단 번호가 남지 않음** — 모델이 문단 번호를 `P017860:`처럼 틀린 모양으로 써도 번역문에서 지웁니다. 이전 버전으로 번역해 둔 책도 다시 번역하지 않고 다음 저장 때 깨끗해집니다(v2.6.11).
- **원본 보호** — 원본 파일은 고치지 않습니다. 결과는 `파일이름.ko.txt`, 덜 끝났으면 `파일이름.ko.partial.txt` (원문으로 남은 부분까지 빠짐없이 포함). PDF · EPUB으로 연 책도 같습니다. 출력 폴더에 이름이 같은 **다른 책**의 결과가 있으면 덮어쓰지 않고 `.bak`으로 남긴 뒤 저장합니다.
- **한국 소설다운 문장부호** — 결과 파일의 중국 · 일본식 부호(。，「」)를 한국식으로 바꿉니다. 일본어 · 중국어 대사를 흐리는 줄표가 그대로 옮겨진 `"사실은――"`는 `"사실은……"`로, 일본 웹소설의 `・・・`는 `……`로 정리하고, 문장 중간의 줄표와 장면 구분 줄은 그대로 둡니다. 영어 소설에서 그대로 옮겨진 쉼표도 한국식으로 — `"예," 그가 말했다.` → `"예." 그가 말했다.`, `마침내 자유다, 그는 생각했다.` → `마침내 자유다. 그는 생각했다.` (연결 쉼표 · 나열은 그대로, v2.7.1). 번역 요청은 바꾸지 않아 다시 번역하지 않아도 되고, 번역하던 책은 앞부분까지 다음 저장 때 함께 정리됩니다.
- **보이지 않는 표식도 그대로** — 전자책 사이트가 저작권 · 배포처 표시로 원문에 숨겨 둔 제로폭 문자는 번역 요청에 넣지 않고(모델이 옮기다 깨뜨리므로), 결과 파일의 같은 문단에 원래 순서대로 다시 넣습니다. 중지해 저장한 결과와 재정비 결과도 같습니다.
- **폴더 통째로** — 폴더 안의 TXT · PDF · EPUB을 순서대로 끝까지, 하위 폴더 구조 그대로. 파일마다 미번역 부분을 자동으로 다시 번역하고, 그래도 남은 것만 마지막에 모아 알려 줍니다.
- **폴더에서도 이름 · 말투 그대로** — 폴더 번역도 파일마다 확정 용어집과 인물 말투표를 자동으로 만듭니다. 서로 다른 작품이면 작품마다 따로 만들어 이름이 섞이지 않고, 한 작품의 연속 파일이면 함께 쓰며 새로 나온 이름 · 인물만 더합니다. 중간에 멈추고 파일을 바꾸거나 추가해도, 번역하던 파일은 그때 쓴 용어집 그대로 이어 가 다시 번역하지 않습니다.
- **밤새 맡겨도 잠들지 않음** — 파일 하나든 폴더든 용어·말투 분석부터 번역 · 재정비 · 다음 파일까지 작업이 모두 끝날 때까지 PC가 절전에 들어가지 않습니다(모니터 끄기는 그대로, v2.6.9에서 재정비 뒤 PC가 잠들어 멈추던 문제 수정).
- **밤새 맡겨도 확인 창에서 멈추지 않음** — 원문 언어 · 깨진 글자 · 결과 폴더 · 이전 번역 이어 쓰기처럼 사람이 답해야 하는 질문은 [번역 시작] · [처음부터 다시]를 누른 그 자리에서, 용어 · 작품 개요 · 말투표 분석을 시작하기 **전에** 묻습니다. 분석이 끝나 번역이 시작될 때는 아무것도 다시 묻지 않습니다(v2.7.41). 한글 이름 겹침 창은 3분 뒤 그대로 진행합니다.
- **다시 켜면 하던 작업을 열어 줌** — 번역 · 재정비를 끝내지 못한 채 창을 닫았거나 PC가 꺼졌다면, 다음에 켤 때 **"이전 작업 이어 하기 · 열까요?"** 를 묻습니다. 파일 하나 · 폴더 · 끌어다 놓은 여러 파일 · 재정비 TXT 모두 되고, [열기]를 누르면 그때 목록(제외한 파일 포함) · 파일 관계 · 하위 폴더 · 원문 언어 · **재정비 자동 시작** 설정까지 그대로 맞춰 열립니다. 이어서 하려면 [번역 시작 / 계속] · [재정비 시작]만 누르면 됩니다. 끝까지 마친 뒤 닫았으면 묻지 않고, 그사이 파일을 지웠거나 옮겼으면 남은 것만 열거나(하던 파일이 없으면 다음 파일부터) 열 것이 없을 때는 묻지 않습니다.
- **설정을 바꿔도 이어서** — 중지한 뒤 용어집 · 작품 메모 · 번역 방식을 바꾸거나 새 버전으로 바꿔도, 이미 번역한 부분을 버리기 전에 무엇이 바뀌었는지 보여 주고 **이어서 번역할지 먼저 묻습니다.** 수천 청크짜리 책도 이어 번역 준비가 1~2초면 끝납니다.
- **멈추면 바로 멈춘다** — [번역 중지]를 누르면 로컬 LLM이 쓰던 답도 그 자리에서 끊겨, 그래픽카드가 쓸모없는 생성을 계속하지 않고 다음 작업이 기다리지 않습니다. [일시정지]는 받던 답까지 저장한 뒤 멈춥니다.
- **밤새 돌리고 끝나면 PC 끄기** — 작업 중에는 PC가 절전으로 들어가지 않고(번역 · 재정비 모두), 고급 설정에서 켜 두면 끝까지 끝났을 때 **"60초 후 PC를 종료할까요?"** 를 묻습니다. [예]가 기본이고 답이 없으면 결과를 저장하고 프로그램을 닫은 뒤 PC를 끕니다. [아니오]를 누르면 끄지 않으며, 중지하거나 오류로 멈춘 작업에서는 묻지 않습니다. 처음에는 꺼져 있고 켜 두면 끌 때까지 기억합니다.
- **번역이 끝나면 재정비까지 자동으로** — 번역 화면 아래 API 상태 줄의 **[끝나면 재정비 자동 시작]**을 켜 두면(고급 설정에도 같은 항목), 번역이 끝나자마자 한국어 소설 재정비가 확인 창 없이 저절로 시작합니다. 폴더 연속 번역은 **파일마다 번역 → 재정비 → 다음 파일**로 이어지고, PC 종료 확인은 마지막 재정비 결과를 저장한 뒤에 뜹니다. 번역 중에도 켜고 끌 수 있습니다.
- **한 번에 하나만 실행** — 번역 중에 또 실행하면 새 창 대신 실행 중인 창을 앞으로 가져옵니다. 두 창이 같은 번역 기록과 설정을 서로 덮어쓰지 않도록, 실행 파일 이름을 바꾸거나 폴더째 복사해 실행해도 막힙니다.

### PDF · EPUB도 그대로

- **글자만 꺼내 TXT처럼** — PDF · EPUB을 열면 본문 글자만 꺼내 원문 창에 넣고, 그다음은 TXT와 똑같이 번역합니다. 용어집 · 말투표 · 이어 번역도 같습니다.
- **빠르게 열기** — 긴 PDF는 CPU 코어 여러 개가 쪽을 나눠 글자를 꺼내고, 한 번 꺼낸 글은 보관해 같은 PDF를 다시 열면 바로 열립니다.
- **PDF 정리** — 쪽마다 반복되는 머리글 · 꼬리글과 쪽 번호를 지우고, 쪽 너비 때문에 끊긴 줄을 문단으로 다시 잇습니다. 장 제목은 한 줄로 둡니다. 글자 정보가 없는 스캔 PDF는 **문자 인식(OCR)이 필요한 PDF**라고 알려 줍니다.
- **EPUB** — 책의 읽는 순서대로 문단 · 장 제목을 꺼내고, 일본어 루비(후리가나)는 빼고 본문만 남깁니다. 복제 방지(DRM)가 걸린 전자책은 열지 않습니다.
- **저장** — 자동 저장은 언제나 `.ko.txt`. 원하면 [결과 저장]에서 한글 글꼴로 새로 짠 **읽기용 PDF**(문단 간격 · 장 제목 · 쪽 번호)나 **읽기용 EPUB**(장별 목차)으로도 저장합니다. 원본의 모양을 따라 하지는 않습니다.

### 한국어 소설 재정비

<img src="docs/screenshots/06-korean-refinement.png" alt="한국어 소설 재정비 진행 화면 — 진행 정보와 작업 기록" width="70%">

이미 번역된 한국어 TXT의 직역투 · 어순 · 조사 · 대사 흐름을 **로컬 LLM이 자연스러운 소설 문장으로** 다듬습니다. 줄거리 · 인물 관계 · 사건은 바꾸지 않으며, 끝나면 실제로 바뀐 문단 · 그대로 둔 문단 · 총 소요 시간을 보고합니다.

- **번역할 때의 말투표를 그대로** — 이 앱으로 번역한 TXT는 번역에 실제로 쓴 인물 말투표와 확정 이름 · 용어를 기준표로 삼아, 다듬는 중에 존댓말 · 반말이나 이름이 흔들리지 않게 합니다. 다른 TXT는 번역할 때처럼 책 전체의 이름과 대사로 인물 말투표를 만들며, 어느 쪽을 쓰는지와 그 표를 창 · 작업 기록 · 검토 기록에서 확인할 수 있습니다.
- **바뀌면 안 되는 것을 지킨다** — 분량, 대사의 존댓말 · 반말, 확정 이름에 변화가 의심되면 한 번 더 비교해 확인하고, 문제가 있거나 **확인하지 못했으면 원문을 그대로 둡니다.** 확인되지 않은 윤문은 결과에 넣지 않습니다. 남은 한자 · 가나는 한국어로 옮깁니다.
- **문단마다 내용 확인** — 다듬은 문단이 원문과 **상관없는 내용**이 되었거나, **앞뒤 문단을 베껴** 왔거나, **원문에 없던 문장**이 붙었거나, **숫자가 바뀐** 경우는 그 문단만 원문을 그대로 둡니다(요청을 더 보내지 않음). **문장이 빠졌거나 이름이 바뀐 것 같은** 문단은 묶음마다 한 번의 짧은 확인으로 비교해, 뜻이 같으면 다듬은 문장을 쓰고 아니면 원문을 둡니다. 문장을 합치고 · 나누고 · 순서를 바꾸고 · 군더더기를 줄이는 정상적인 다듬기는 그대로 쓰므로 다듬는 양은 줄지 않습니다(v2.7.2).
- **못 다듬은 문단만 다시** — 끝난 뒤 원문으로 둔 문단은 같은 TXT로 다시 시작하면 그 문단만 다시 시도합니다.
- **한 줄 밀림 감지** — 짧은 대사가 많은 곳에서 로컬 LLM이 문단 번호는 지키면서 다듬은 문장을 한 칸씩 이웃 자리에 넣으면, 대사 시작 따옴표와 문장 내용(자기 원문보다 이웃 원문을 더 닮았는지)으로 잡아 그 답은 쓰지 않고 나눠서 다시 다듬습니다. 제대로 다듬은 답에는 요청이 늘지 않습니다.
- **멈추고 이어서** — [안전 중지]는 번역 중지처럼 진행 중인 요청을 바로 끊고(로컬 LLM 생성도 멈춤), 다듬은 문단은 저장해 둡니다. 같은 TXT로 다시 시작하면 다듬은 문단은 건너뛰고 이어서 진행하며, 중지한 뒤 TXT에서 오타를 고치거나 문장을 더해도 **그대로인 문단은 이어 쓰고 바뀐 문단만** 다시 다듬습니다. 윤문 모델을 바꿨다면 처음부터 할지 먼저 묻습니다. 같은 TXT로 [재정비 시작]을 누르면 **[이어서] · [처음부터 다시] · [취소]** 를 물어, 이전 진행을 버리고 처음부터 다시 다듬을 수도 있습니다(기본은 이어서 · 기존 결과는 이름을 바꿔 보관, v2.7.3).
- **진행 상황이 한눈에** — 몇 번째 묶음인지 · 재요청과 연속성 확인 횟수, 실제로 바뀐 문단 · 그대로인 문단 · 원문으로 둔 문단, 최근 · 평균 응답 시간과 **예상 완료 시각**을 보여 줍니다. 남은 시간은 남은 문단 수가 아니라 **남은 글자 수**로 셈해, 짧은 대사가 많은 앞부분 뒤에도 예상이 제자리에 머물지 않습니다(v2.7.2). **[실시간 결과]** 탭에는 다듬은 문장이 바로 쌓이고(다듬기 전 문장과 나란히 비교 가능), **[작업 기록]** 탭에는 묶음마다의 결과와 재요청 · 원문 보존이 시간과 함께 남습니다. 화면에는 최근 500개만, 전체 기록은 결과 옆 `.log.txt`에 남습니다.
- **번역 결과와 같은 문장부호** — 재정비 결과도 번역 화면의 [문장부호] · [따옴표] 설정을 따라 모델이 쓴 “ ” · 。 같은 부호를 정리하고, 문단 앞 들여쓰기를 지킵니다. 재정비가 더해 준 물음표 · 말줄임 같은 부호는 그대로 남습니다.
- **30MB까지, 오래 걸리면 먼저 알림** — 30MB 미만 TXT를 다듬을 수 있고, 윤문 요청이 많은 큰 소설은 시작하기 전에 요청 횟수와 대략 걸리는 시간을 알려 줍니다.
- **끝나면 클린리더로** — 재정비가 끝나면 [클린리더로 열기]로 다듬은 결과를 [야문 클린리더](https://github.com/Yamoon-jjang/Yamoon-CleanReader)에서 바로 엽니다.

<sub>스크린샷은 기능을 보여 주기 위한 화면 예시입니다.</sub>

## 주요 기능 한눈에

- 중국어 · 일본어 · 영어 → 한국어, TXT · PDF · EPUB을 열거나 글을 붙여넣으면 원문 언어 자동 인식
- TXT 인코딩 자동 판별(UTF-8 · GB18030 · Big5 · Shift-JIS · EUC-JP · Windows-1252), 다른 프로그램에서 잘못 저장되어 **이미 글자가 깨진 원문**은 열 때 알려 엉터리 번역 · 가짜 용어집을 미리 막음
- 엔진 1~3개를 원하는 순서로 (로컬 LLM · Gemini · OpenAI), Gemini 키는 최대 10개까지 순서대로 돌려 쓰기
- 문단 번호 검증, 생략 · 순화 흔적 감지, 남은 한자 · 가나 감지, 미완료 구간 재시도
- 확정 용어집 자동 추출 · 공용 용어집 · 인물 말투표 · 작품 메모 · 번역 지침 (용어가 수백 개인 긴 책은 요청마다 그 원문에 나오는 용어만 보내 가볍게)
- 공용 용어집은 항목마다 **마지막으로 쓴 날**을 기록해, 가득 차면 [오래 안 쓴 항목 고르기]로 오래 쓰지 않은 항목부터 정리
- 서로 다른 인물이 같은 한글 이름으로 추출되면(Susan · Suzanne → 둘 다 "스잔") 번역 전에 알려 고치게 하고(집안 · 호칭은 "권씨 집안"처럼 추천 표기를 미리 채움), 고친 이름은 인물 말투표에도 그대로 반영 — 간체 · 번체 · 이체자만 다른 같은 이름은 묻지 않음
- 작품 개요(결말 제외 간략 요약) · 인물 성별로 누나/언니 · 형/오빠 고정, 결과 맨 위 간략 요약, 작품 제목 · 회차 한글(원문) 병기
- 이름이 아닌 일반 낱말 · 호칭(sister · bro · dear, 宝贝 · 娘子 · あなた, 公司 등)과 한자가 남은 표기는 추출에서 아예 빼고, 예전에 들어간 것도 추출 때 정리 — 직접 넣은 항목은 그대로
- 모델 고르기 · 양자화 · VRAM · 컨텍스트 설정부터 용어집 · 말투표 · 재정비 요령까지 담은 **자세한 사용 설명서**(프로그램의 [사용 설명서] 버튼)
- 번역 결과 실시간 보기(폴더 번역 중에도 번역 중인 파일의 원문 · 결과를 오가며 보기), 줄마다 잘린 옛 TXT · BOM 없는 UTF-16도 읽기, 붙여넣은 글 바로 번역, 출력 폴더 지정, 창 위치 · 크기 기억, 최근 연 파일 20개(번역 진행 정도 표시), 이어 번역해도 정확한 남은 예상 시간
- 원문 글자 수는 **줄바꿈 · 보이지 않는 문자를 뺀 실제 글자 수**(Windows 줄바꿈도 한 번만), 수백만 자 소설에서 번역 방식을 바꿔도 문단을 다시 나누지 않아 바로 반영
- 번역 기록 정리 버튼(이어서 번역할 책만 남김 · DB만 정리, 번역된 TXT는 그대로) · 자동 정리(90일 넘게 손대지 않은 작업만, 진행 중인 책은 그대로), 기록이 커져도 여는 속도 그대로 · 손상 시 자동 복구, 마우스를 올리면 나오는 안내 문구는 읽기 좋은 폭으로 줄바꿈
- 사용량 · 예상 비용 표시, 한국어 소설 재정비, [야문 클린리더](https://github.com/Yamoon-jjang/Yamoon-CleanReader)로 바로 열어 문단 정리 · 읽기

## 내려받기와 실행

1. **[Releases](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest)** 에서 최신 `Yamoon-Novel-Translator-…-Windows-Portable.zip`을 받습니다.
2. zip 파일을 오른쪽 클릭 → 속성 → **차단 해제**에 체크한 뒤 원하는 폴더에 풉니다. (설치 과정은 없습니다)
3. `NovelTranslator.exe`를 실행합니다. Windows가 "PC 보호" 창을 띄우면 **추가 정보 → 실행**을 누릅니다. 코드 서명을 하지 않은 개인 제작 프로그램이라 나오는 안내입니다.
4. **[Ollama](https://ollama.com)** 를 설치하고 모델을 받은 뒤, 오른쪽 위 **API 설정**에서 로컬 LLM을 1순위로 둡니다. Ollama를 켜 두면 등록된 모델 목록을 자동으로 불러옵니다. 설치부터 모델 등록까지는 `사용설명서.html` **11장**에 단계별로 있습니다.

- 지원: Windows 10 / 11 (64비트) · 로컬 LLM은 그래픽카드 메모리 16GB 권장
- Gemini · OpenAI를 쓸 경우 이용료와 약관은 각 서비스를 따릅니다.

## 소스에서 빌드하기

Windows에서 Python 3.12로 빌드합니다.

```bat
cd app
python -m pip install -r requirements-build.txt -c constraints-build.txt
build_windows.bat
```

`constraints-build.txt`는 마지막으로 시험한 빌드의 부품 버전을 고정해, 새 부품이 나와도 프로그램이 저절로 바뀌지 않게 합니다.
`build_windows.bat`은 자동 테스트(1,400여 개)와 점검을 모두 통과해야 `app\dist\NovelTranslator\`에 실행 파일을 만듭니다.
프로그램 버전은 `app/novel_translator/__init__.py` 한 곳에 쓰고, `version_info.txt`가 같은지 테스트가 확인합니다.
GitHub Actions(`.github/workflows/build.yml`)도 같은 과정으로 빌드하며, 새 버전이 main에서 모든 점검을 통과하면 Releases에 배포본을 자동으로 올립니다.

---

<a id="english"></a>

## English

**Yamoon Novel Translator** is a Windows desktop app that translates **Chinese, Japanese and English novels and documents (TXT, PDF, EPUB) into Korean**. It is built around a **local LLM via [Ollama](https://ollama.com)** as the main engine, with Google Gemini and OpenAI as optional secondary engines.

Its goal is faithful translation: no embellishment, no rewriting, no omissions. The source text is always sent as-is — never masked or altered to get past content filters — which is why a local model is the primary engine.

- **No missing paragraphs** — every paragraph is numbered and checked on return, and each translation's length is checked against its own source line and for repeats, so an answer that skipped a line and filled the rest with its neighbours is translated again; Ollama is asked for structured output, and any missing paragraph is re-requested on its own; up to 30 paragraphs go in one local request (lowered toward 20 by itself for a file where paragraphs get misplaced, then raised again)
- **Unattended runs** — every question that needs you is asked before the automatic glossary / overview / speech-table analysis, so a run started at bedtime never stops at a window
- **Consistent names** — glossary of names, places and terms is extracted automatically and shared across books; folder runs build one per file too (per book for separate novels, one shared and only extended for the volumes of one novel), and a stopped file always resumes with the glossary it was started with
- **Consistent Korean speech levels** — a character speech-level table (honorific / casual, etc.) is applied across the whole book, with a fixed form of address per pair (누나 / 언니 follows the speaker's gender) since v2.7.4
- **Book overview** — a short spoiler-free introduction of the novel (genre, setting, main characters) is made before translating, sent as reference with every request and put at the top of the result, one sentence a line; a marked tone (comic, lyrical, horror, tragic …) is named when the book has one; can be turned off
- **Refusal fallback** — refused paragraphs move to the next engine in your chosen order; successful paragraphs are never discarded
- **Resumable** — translation memory lets you stop and continue (if you change the glossary or other job settings in between, the app shows what changed and asks before re-translating anything already done); untranslated parts are retried automatically (also for every file in a folder run), and only what is still left is reported; source files are never modified
- **PDF / EPUB** — text extraction with header, footer and page-number cleanup and ruby (furigana) removal; export to reader-friendly PDF or EPUB
- **Korean refinement** — polishes already-translated Korean text into natural prose with a local LLM, keeping plot, names and speech levels intact; a passage whose suspected change could not be checked keeps the original and can be retried later
- **Stop means stop** — stopping a job also closes the running local LLM request, so Ollama stops generating right away
- **Safe name changes** — changing only the Korean spelling of a name updates the stored translation without re-translating, and leaves words that merely start with the name untouched
- **Record cleanup** — one button in the advanced settings trims the translation record (DB) to the work you will go on with; translated TXT files are never deleted
- **Hidden marks kept** — invisible zero-width marks (copyright / distributor marks) are never sent to a model and are written back into the same paragraph of every result, partial results and refinement included
- Sexual content involving minors is always excluded from translation

Download the portable zip from [Releases](https://github.com/Yamoon-jjang/Yamoon-Novel-Translator/releases/latest). Requires Windows 10/11 (64-bit); 16 GB of VRAM is recommended for the local LLM. The interface and manual are in Korean.

---

## 라이선스 · 이용 안내 / License & Terms of use

[MIT License](LICENSE) — 누구나 무료로 사용 · 수정 · 재배포할 수 있으며, 저작권 표시는 유지해야 합니다.
배포본에 포함된 Qt(PySide6, LGPL-3.0), pypdf(BSD-3-Clause) 등 외부 구성 요소의 라이선스는 [THIRD_PARTY_NOTICES.txt](app/THIRD_PARTY_NOTICES.txt)에 있습니다.

- 이 프로그램은 번역 **도구**입니다. 번역할 작품의 저작권과, 번역 결과를 공유 · 배포하는 데 따르는 책임은 사용자에게 있습니다.
- 이 프로그램은 있는 그대로 제공되며, 사용으로 생긴 문제에 대해 제작자는 책임지지 않습니다. 중요한 파일은 미리 백업해 두세요.

**English** — Released under the [MIT License](LICENSE): free to use, modify and redistribute, provided the copyright notice is kept.
Licenses of the external components included in the release, such as Qt (PySide6, LGPL-3.0) and pypdf (BSD-3-Clause), are listed in [THIRD_PARTY_NOTICES.txt](app/THIRD_PARTY_NOTICES.txt).

- This program is a translation **tool**. You are responsible for the copyright of the works you translate and for sharing or distributing the translated results.
- Provided "as is", without warranty of any kind; the author is not liable for any problems arising from its use. Back up important files beforehand.

<div align="center"><sub>제작 · 야문 짱 &amp; Claude (협동작)</sub></div>
