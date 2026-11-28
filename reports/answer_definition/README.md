# AI 답변 속 정의형 문장 분석 — #33 추가 기준 탐색 (2026-11-28, 1차 표본)

목적: 고인용 콘텐츠 #33(정의문)·#36(인용 문장)에 추가할 기준을, LG 페이지가 아니라 **실제 AI 답변**에서 찾는다.
기존 `pool_ts.json` 은 현 룰로 뽑은 후보라 새 기준 탐색에는 순환논증이 된다(11-28 인수인계).

## 데이터

플러스제로 공유 폴더 LGE_GEO_labeling (9/7~9/13 주).

| 사용 | 파일 | 범위 |
| :-- | :-- | :-- |
| 답변 본문 | `US_WM_Responses_20260907_20260913.csv` (41MB 판) | 앞 약 1MB만 — 답변 326건, 프롬프트 12개 (전체의 약 2.5%) |
| 근거 문장 | `DE_WM_Responses_…csv` (33MB 판, lv2 = 하드웨어 기능/성능) | 앞 약 1MB만 — evidence 84건 |
| 참고만 | BR·ES WM 전체, UK·DE WM 일부 | lv2 = 가격 정보뿐이라 정의문 분석에서 제외 |

**한계**: Drive 커넥터는 10MB 넘는 파일을 내려받지 못하고, 약 50MB 넘는 파일은 텍스트 읽기도 빈 값이다.
US·UK REF(약 420MB) 등 대부분의 원본 답변은 아직 못 봤다. 아래는 US 세탁기 위주 1차 표본의 경향이다.

## 결과 — LG 기능을 언급한 답변 문장 1,212건 (그중 lg.com 인용 138건)

| 문형 | 건수 | lg.com 인용 | 비고 |
| :-- | --: | --: | :-- |
| A 라벨형 `**X:** 설명` | 199 | 11 | 대부분 "Key Features:" 같은 묶음 라벨. 정의 아님 |
| B 대시형 `**기능명** — 하는 일` | 27 | **17** | lg.com 인용 비율이 가장 높음(63%) |
| D 작동원리형 `X uses Y (to Z)` | 159 | 25 | "the Styler uses a low-temperature heat pump to dry delicate items" |
| E 계사형 `X is a/an …` | 49 | 11 | **대부분 "~ is the best choice" 추천 문장** — 정의 아님 |
| F 효과형 `X reduces/cuts …` | 143 | 13 | "TurboWash (which cuts down cycle times)" |
| H 출처 귀속 `LG says/states …` | 3 | 3 | 전부 lg.com 인용 |

### 관찰

1. **AI가 LG 기능을 "정의"할 때 쓰는 문형은 `X is a…`가 아니라 `기능명 + 작동 원리 + 효과`다.**
   lg.com을 인용한 기능 설명 문장은 "**AI Sensing** — automatically adjusts wash settings based on the load",
   "Uses **Dual TrueSteam®** … to refresh, deodorize, and help reduce wrinkles" 처럼 기능명 뒤에 하는 일을 바로 붙인다.
2. **계사형(`is a`)은 답변에서 정의보다 추천 문장에 압도적으로 많이 쓰인다.** 정의로 쓰인 경우는
   "an LG Styler is a **garment refresher**, not a replacement for a washer" 처럼 **범주 + 대조**가 붙은 형태였다.
