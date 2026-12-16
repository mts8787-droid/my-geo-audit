<!-- notice run=2026-12-05 since=1c4ca3c head=376ffc9 -->
# 상류 → 하류 알림: 2026-12-05 감사 집계 확정

- 생성: 2026-12-16 10:45 · 상류 기준 커밋 `376ffc9` (my-geo-audit)
- 스냅샷 날짜(run 날짜, UTC): **2026-12-05**
- 가중평균 **85.24** · 표본 9,719 · 채점 39항목

## 상류 확정 수치 (대조 기준)

| 코드 | 사이트 | run 날짜 | 총점 | 표본 | run 파일 (`data/run_results/`) |
| :-- | :-- | :-- | --: | --: | :-- |
| us | US | 2026-12-05 | 77.74 | 835 | `us_2026-12-05_run_a2c1388e927b.json` |
| uk | UK | 2026-12-05 | 85.79 | 965 | `uk_2026-12-05_run_59764ca53d5c.json` |
| de | DE | 2026-12-05 | 87.24 | 761 | `de_2026-12-05_run_c29fbc3939d7.json` |
| es | ES | 2026-12-05 | 88.15 | 654 | `es_2026-12-05_run_28e263ead3c3.json` |
| ca | CA | 2026-12-05 | 87.51 | 770 | `ca_2026-12-05_run_b2e8a5e792d3.json` |
| au | AU | 2026-12-05 | 85.63 | 874 | `au_2026-12-05_run_22aa70750761.json` |
| br | BR | 2026-12-05 | 87.11 | 868 | `br_2026-12-05_run_e881aa555f45.json` |
| mx | MX | 2026-12-05 | 87.55 | 792 | `mx_2026-12-05_run_1eaf1f8e5e59.json` |
| in | IN | 2026-12-05 | 87.3 | 882 | `in_2026-12-05_run_ee7c8acdcbc9.json` |
| vn | VN | 2026-12-05 | 88.14 | 753 | `vn_2026-12-05_run_87cdc93e7a08.json` |
| be | BE | 2026-09-29 (이전 run 유지) | 80.2 | 679 | `be_2026-09-29_run_6ff488a49b94.json` |
| nl | NL | 2026-09-29 (이전 run 유지) | 80.81 | 787 | `nl_2026-09-29_run_11f2fdd8c5f7.json` |
| global | Global-Site | 2026-12-05 | 81.62 | 99 | `global_2026-12-05_run_6dbbcda083d5.json` |
| hs | HS-Others | 2026-12-05 | 88.3 | 365 | `hs_2026-12-05_run_0b9319ba4c78.json` |

## 직전 알림 이후 상류 변경 (`1c4ca3c..376ffc9`, 집계 영향 파일만)

- `cd77a8c` 2026-11-25 feat(audit): 비 PDP 콘텐츠 제품라인 기록(product_line) + 고가혁 집계기준 검토 보고서
  - analyzer.py
- `e34f480` 2026-12-10 fix(scoring): #26 ImageObject 필수 필드 완화 — contentUrl + name|caption|description 중 하나, 12월 집계 반영
  - docs/audit-criteria.md, scoring_config.json
- `376ffc9` 2026-12-16 fix(scoring): #40 Basic SEO 이동 · #9 LG SIGNATURE 로고 제외 · #12 GNB 제외, 12월 집계 반영
  - data/item_overrides.json, docs/audit-criteria.md, rule_engine.py, scoring_config.json

## 하류 처리 절차

1. 위 커밋을 `git -C /Users/dubaba/my-geo-project/my-geo-audit show <커밋>` 으로 읽고, 점수·표본·분류에 영향 있는 규칙을 `scripts/aggregate-readability.mjs` 에 이식한다(테스트 추가). 배경은 상류 `docs/release-notes.md` 맨 위 단위와 `docs/audit-criteria.md` 의 "대시보드 집계 기준 (하류 공유용)".
2. `node scripts/aggregate-readability.mjs --date 2026-12-05 --staging`
3. 위 표와 대조한다 — 국가별 총점 ±0.6점 · 표본 ±10건 안이면 수렴. 벗어나면 빠진 규칙을 찾아 1로 돌아간다.
4. `npx vitest run` 통과 후 커밋 — 제목에 이식한 상류 커밋을 적는다("상류 <커밋> 이식").
5. 공개 승격은 하지 않는다 — 사용자가 `/admin/readability` 에서 검수 후 직접 승격한다.

상류 수치와 맞지 않는데 원인이 상류 쪽이면(분류 오류 등) 고치지 말고 사용자에게 보고한다.