3. **약어 확장 `AI DD (Artificial Intelligence Direct Drive)`** 은 답변에서도 그대로 재현된다(기존 #33 패턴에 있음).
4. lg.com에서 가져온 문장은 수치(10-year motor warranty, under 30 minutes 등)를 동반하는 비율이 높다(138건 중 66건).

## #33 기준 후보 (미반영 — 사용자 결정 필요)

| 후보 | 내용 | 기존 기준과의 관계 |
| :-- | :-- | :-- |
| ① 기능 정의형 | `[이름 붙은 LG 기능] + [작동 원리 또는 하는 일]` 한 문장 → 정의 y | 일반 페이지는 11-09 확장("이름 붙은 기술의 작동 설명 = 인용·정의 y")과 같음. **트러블슈팅 `GUIDELINE_TS.md` 10-20 보정의 "기능이 하는 일·혜택 서술 = n"과 충돌** |
| ② 대시·콜론 라벨 정의 | `기능명 — 설명` / `기능명: 설명` 이 한 덩어리(헤드라인 + 설명)로 있을 때 정의 후보로 정규식에 추가 | 현재 15패턴에 없음. 모델 본문 탐색(40문장)으로만 잡힘 |
| ③ 범주 + 대조 정의 | `X is a [범주], not [오해되는 범주]` | 계사형 중 정의로 쓰인 유일한 형태. 기존 `is a type of` 보다 넓음 |
| ✕ 계사형 강화 | 채택 안 함 | 답변의 `is a/the` 는 대부분 추천 문장 |

## 2차 표본 (11-28) — 문제 해결·수리, 소프트웨어 기능

탭 연결 시도 실패(안드로이드 Termux는 Claude Code 실행 파일 미지원) 후, Drive에서 50MB 미만인 lv2 근거 파일을 추가로 읽었다.
LG 언급 근거 문장 기준.

| 데이터 | lv2 | LG 문장 | lg.com 인용 |
| :-- | :-- | --: | --: |
| US RAC (전체, 8MB) | 문제 해결·수리 | 135 | 6 (4%) |
| CA REF (앞 1MB) | 문제 해결·수리 | 27 | 1 |
| AU REF (앞 1MB) | 소프트웨어 기능/성능 | 25 | 0 |
| DE WM (앞 1MB) | 하드웨어 기능/성능 | 35 | 2 |

### 관찰

5. **문제 해결 답변에서 LG 공식 페이지는 거의 인용되지 않는다(4%).** 출처는 manualslib·Consumer Reports·리뷰 매체가 대부분이고,
   LG 언급은 대부분 "LG는 서비스망이 좋다"류 브랜드 평가다. → 트러블슈팅 #33·#36 기준을 다듬는 것보다 **LG 트러블슈팅 페이지가
   답변에 인용될 만한 문장을 갖고 있는지**가 먼저인 상태.
6. **오류코드 정의는 `코드 (의미)` 괄호형으로 재현된다**: "LG: Typically displays codes such as `CH05` (communication error between
   indoor and outdoor units) or `CH67` (inverter board error)". `GUIDELINE_TS.md` D2(코드명 + 의미)와 같은 내용이지만 문형은 괄호형.
7. **범주 정의(후보 ③)가 비영어권에서도 lg.com 인용으로 나온다**: "Eine **Dampfwaschmaschine** ist im Grunde eine normale Waschmaschine,
   die zusätzlich Wasserdampf in die Trommel einleiten kann" (DE, lg.com). `범주 + 차이점` 형태.
8. **이름 붙은 기술 + 수치 효과**: "LG’s Linear Compressor runs at an ultra-quiet whisper volume (~36–38dB)" (AU) — 후보 ① 과 같은 형태.

### 후보 추가

| 후보 | 내용 |
| :-- | :-- |
| ④ 코드 괄호 정의 | `[오류코드] ([의미])` 를 #33 정규식 후보로 — 현재 약어 패턴은 대문자 약어 + 단어 확장만 잡고 `CH05 (communication error…)` 는 못 잡음 |

## 다음 단계

1. 원본 답변 전체 확보: 커넥터 한도 때문에 사용자 컴퓨터 연결 또는 플러스제로에 10MB 이하 분할 파일 요청.
2. REF·RAC, 비영어권(DE·ES·BR·VN)까지 같은 분석으로 ①~③이 유지되는지 확인.
3. 유지되면 `rule_engine.py` `_DEF_PATTERNS_MULTI` 에 ② 추가 검토, ①은 `GUIDELINE_TS.md` D1 기준 재결정.

## 재현

```bash
python3 -I parse_raw.py <원본 Responses csv> rows.json        # response_text 있는 원본
python3 -I collect_evidence.py ev.json <lv2 근거 csv> ...       # evidence 있는 lv2 파일
python3 -I feat_forms.py <rows.json·ev_de33.json 이 있는 폴더>  # data/US_WM_rows.json, data/ev_de33.json 경로 고정
```
