"""
룰 엔진 — 어드민에서 정의한 규칙을 실제로 평가합니다.

context dict:
  - soup: BeautifulSoup (HTML 파싱 결과)
  - page_data: dict (redirect_count, final_url, http_status, html_bytes, ttfb_ms, http_version, headers)
  - jsonld_types: set[str] (소문자 변환된 모든 @type 값)
  - jsonld_raw: list[dict] (원본 JSON-LD 데이터 — 필수 필드 검증용)
  - base_url: str (llms.txt 등 HTTP 체크용)
  - current_url: str (canonical 비교용 — final_url)
  - csr_ratio_dict: dict (SSR/CSR 비율 정보)
"""

import re
import operator as op
import httpx
from datetime import datetime, timezone, timedelta
from typing import List, Optional
from urllib.parse import urlparse, urljoin
from bs4 import BeautifulSoup

# ── 룰 타입 메타데이터 (어드민 UI에서 사용) ───────────────────────────────────

RULE_TYPES = {
    "css_exists": {
        "label": "CSS 요소 존재",
        "description": "CSS 셀렉터에 매칭되는 요소가 1개 이상 존재하는지 확인",
        "params": {"selector": {"label": "CSS 셀렉터", "type": "text", "placeholder": "#reviews_container"}},
    },
    "css_count": {
        "label": "CSS 요소 개수",
        "description": "CSS 셀렉터에 매칭되는 요소 개수를 비교",
        "params": {
            "selector": {"label": "CSS 셀렉터", "type": "text", "placeholder": "h1"},
            "operator": {"label": "비교 연산자", "type": "select", "options": ["==", ">=", "<=", ">", "<"]},
            "value":    {"label": "비교 값", "type": "number", "placeholder": "1"},
        },
    },
    "css_text_min_length": {
        "label": "요소 텍스트 최소 길이",
        "description": "CSS 셀렉터의 첫 요소 텍스트 길이가 최소값 이상인지 확인",
        "params": {
            "selector":   {"label": "CSS 셀렉터", "type": "text", "placeholder": "title"},
            "min_length": {"label": "최소 길이", "type": "number", "placeholder": "10"},
        },
    },
    "css_attr_exists": {
        "label": "속성값 존재",
        "description": "CSS 셀렉터의 요소에 특정 속성이 비어있지 않은 값으로 존재하는지 확인",
        "params": {
            "selector":   {"label": "CSS 셀렉터", "type": "text", "placeholder": 'meta[property="og:title"]'},
            "attr":       {"label": "속성명", "type": "text", "placeholder": "content"},
            "min_length": {"label": "최소 길이 (선택)", "type": "number", "placeholder": "0"},
        },
    },
    "css_all_have_attr": {
        "label": "모든 요소에 속성 존재",
        "description": "CSS 셀렉터에 매칭되는 모든 요소에 특정 속성이 존재하는지 확인 (0개면 통과)",
        "params": {
            "selector": {"label": "CSS 셀렉터", "type": "text", "placeholder": "img"},
            "attr":     {"label": "속성명", "type": "text", "placeholder": "alt"},
        },
    },
    "css_attr_not_contains": {
        "label": "속성에 텍스트 미포함",
        "description": "CSS 셀렉터 요소의 속성값에 특정 텍스트가 포함되지 않으면 통과 (요소 없으면 통과)",
        "params": {
            "selector": {"label": "CSS 셀렉터", "type": "text", "placeholder": 'meta[name="robots"]'},
            "attr":     {"label": "속성명", "type": "text", "placeholder": "content"},
            "value":    {"label": "미포함 텍스트", "type": "text", "placeholder": "noindex"},
        },
    },
    "class_id_contains": {
        "label": "class/id에 키워드 포함",
        "description": "요소의 class 또는 id 속성에 키워드가 포함되는지 확인",
        "params": {
            "keywords": {"label": "키워드 (쉼표 구분)", "type": "text", "placeholder": "faq,자주 묻는,accordion"},
            "tags":     {"label": "검색 태그 (쉼표 구분)", "type": "text", "placeholder": "div,section,aside"},
            "block_selector": {"label": "요약 블록 selector (선택)", "type": "text", "placeholder": "p.info-desc, p.description"},
            "block_exclude_class": {"label": "블록 제외 class", "type": "text", "placeholder": "idt"},
            "block_min_chars": {"label": "블록 최소 글자수", "type": "number", "placeholder": "80"},
            "block_min_lines": {"label": "블록 최소 줄수", "type": "number", "placeholder": "2"},
            "question_min": {"label": "질문 문장 최소 개수 (#32)", "type": "number", "placeholder": "1"},
            "question_keywords": {"label": "문답 키워드 (본문 검색, #32)", "type": "text", "placeholder": "faq,자주 묻는,preguntas frecuentes"},
            "question_qword": {"label": "의문사 필수 (#32)", "type": "select", "options": ["yes", "no"]},
            "match_class": {"label": "class/id 매칭 사용", "type": "select", "options": ["yes", "no"]},
            "label_tags": {"label": "라벨 태그 추가 스캔 (쉼표 구분, #35)", "type": "text", "placeholder": "p"},
            "class_need_question": {"label": "질문 문장이 있어야 인정할 class 키워드 (#32)", "type": "text", "placeholder": "accordion"},
        },
    },
    "text_has_pattern": {
        "label": "텍스트 정규식 매칭",
        "description": "특정 태그들의 텍스트에서 정규식 패턴이 매칭되는 단어가 존재하는지 확인",
        "params": {
            "pattern": {"label": "정규식 패턴", "type": "text", "placeholder": "\\d"},
            "tags":    {"label": "검색 태그 (쉼표 구분)", "type": "text", "placeholder": "p,li,td,h1,h2,h3"},
        },
    },
    "http_status": {
        "label": "HTTP 상태 확인",
        "description": "특정 경로로 HTTP 요청을 보내 응답 상태 코드를 확인",
        "params": {
            "path":   {"label": "경로", "type": "text", "placeholder": "/llms.txt"},
            "status": {"label": "기대 상태코드", "type": "number", "placeholder": "200"},
        },
    },
    "schema_type_exists": {
        "label": "JSON-LD @type 존재",
        "description": "페이지의 JSON-LD 구조화 데이터에 특정 @type이 존재하는지 확인 (OR 조건: 쉼표로 여러 타입 지정 가능)",
        "params": {
            "type": {"label": "@type (쉼표 구분 시 OR 조건)", "type": "text", "placeholder": "Product,IndividualProduct"},
        },
    },
    "heading_order": {
        "label": "제목 논리적 순서",
        "description": "H1이 H2/H3/H4보다 먼저 나타나는지 확인",
        "params": {},
    },
    "redirect_max": {
        "label": "리다이렉트 최대 횟수",
        "description": "페이지 접근 시 리다이렉트 횟수가 최대값 이하인지 확인",
        "params": {
            "max_count": {"label": "최대 횟수", "type": "number", "placeholder": "3"},
        },
    },

    # ── Performance / HTTP 헤더 룰 ──────────────────────────────────────────────
    "header_value_in": {
        "label": "응답 헤더 값 화이트리스트",
        "description": "특정 응답 헤더 값이 허용 리스트에 포함되는지 확인 (예: Content-Encoding ∈ gzip,br,deflate)",
        "params": {
            "header": {"label": "헤더명", "type": "text", "placeholder": "content-encoding"},
            "values": {"label": "허용 값 (쉼표 구분)", "type": "text", "placeholder": "gzip,br,deflate"},
        },
    },
    "header_max_age_min": {
        "label": "Cache-Control max-age 검증",
        "description": "Cache-Control 헤더의 max-age 값이 최소 임계 이상인지 확인",
        "params": {
            "min_seconds": {"label": "최소 max-age 값 (초)", "type": "number", "placeholder": "1"},
        },
    },
    "header_no_value": {
        "label": "응답 헤더에 특정 토큰 부재",
        "description": "응답 헤더 값에 특정 토큰이 없으면 통과 (예: X-Robots-Tag에 noindex 부재)",
        "params": {
            "header": {"label": "헤더명", "type": "text", "placeholder": "x-robots-tag"},
            "token":  {"label": "금지 토큰", "type": "text", "placeholder": "noindex"},
        },
    },
    "ttfb_under_ms": {
        "label": "TTFB 임계값 이하",
        "description": "Time To First Byte가 지정 임계 이하인지 확인",
        "params": {
            "max_ms": {"label": "최대 TTFB (ms)", "type": "number", "placeholder": "600"},
        },
    },
    "noindex_absent": {
        "label": "색인 허용 (meta robots / X-Robots-Tag 통합)",
        "description": ("meta robots 와 X-Robots-Tag 를 함께 보고 색인 허용 여부를 "
                        "한 항목으로 판정합니다. 둘 다에 noindex 가 없어야 통과. "
                        "meta 로만 선언하고 헤더를 안 쓰는 정상 구성이 감점되지 않습니다."),
        "params": {
            "selector": {"label": "meta 선택자", "type": "text",
                         "placeholder": "meta[name='robots' i]"},
            "header": {"label": "헤더명", "type": "text", "placeholder": "x-robots-tag"},
            "token": {"label": "금지 토큰", "type": "text", "placeholder": "noindex"},
        },
    },
    "psi_metric": {
        "label": "PSI(Lighthouse) 지표 임계값",
        "description": ("psi_collect.py 가 적재한 PageSpeed Insights 캐시에서 지표를 읽어 "
                        "임계값과 비교합니다. 감사 중 API를 호출하지 않습니다. "
                        "캐시에 값이 없으면 N/A(채점 제외) 처리됩니다."),
        "params": {
            "metric": {"label": "지표", "type": "select", "options": [
                "server_response_time_ms", "network_server_latency_ms",
                "lcp_ms", "cls", "tbt_ms", "speed_index_ms",
                "crux_ttfb_p75_ms", "crux_lcp_p75_ms", "crux_cls_p75",
                "crux_inp_p75_ms", "crux_fcp_p75_ms",
            ]},
            "max_value": {"label": "최대 허용값", "type": "number", "placeholder": "1800"},
            "unit": {"label": "표시 단위", "type": "text", "placeholder": "ms"},
        },
    },
    "psi_agentic_audit": {
        "label": "PSI 에이전트형 브라우징 audit",
        "description": ("Lighthouse agentic-browsing 카테고리의 개별 audit 통과 여부. "
                        "WebMCP audit 3종은 대상 페이지가 Origin Trial 토큰을 서빙해야 "
                        "평가되며, 미배포 시 N/A 로 남습니다."),
        "params": {
            "audit_id": {"label": "audit ID", "type": "select", "options": [
                "agent-accessibility-tree", "llms-txt", "cumulative-layout-shift",
                "webmcp-registered-tools", "webmcp-form-coverage", "webmcp-schema-validity",
            ]},
            "min_score": {"label": "최소 score (0~1)", "type": "number", "placeholder": "1"},
        },
    },
    "http_protocol_min": {
        "label": "HTTP 프로토콜 버전",
        "description": "HTTP 응답이 지정 버전 이상인지 확인 (HTTP/2, HTTP/3 등)",
        "params": {
            "min_version": {"label": "최소 버전", "type": "select", "options": ["HTTP/2", "HTTP/3"]},
        },
    },
    "html_size_under_kb": {
        "label": "HTML 본문 크기 제한",
        "description": "HTML 응답 바이트 크기가 임계 이하인지 확인",
        "params": {
            "max_kb": {"label": "최대 크기 (KB)", "type": "number", "placeholder": "100"},
        },
    },
    "status_code_eq": {
        "label": "HTTP 상태 코드 일치",
        "description": "페이지 응답 status code가 지정 값과 같은지 확인",
        "params": {
            "code": {"label": "기대 코드", "type": "number", "placeholder": "200"},
        },
    },
    "soft_404_check": {
        "label": "Soft 404 검출",
        "description": "status 200이지만 본문 텍스트 길이가 임계 미만이면 Soft 404로 판정",
        "params": {
            "min_text_length": {"label": "최소 본문 텍스트 길이", "type": "number", "placeholder": "200"},
        },
    },

    # ── Accessibility 룰 ───────────────────────────────────────────────────────
    "landmark_count_min": {
        "label": "Semantic 랜드마크 수",
        "description": "main 태그 + 랜드마크(nav/header/footer/article/section/aside) 합계가 임계 이상인지 확인",
        "params": {
            "min_landmarks": {"label": "최소 랜드마크 수", "type": "number", "placeholder": "3"},
            "require_main":  {"label": "main 태그 필수", "type": "select", "options": ["yes", "no"]},
        },
    },
    "heading_no_jump": {
        "label": "Heading 계층 점프 검증",
        "description": "h1→h3과 같은 헤딩 레벨 점프가 0건인지 확인",
        "params": {},
    },
    "aria_missing_ratio_max": {
        "label": "ARIA 라벨 누락 비율 제한",
        "description": "인터랙티브 요소(button/input/a) 중 접근성 텍스트(aria-label/aria-labelledby/title/text) 누락 비율 임계 이하",
        "params": {
            "max_ratio": {"label": "최대 누락 비율 (0.0~1.0)", "type": "number", "placeholder": "0.1"},
            "exclude_gnb": {"label": "GNB(<header>) 안 요소 제외", "type": "select", "options": ["yes", "no"]},
        },
    },

    # ── SEO / 콘텐츠 룰 ────────────────────────────────────────────────────────
    "canonical_self": {
        "label": "Canonical Self-Referencing",
        "description": "link[rel=canonical] href가 현재 URL과 동일한지 확인 (정규화 비교)",
        "params": {
            "match": {"label": "일치 기준", "type": "select", "options": ["host", "path"]},},
    },
    "mixed_content_zero": {
        "label": "Mixed Content 부재",
        "description": "HTTPS 페이지에서 http:// 리소스(img/script/link/iframe)가 0개인지 확인",
        "params": {},
    },
    "render_blocking_zero": {
        "label": "Render-Blocking Script 부재",
        "description": "head 내 defer/async 없는 외부 script가 0개인지 확인",
        "params": {},
    },
    "og_required_pairs": {
        "label": "Open Graph 필수 메타",
        "description": "og: 메타 태그 중 지정한 키들이 모두 존재하는지 확인",
        "params": {
            "required": {"label": "필수 og 키 (쉼표 구분)", "type": "text", "placeholder": "title,image"},
        },
    },
    "sitemap_recent": {
        "label": "Sitemap 최신성 (다국가 자동 감지)",
        "description": "Sitemap의 lastmod/Last-Modified 헤더가 N일 이내인지 확인. URL의 국가 디렉토리(/kr/, /us/ 등)를 자동 감지해 우선 시도, 실패 시 도메인 루트로 fallback",
        "params": {
            "path":     {"label": "Sitemap 경로 (기본 fallback)", "type": "text", "placeholder": "/sitemap.xml"},
            "max_days": {"label": "최대 일수", "type": "number", "placeholder": "30"},
            "auto_country": {"label": "국가 디렉토리 자동 감지", "type": "select", "options": ["yes", "no"]},
        },
    },

    # ── 페이지 타입별 스키마 검증 ──────────────────────────────────────────────
    "schema_for_page_type": {
        "label": "페이지 타입별 JSON-LD 스키마 검증",
        "description": "page_types.json에 정의된 expected_schemas (페이지 타입별 기대 스키마)가 모두 존재하는지 확인. 페이지 타입 감지는 자동.",
        "params": {
            "include_recommended": {"label": "권장 스키마(recommended_schemas)도 함께 평가", "type": "select", "options": ["no", "yes"]},
        },
    },

    # ── AI Readiness / 콘텐츠 ──────────────────────────────────────────────────
    "schema_required_fields": {
        "label": "JSON-LD 필수 필드 검증",
        "description": "특정 @type의 JSON-LD 노드가 필수 필드를 모두 가지는지 확인 (점 표기법 지원: offers.price, 대체 필드는 | 로: sku|mpn|gtin)",
        "params": {
            "type":   {"label": "@type", "type": "text", "placeholder": "Product"},
            "fields": {"label": "필수 필드 (쉼표 구분, dot path, 대체 필드는 |)", "type": "text", "placeholder": "name,description,sku|mpn,brand,offers.price"},
            "exclude_within": {"label": "이 타입 노드 안의 것은 제외 (쉼표 구분)", "type": "text", "placeholder": "Review,Comment"},
        },
    },
    "definition_pattern_min": {
        "label": "정의문 패턴 카운트",
        "description": "본문에서 정의문 패턴(X는 Y이다 / dfn / abbr)이 임계 이상 발견되는지 확인",
        "params": {
            "min_count": {"label": "최소 발견 수", "type": "number", "placeholder": "1"},
            "model": {"label": "판정 모델 사용 (AUDIT_MODEL_URL 설정 시)", "type": "select", "options": ["yes", "no"]},
            "model_scan_max": {"label": "패턴 0건일 때 모델로 훑을 최대 문장 수", "type": "number", "placeholder": "40"},
            "model_name": {"label": "판정 모델 이름 (비우면 AUDIT_MODEL_NAME)", "type": "text", "placeholder": "hiro-v2"},
            "model_by_type": {"label": "페이지 타입별 모델 (예: support_troubleshoot:hiro)", "type": "text", "placeholder": "support_troubleshoot:hiro"},
        },
    },
    "citable_density_min": {
        "label": "인용 가능 문장 수",
        "description": "통계/숫자/연도/출처 패턴을 포함한 문장이 임계 이상인지 확인. "
                       "min_count 를 주면 절대 개수로, 비우면 min_ratio 비율로 판정한다.",
        "params": {
            "min_count": {"label": "최소 개수", "type": "number", "placeholder": "10"},
            "min_count_by_type": {"label": "페이지 타입별 최소 개수 (예: support_troubleshoot:3,plp:3)", "type": "text", "placeholder": "support_troubleshoot:3,plp:3"},
            "min_ratio": {"label": "최소 비율 (0.0~1.0, min_count 미지정 시)", "type": "number", "placeholder": "0.1"},
            "skip_noise": {"label": "약관·결제 문구 제외", "type": "select", "options": ["yes", "no"]},
            "model": {"label": "판정 모델 사용 (AUDIT_MODEL_URL 설정 시)", "type": "select", "options": ["yes", "no"]},
            "model_scan_max": {"label": "정규식 후보로 못 채우면 본문에서 모델로 훑을 최대 문장 수", "type": "number", "placeholder": "40"},
            "model_scan_types": {"label": "본문 탐색을 할 페이지 타입 (쉼표, 비우면 전체)", "type": "text", "placeholder": "support_troubleshoot"},
            "model_name": {"label": "판정 모델 이름 (비우면 AUDIT_MODEL_NAME)", "type": "text", "placeholder": "hiro-v2"},
            "model_by_type": {"label": "페이지 타입별 모델 (예: support_troubleshoot:hiro)", "type": "text", "placeholder": "support_troubleshoot:hiro"},
        },
    },
    "image_filename_keyword": {
        "label": "이미지 파일명 키워드 포함",
        "description": "img src URL의 파일명에 지정 키워드 중 하나가 포함되는지 확인",
        "params": {
            "keywords":  {"label": "키워드 (쉼표 구분)", "type": "text", "placeholder": "lg,oled,gram"},
            "min_ratio": {"label": "최소 비율 (0.0~1.0, 선택)", "type": "number", "placeholder": "0.5"},
            "exclude_filename": {"label": "제외할 파일명 (로고·아이콘)", "type": "text", "placeholder": "logo,icon,sprite"},
            "content_only": {"label": "본문 이미지만 (GNB·푸터 제외, 없으면 N/A)", "type": "select", "options": ["yes", "no"]},
        },
    },
    "author_or_source": {
        "label": "저자 또는 출처+날짜",
        "description": "meta[name=author], .byline, .author 또는 datePublished+source 조합이 존재하는지 확인",
        "params": {},
    },
    "ssr_text_ratio_min": {
        "label": "SSR 텍스트 비중",
        "description": "원본 HTML 텍스트 / 렌더 후 텍스트 비율이 임계 이상 (SSR 비중 ≥ X)",
        "params": {
            "min_ratio": {"label": "최소 비율 (0.0~1.0)", "type": "number", "placeholder": "0.6"},
        },
    },
    "area_coverage": {
        "label": "영역 커버리지 (N개 이상)",
        "description": "여러 selector 영역 중 N개 이상에서 요소가 존재하면 PASS (예: PDP의 제품명/가격/갤러리/사양/CTA 중 3개 이상)",
        "params": {
            "groups":     {"label": "영역 정의 (JSON list)", "type": "text",
                           "placeholder": '[{"label":"제품명","selector":"h1"}, ...]'},
            "min_groups": {"label": "최소 매칭 그룹 수", "type": "number", "placeholder": "3"},
        },
    },
    "schema_any_of": {
        "label": "schema 타입 OR 중 하나라도 존재",
        "description": "콤마 구분 타입 목록 중 하나라도 JSON-LD에 있으면 PASS (예: PDP의 AggregateRating OR Review)",
        "params": {
            "types": {"label": "schema 타입들 (콤마 구분)", "type": "text", "placeholder": "AggregateRating,Review"},
        },
    },
}


# ── 전역 캐시 (도메인 단위 네트워크 요청 방어용) ──────────────────────────────────
import time
import asyncio
_DOMAIN_CACHE = {}

def _get_cache(key: str):
    return _DOMAIN_CACHE.get(key)

def _set_cache(key: str, val):
    _DOMAIN_CACHE[key] = val


# ── 평가 함수 ─────────────────────────────────────────────────────────────────

def evaluate_rule(rule: dict, context: dict) -> dict:
    """규칙을 평가하여 결과를 반환합니다."""
    rule_type = rule.get("type", "")
    params = rule.get("params", {})

    handler = _HANDLERS.get(rule_type)
    if not handler:
        return {"pass": False, "value": None, "hint": f"알 수 없는 규칙 타입: {rule_type}"}

    try:
        return handler(params, context)
    except Exception as e:
        return {"pass": False, "value": None, "hint": f"규칙 평가 오류: {str(e)}"}


def _eval_css_exists(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    els = soup.select(selector)
    found = len(els) > 0
    return {
        "pass": found,
        "value": f"{len(els)}개 발견" if found else None,
        "hint": None if found else f"'{selector}' 요소를 찾을 수 없습니다.",
    }


def _eval_css_count(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    operator_str = params.get("operator", ">=")
    target = int(params.get("value", 1))

    els = soup.select(selector)
    count = len(els)

    ops = {"==": op.eq, ">=": op.ge, "<=": op.le, ">": op.gt, "<": op.lt}
    compare = ops.get(operator_str, op.ge)
    passed = compare(count, target)

    return {
        "pass": passed,
        "value": f"{count}개",
        "hint": None if passed else f"'{selector}' {count}개 — {operator_str} {target} 필요",
    }


def _eval_css_text_min_length(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    min_length = int(params.get("min_length", 1))

    el = soup.select_one(selector)
    if not el:
        return {"pass": False, "value": None, "hint": f"'{selector}' 요소를 찾을 수 없습니다."}

    text = el.get_text(strip=True)
    passed = len(text) >= min_length

    return {
        "pass": passed,
        "value": text[:80] if text else None,
        "hint": None if passed else f"텍스트 길이 {len(text)} — {min_length}자 이상 필요",
    }


def _eval_css_attr_exists(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    attr = params.get("attr", "")
    min_length = int(params.get("min_length", 0))

    el = soup.select_one(selector)
    if not el:
        return {"pass": False, "value": None, "hint": f"'{selector}' 요소를 찾을 수 없습니다."}

    val = (el.get(attr) or "").strip()
    passed = bool(val) and len(val) >= max(min_length, 1)

    return {
        "pass": passed,
        "value": val[:120] if val else None,
        "hint": None if passed else f"'{attr}' 속성이 없거나 {min_length}자 미만입니다." if min_length else f"'{attr}' 속성이 없습니다.",
    }


def _eval_css_all_have_attr(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    attr = params.get("attr", "")
    ignore_raw = params.get("ignore_src_contains", "") or ""
    ignore_tokens = [t.strip().lower() for t in ignore_raw.split(",") if t.strip()]

    els = soup.select(selector)
    if ignore_tokens:
        def _is_tracking(el):
            src = (el.get("src") or "").lower()
            return any(tok in src for tok in ignore_tokens)
        els = [el for el in els if not _is_tracking(el)]

    if not els:
        return {"pass": True, "value": "해당 요소 없음", "hint": None}

    missing = [el for el in els if el.get(attr) is None]
    passed = len(missing) == 0

    return {
        "pass": passed,
        "value": f"{len(els)}개 중 {len(els) - len(missing)}개 '{attr}' 보유",
        "hint": None if passed else f"{len(missing)}개 요소에 '{attr}' 속성이 없습니다.",
    }


def _eval_css_attr_not_contains(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    selector = params.get("selector", "")
    attr = params.get("attr", "")
    bad_value = params.get("value", "").lower()

    el = soup.select_one(selector)
    if not el:
        return {"pass": True, "value": "태그 없음 (기본 허용)", "hint": None}

    attr_val = (el.get(attr) or "").strip()
    passed = bad_value not in attr_val.lower()

    return {
        "pass": passed,
        "value": attr_val or None,
        "hint": None if passed else f"'{bad_value}'가 포함되어 있습니다.",
    }


# 의문사 — 질문 문장 판별용 (#32). 물음표만으로는 'Need Help?' 나 영국 소비자매체
# 이름 'Which?' 같은 UI·브랜드 문구가 질문으로 잡힌다(2026-09-17 UK PLP 실측:
# 물음표 문장 5개가 전부 오탐). 의문사로 시작하거나 앞쪽에 있어야 질문으로 본다.
_QWORD = re.compile(
    # 포르투갈어 'O que é X?' · 스페인어 'El qué...' 처럼 관사가 앞에 붙는 형태 허용
    r"^\W{0,3}(?:(?:o|a|os|as|el|la|los|las|the|der|die|das)\s+)?(?:"
    r"what|which|how|why|when|where|who|whose|"
    r"can i|do i|does|should i|is it|are there|"
    r"qu[ée]|cu[áa]l|c[óo]mo|por qu[ée]|cu[áa]ndo|d[óo]nde|qui[ée]n|"
    r"was|welche[rsn]?|wie|warum|wann|wo|wer|"
    r"qual|como|por que|quando|onde|quem|"
    r"wat|welke|hoe|waarom|wanneer|waar|wie|kan ik|"
    r"왜|어떻게|무엇|무슨|어떤|언제|어디|누가"
    r")\b", re.I)
# 한국어·베트남어는 의문사가 문장 중간이나 끝에 온다 — 앵커 없이 찾는다.
# ("이 기능은 어떻게 켜나요?" 는 _QWORD 의 문두 앵커에 안 걸린다)
_QWORD_TAIL = re.compile(
    r"(?:왜|어떻게|무엇|무슨|어떤|언제|어디|누가)|"
    r"(?:나요|까요|가요|습니까|입니까)\s*$|"
    r"\b(?:nào|gì|thế nào|ra sao|khi nào|ở đâu)\b", re.I)

# 페이지 하단 피드백 위젯 문구 — FAQ 가 아니다 (#32).
_FEEDBACK_WIDGET = re.compile(
    r"(?:"
    r"was this (?:information|article|page|content) (?:helpful|useful)|"
    r"did this (?:help|answer)|how (?:could|can) we improve|"
    r"rate this|feedback|"
    r"[¿]?c[óo]mo mejorar[íi]as|fue [úu]til|"
    r"war dieser artikel hilfreich|wie k[öo]nnten wir|"
    r"como voc[êe] melhoraria|(?:isso|este artigo) foi [úu]til|"
    r"thông tin này có hữu ích|"
    r"was deze informatie nuttig|is deze informatie nuttig|hoe kunnen we (?:dit )?verbeteren|"
    r"도움이 되었|유용했|"
    # 2026-10-31 추가 — 질문 1개로 #32 를 통과시키던 위젯·모달 문구(10월 약 800건):
    # 피드백 위젯 개선 질문, BE 상담 챗 인사, VN 로그인·스펙 모달
    r"how would you improve|hoe zou u (?:de informatie )?verbeteren|hoe kan ik u van dienst zijn|"
    r"wie k[öo]nnten die bereitgestellten|c[ảa]i thi[ệe]n th[ôo]ng tin|"
    r"verify right now|verify later|xem t[ấa]t c[ảa] th[ôo]ng s[ốo]"
    r")", re.I)

def _eval_class_id_contains(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}

    keywords_raw = params.get("keywords", "")
    if isinstance(keywords_raw, list):
        keywords = [k.strip().lower() for k in keywords_raw if k.strip()]
    else:
        keywords = [k.strip().lower() for k in keywords_raw.split(",") if k.strip()]

    tags_raw = params.get("tags", "")
    if isinstance(tags_raw, list):
        tags = [t.strip() for t in tags_raw if t.strip()]
    else:
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

    if not keywords:
        return {"pass": False, "value": None, "hint": "키워드가 지정되지 않았습니다."}

    search_tags = tags if tags else True  # True = all tags

    # 0패스: 질문 문장 + 문답 키워드 (#32). '?' 로 끝나면 질문 문장으로 본다.
    # 두 조건을 AND 로 건다 (사용자 결정 2026-09-17, 'C안').
    #   질문 문장만으로 통과시키면 'Need Help?' 같은 UI 문구 하나에 걸려 뉴스룸을
    #   뺀 전 타입이 100% 가 된다(실측 29.2% → 89.6%). 변별력이 사라진다.
    #   반대로 class/id 키워드만 보면 FAQPage 스키마도 accordion 클래스도 없이
    #   그냥 문답 문단으로 쓴 문서를 통째로 놓친다.
    # question_keywords 는 class/id 가 아니라 **본문 텍스트**에서 찾는다.
    q_min = params.get("question_min")
    if q_min not in (None, "", 0):
        q_min = int(q_min)
        text = _visible_text(soup, strip_boilerplate=True)
        # 스페인어 ¿…? 도 포함. 물음표 앞에 최소 10자는 있어야 문장으로 본다.
        qs = [q.strip() for q in re.findall(r"[^.!?\n]{10,200}\?", text)]
        # 의문사 조건 — 없으면 물음표만으로 통과해 변별력이 사라진다
        # (실측: 물음표만 89.6%, 문답 키워드를 AND 로 걸어도 86.1%).
        if str(params.get("question_qword", "yes")).lower() not in ("no", "false", "0"):
            qs = [q for q in qs if _QWORD.search(q) or _QWORD_TAIL.search(q.rstrip("?").strip())]
        # 피드백 위젯 제외 — 모든 트러블슈팅 문서 하단에 붙는 '이 정보가 도움이
        # 되었나요?' 폼이 의문사 조건을 통과해 통과분의 77%(1,596/2,065)를 차지했다.
        qs = [q for q in qs if not _FEEDBACK_WIDGET.search(q)]
        if len(qs) >= q_min:
            qk_raw = params.get("question_keywords", "")
            qk = [k.strip().lower() for k in (qk_raw if isinstance(qk_raw, str)
                                              else ",".join(qk_raw)).split(",") if k.strip()]
            low = text.lower()
            hit = next((k for k in qk if k in low), None)
            if hit:
                return {"pass": True,
                        "value": f"질문 {len(qs)}개 + '{hit}': {qs[0].strip()[:38]}",
                        "hint": None}

    # 0패스: 요약 블록 selector (#35). 클래스명이 'summary' 계열이 아니어서
    # 키워드로는 안 잡히는 템플릿 대응 — LG 서포트 문서는 <h2>At a Glance</h2>
    # 아래 <p class="info-desc"> 또는 <p class="description"> 에 요약을 넣는다.
    # 같은 클래스가 요약이 아닌 데도 쓰이므로 세 가지로 거른다:
    #   exclude_class  'info-desc idt' 는 "➔ Setting for [2022 WebOS22]" 같은 단계 라벨
    #   min_chars      "Step 1. Preheating to warm up the indoor unit"(44자) 같은 오탐
    #   min_lines      1줄짜리 안내문 제외. <br> 또는 문장 수로 센다
    block_sel = params.get("block_selector")
    if block_sel:
        excl = {c.strip() for c in str(params.get("block_exclude_class", "idt")).split(",") if c.strip()}
        min_chars = int(params.get("block_min_chars", 80) or 0)
        min_lines = int(params.get("block_min_lines", 2) or 1)
        try:
            cands = soup.select(block_sel)
        except Exception:
            cands = []
        for el in cands:
            if excl & set(el.get("class") or []):
                continue
            txt = " ".join(el.get_text(" ", strip=True).split())
            if len(txt) < min_chars:
                continue
            lines = len(el.find_all("br")) + 1
            if lines < min_lines:
                lines = len([x for x in re.split(r"(?<=[.!?。])\s+", txt) if len(x.strip()) > 5])
            if lines >= min_lines:
                return {"pass": True,
                        "value": f"{block_sel} {lines}줄: {txt[:40]}",
                        "hint": None}

    # 1패스: 헤딩/강조 텍스트에서 키워드 탐색.
    #   LG 뉴스룸은 요약을 <p><b>News Summary</b></p> 로 쓰고 클래스는
    #   c-detail-content__type03 같은 디자인 시스템 이름이라 class/id 매칭에
    #   전혀 걸리지 않았다(실제로 요약이 있는데 통과율 0%).
    if params.get("match_text", "yes") != "no":
        # label_tags: 헤딩·강조 외에 라벨로 쓰이는 태그를 추가 스캔 (옵트인).
        # US PDP(React/MUI)는 요약 라벨을 <p class="MuiTypography-...">Key features</p>
        # 로 쓴다 — 헤딩이 아니라서 안 잡혔다 (2026-09-20). #35 에만 'p' 를 지정하고
        # #32 는 지정하지 않는다('Have questions?' 같은 짧은 <p> UI 문구 오탐 방지).
        label_tags = [t.strip() for t in str(params.get("label_tags", "")).split(",") if t.strip()]
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6",
                                 "b", "strong", "dt", "summary", "caption", "legend"]
                                + label_tags):
            txt = " ".join(el.get_text(" ", strip=True).split()).lower()
            if not txt or len(txt) > 60:
                continue
            for kw in keywords:
                if kw in txt:
                    return {
                        "pass": True,
                        "value": f"<{el.name}> 텍스트: {txt[:40]}",
                        "hint": None,
                    }

    # match_class=no 면 class/id 매칭을 건너뛴다 (#35).
    # 'summary'·'overview' 클래스는 제품 스펙 테이블·가격 요약에도 붙어
    # PDP 97.1% 가 통과했다. 같은 단어라도 <h2>Summary</h2> 처럼 헤딩 텍스트로
    # 쓰이면 진짜 요약 섹션이다 — 텍스트 경로만 남긴다.
    if str(params.get("match_class", "yes")).lower() in ("no", "false", "0"):
        return {"pass": False, "value": None,
                "hint": "요약 블록(헤딩 문구·selector)을 찾지 못했습니다."}

    # class_need_question: 범용 UI 클래스는 안에 질문 문장이 있을 때만 인정한다.
    # US 는 푸터 사이트맵(div#footnote, footer 태그 아님)이 MuiAccordion 이라
    # 'accordion' 하나로 US 전 페이지 682건이 #32 를 통과했다(2026-10-31).
    need_q = {k.strip().lower() for k in str(params.get("class_need_question", "")).split(",") if k.strip()}
    for el in soup.find_all(search_tags):
        cls = " ".join(el.get("class", [])).lower()
        el_id = (el.get("id") or "").lower()
        combined = cls + " " + el_id
        for kw in keywords:
            if kw in combined:
                if kw in need_q and not re.search(r"[^.!?\n]{10,200}\?", el.get_text(" ", strip=True)):
                    continue
                return {
                    "pass": True,
                    "value": f"<{el.name}> class/id에서 '{kw}' 발견",
                    "hint": None,
                }

    # heading 텍스트도 확인
    for heading in soup.find_all(["h1", "h2", "h3", "h4", "h5"]):
        text = heading.get_text(strip=True).lower()
        for kw in keywords:
            if kw in text:
                return {
                    "pass": True,
                    "value": f"<{heading.name}> 텍스트에서 '{kw}' 발견",
                    "hint": None,
                }

    # details 요소 3개 이상도 체크
    details = soup.find_all("details")
    if len(details) >= 3:
        return {"pass": True, "value": f"<details> {len(details)}개 발견", "hint": None}

    return {
        "pass": False,
        "value": None,
        "hint": f"키워드({', '.join(keywords[:3])}...)를 포함한 요소를 찾을 수 없습니다.",
    }


def _eval_text_has_pattern(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}

    pattern_str = params.get("pattern", r"\d")
    tags_raw = params.get("tags", "")
    if isinstance(tags_raw, list):
        tags = [t.strip() for t in tags_raw if t.strip()]
    else:
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

    if not tags:
        tags = ["p", "li", "td", "h1", "h2", "h3", "h4", "h5", "h6"]

    text_parts = []
    for el in soup.find_all(tags):
        text_parts.append(el.get_text(strip=True))
    text = " ".join(text_parts)

    words = [w for w in re.split(r"\s+", text) if len(w) > 1]
    if not words:
        return {"pass": False, "value": "텍스트 없음", "hint": "분석할 텍스트가 없습니다."}

    pattern = re.compile(pattern_str)
    matched = [w for w in words if pattern.search(w)]
    passed = len(matched) > 0

    ratio = round(len(matched) / len(words) * 100, 1) if words else 0

    return {
        "pass": passed,
        "value": f"{len(matched)}개 매칭 ({ratio}%)" if passed else None,
        "hint": None if passed else f"패턴 '{pattern_str}'에 매칭되는 텍스트가 없습니다.",
    }


async def _eval_http_status(params: dict, ctx: dict) -> dict:
    base_url = ctx.get("base_url", "")
    path = params.get("path", "/")
    expected = int(params.get("status", 200))

    if not base_url:
        return {"pass": False, "value": None, "hint": "base_url이 없습니다."}

    cache_key = f"http_status_{base_url}_{path}_{expected}"
    cached = _get_cache(cache_key)
    if cached:
        return await cached

    # dedicated UA를 사용해야 Akamai 등 봇 보호에 차단되지 않는다 — lazy import로 순환 회피 (#13)
    from analyzer import build_request_headers

    async def _fetch():
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
                r = await client.get(f"{base_url}{path}", headers=build_request_headers())
            passed = r.status_code == expected
            # soft 404 방어 — LG 는 없는 경로에도 200 + HTML 을 준다. 상태코드만
            # 보면 llms.txt 가 없는데 전원 통과한다(2026-09-17 실측 100%).
            # must_contain 이 있으면 본문에 그 문자열이 있어야 통과.
            must = params.get("must_contain")
            if passed and must:
                body = (r.text or "")[:20000]
                ctype = (r.headers.get("content-type") or "").lower()
                toks = [t.strip().lower() for t in str(must).split(",") if t.strip()]
                is_html = "text/html" in ctype or body.lstrip()[:200].lower().startswith(("<!doctype", "<html"))
                if is_html or not any(t in body.lower() for t in toks):
                    return {"pass": False,
                            "value": f"HTTP {r.status_code} · {ctype.split(';')[0] or '?'}",
                            "hint": f"{path} 가 200 이지만 내용이 llms.txt 형식이 아닙니다 (soft 404 의심)"}
            return {
                "pass": passed,
                "value": f"HTTP {r.status_code}",
                "hint": None if passed else f"HTTP {r.status_code} — {expected} 기대",
            }
        except Exception as e:
            return {"pass": False, "value": None, "hint": f"요청 실패: {str(e)}"}

    task = asyncio.create_task(_fetch())
    _set_cache(cache_key, task)
    return await task


def _eval_schema_type_exists(params: dict, ctx: dict) -> dict:
    jsonld_types = ctx.get("jsonld_types", set())
    type_raw = params.get("type", "")
    target_types = [t.strip().lower() for t in type_raw.split(",") if t.strip()]

    if not target_types:
        return {"pass": False, "value": None, "hint": "@type이 지정되지 않았습니다."}

    found = [t for t in target_types if t in jsonld_types]
    passed = len(found) > 0

    return {
        "pass": passed,
        "value": ", ".join(found) if found else None,
        "hint": None if passed else f"@type '{type_raw}'을(를) 찾을 수 없습니다.",
    }


def _eval_heading_order(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}

    seen_h1 = False
    logical = True
    for tag in _content_headings(soup):
        if tag.name == "h1":
            seen_h1 = True
        elif not seen_h1:
            logical = False
            break

    return {
        "pass": logical,
        "value": "논리적 순서 정상" if logical else None,
        "hint": None if logical else "H2/H3/H4가 H1보다 먼저 나타납니다.",
    }


def _eval_redirect_max(params: dict, ctx: dict) -> dict:
    page_data = ctx.get("page_data", {})
    max_count = int(params.get("max_count", 3))
    actual = page_data.get("redirect_count", 0)
    passed = actual <= max_count

    return {
        "pass": passed,
        "value": f"{actual}회 리다이렉트",
        "hint": None if passed else f"리다이렉트 {actual}회 — {max_count}회 이하 권장",
    }


# ── 신규 핸들러: HTTP / Performance ─────────────────────────────────────────

def _get_header(ctx: dict, name: str) -> str:
    headers = ctx.get("page_data", {}).get("headers", {}) or {}
    name_lower = name.lower()
    for k, v in headers.items():
        if k.lower() == name_lower:
            return str(v)
    return ""


def _eval_header_value_in(params: dict, ctx: dict) -> dict:
    header = params.get("header", "")
    raw_values = params.get("values", "")
    allowed = [v.strip().lower() for v in (raw_values if isinstance(raw_values, str) else ",".join(raw_values)).split(",") if v.strip()]
    val = _get_header(ctx, header).lower()
    matched = next((v for v in allowed if v and v in val), None)
    passed = matched is not None
    return {
        "pass": passed,
        "value": val or None,
        "hint": None if passed else f"'{header}' 헤더가 {allowed} 중 하나여야 합니다.",
    }


def _eval_header_max_age_min(params: dict, ctx: dict) -> dict:
    min_seconds = int(params.get("min_seconds", 1))
    cc = _get_header(ctx, "cache-control").lower()
    if not cc:
        return {"pass": False, "value": None, "hint": "Cache-Control 헤더가 없습니다."}
    # no-cache/no-store 가 섞여도 max-age 가 설정돼 있으면 캐시 정책은 명시된 것으로 본다.
    # (예전에는 여기서 즉시 FAIL 처리해 max-age 값을 보지도 않았다)
    m = re.search(r"max-age\s*=\s*(\d+)", cc)
    if not m:
        return {"pass": False, "value": cc, "hint": "max-age 디렉티브가 없습니다."}
    age = int(m.group(1))
    passed = age >= min_seconds
    return {
        "pass": passed,
        "value": f"max-age={age}",
        "hint": None if passed else f"max-age={age} — {min_seconds}초 이상 필요",
    }


def _eval_header_no_value(params: dict, ctx: dict) -> dict:
    header = params.get("header", "")
    token = (params.get("token") or "").strip().lower()
    val = _get_header(ctx, header).lower()
    passed = bool(token) and token not in val
    return {
        "pass": passed,
        "value": val or "헤더 없음",
        "hint": None if passed else f"'{header}'에 '{token}'이 포함되어 있습니다.",
    }


def _eval_ttfb_under_ms(params: dict, ctx: dict) -> dict:
    max_ms = int(params.get("max_ms", 600))
    ttfb = ctx.get("page_data", {}).get("ttfb_ms")
    if ttfb is None:
        return {"pass": False, "value": None, "hint": "TTFB 측정 불가"}
    passed = ttfb < max_ms
    return {
        "pass": passed,
        "value": f"{ttfb}ms",
        "hint": None if passed else f"TTFB {ttfb}ms — {max_ms}ms 미만 필요",
    }


def _eval_noindex_absent(params: dict, ctx: dict) -> dict:
    """#17 — 색인 허용. meta robots 와 X-Robots-Tag 중 어느 쪽에도 noindex 가 없어야 통과.

    색인 허용 여부는 하나의 사실인데 예전에는 meta/헤더를 각각 채점해, meta 로만
    선언한 정상 구성이 헤더 항목에서 감점됐다(같은 것을 두 번 세는 문제).
    """
    token = (params.get("token") or "noindex").strip().lower()
    selector = params.get("selector") or "meta[name='robots' i]"
    header = params.get("header") or "x-robots-tag"

    found = []
    soup = ctx.get("soup")
    meta_val = ""
    if soup:
        try:
            el = soup.select_one(selector)
        except Exception:
            el = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
        if el:
            meta_val = (el.get("content") or "").lower()
            if token in meta_val:
                found.append(f"meta robots: {meta_val[:40]}")

    hdr_val = _get_header(ctx, header).lower()
    if token in hdr_val:
        found.append(f"{header}: {hdr_val[:40]}")

    if found:
        return {"pass": False, "value": " · ".join(found),
                "hint": f"'{token}' 선언으로 색인이 차단됩니다."}
    shown = []
    if meta_val:
        shown.append(f"meta={meta_val[:24]}")
    if hdr_val:
        shown.append(f"hdr={hdr_val[:24]}")
    return {"pass": True, "value": " · ".join(shown) or "선언 없음(기본 허용)", "hint": None}


def _eval_psi_metric(params: dict, ctx: dict) -> dict:
    """PSI 캐시의 지표를 임계값과 비교. 캐시 미보유 URL 은 N/A(pass=None)."""
    metric = params.get("metric", "server_response_time_ms")
    unit   = params.get("unit", "ms")
    try:
        max_v = float(params.get("max_value", 1800))
    except (TypeError, ValueError):
        return {"pass": False, "value": None, "hint": "max_value 설정 오류"}

    rec = ctx.get("psi")
    if not rec:
        return {"pass": None, "value": None,
                "hint": "PSI 미수집 — psi_collect.py 로 수집 후 평가됩니다."}
    if rec.get("error"):
        return {"pass": None, "value": None, "hint": f"PSI 수집 실패: {rec['error']}"}

    val = rec.get(metric)
    if val is None:
        return {"pass": None, "value": None, "hint": f"PSI 응답에 {metric} 없음"}

    passed = float(val) < max_v
    shown = f"{float(val):.3f}" if unit == "" else f"{round(float(val))}{unit}"
    hint = None if passed else f"{metric} {shown} — {round(max_v)}{unit} 미만 필요"
    # CrUX 지표는 URL 단위 데이터가 없으면 도메인 전체 값으로 대체된다 — 출처를 명시.
    if metric.startswith("crux_") and rec.get("crux_scope") == "origin":
        shown += " (도메인 평균)"
    return {"pass": passed, "value": shown, "hint": hint}


def _eval_psi_agentic_audit(params: dict, ctx: dict) -> dict:
    """agentic-browsing 개별 audit 의 score 가 임계 이상인지."""
    aid = params.get("audit_id", "agent-accessibility-tree")
    try:
        min_s = float(params.get("min_score", 1))
    except (TypeError, ValueError):
        min_s = 1.0

    rec = ctx.get("psi")
    if not rec:
        return {"pass": None, "value": None,
                "hint": "PSI 미수집 — psi_collect.py 로 수집 후 평가됩니다."}
    if rec.get("error"):
        return {"pass": None, "value": None, "hint": f"PSI 수집 실패: {rec['error']}"}

    score = ((rec.get("agentic") or {}).get("audits") or {}).get(aid)
    if score is None:
        na = ("대상 페이지가 WebMCP Origin Trial 토큰을 서빙하지 않아 평가 불가"
              if aid.startswith("webmcp") else f"audit '{aid}' 결과 없음")
        return {"pass": None, "value": None, "hint": na}

    passed = float(score) >= min_s
    return {
        "pass": passed,
        "value": f"score {float(score):.2f}",
        "hint": None if passed else f"{aid} score {float(score):.2f} — {min_s:.2f} 이상 필요",
    }


def _eval_http_protocol_min(params: dict, ctx: dict) -> dict:
    min_v = params.get("min_version", "HTTP/2").upper()
    actual = (ctx.get("page_data", {}).get("http_version") or "").upper()
    if not actual:
        return {"pass": False, "value": None, "hint": "프로토콜 정보 없음"}

    def _ver_num(v: str) -> float:
        m = re.match(r"HTTP/(\d+)(?:\.(\d+))?", v)
        if not m:
            return 0.0
        return float(m.group(1)) + (float(m.group(2)) / 10 if m.group(2) else 0)

    passed = _ver_num(actual) >= _ver_num(min_v)
    return {
        "pass": passed,
        "value": actual,
        "hint": None if passed else f"{actual} — {min_v} 이상 필요",
    }


def _eval_html_size_under_kb(params: dict, ctx: dict) -> dict:
    max_kb = float(params.get("max_kb", 100))
    size = ctx.get("page_data", {}).get("html_bytes")
    if size is None:
        return {"pass": False, "value": None, "hint": "HTML 크기 측정 불가"}
    kb = size / 1024
    passed = kb < max_kb
    return {
        "pass": passed,
        "value": f"{kb:.1f}KB",
        "hint": None if passed else f"{kb:.1f}KB — {max_kb}KB 미만 필요",
    }


def _eval_status_code_eq(params: dict, ctx: dict) -> dict:
    code = int(params.get("code", 200))
    actual = ctx.get("page_data", {}).get("http_status")
    if actual is None:
        return {"pass": False, "value": None, "hint": "status code 없음"}
    passed = actual == code
    return {
        "pass": passed,
        "value": f"HTTP {actual}",
        "hint": None if passed else f"HTTP {actual} — {code} 기대",
    }


# Soft 404 문구 — '없는 페이지'를 200 으로 서빙하는지 판별한다 (#42).
# 본문 길이로는 못 잡는다: LG 404 페이지는 추천 제품·검색창을 붙여 보일러플레이트를
# 걷어내도 본문이 2,400~3,200자다(2026-09-17 실측). 길이 임계값을 아무리 올려도
# 짧은 정상 페이지가 같이 걸린다. 문구를 직접 본다.
# 'nicht gefunden werden' 은 'Seite' 와 함께일 때만 — 단독으로는 트러블슈팅 본문
# ("einige Kanäle nicht gefunden werden", DE 2026-10-26)까지 잡는 오탐이었다.
_SOFT404_PHRASES = re.compile(
    r"(?:"
    r"page not found|page you(?:'re| are) looking for|page (?:does ?n[o']t|cannot be) (?:exist|found)|"
    r"we can(?:'t|not) find|sorry,? (?:the|this) page|404 error|error 404|"
    r"페이지를 찾을 수 없|찾으시는 페이지|존재하지 않는 페이지|"
    r"p[áa]gina no (?:encontrada|existe)|no se (?:encontr[óo]|ha encontrado) la p[áa]gina|"
    r"seite (?:nicht gefunden|wurde nicht gefunden)|seite[^.]{0,60}nicht gefunden werden|"
    r"p[áa]gina n[ãa]o (?:encontrada|existe|foi encontrada)|"
    r"kh[ôo]ng t[ìi]m th[ấa]y trang|trang kh[ôo]ng t[ồo]n t[ạa]i|"
    r"pagina niet gevonden|pagina (?:kan niet worden|is niet) gevonden|bestaat niet(?: meer)?"
    r")", re.I)

def _eval_soft_404_check(params: dict, ctx: dict) -> dict:
    min_len = int(params.get("min_text_length", 200))
    pd = ctx.get("page_data", {})
    status = pd.get("http_status")
    soup = ctx.get("soup")
    if status != 200:
        return {"pass": True, "value": f"HTTP {status} (Soft 404 검증 대상 아님)", "hint": None}
    if not soup:
        return {"pass": False, "value": None, "hint": "본문 파싱 실패"}
    # Soft 404 = 실제로는 없는 페이지인데 200 을 주는 것. 정직하게 404 를 주는
    # 페이지는 위에서 이미 '검증 대상 아님'으로 빠지고, #41 Status 가 따로 잡는다.
    # 판별은 문구로 한다 (사용자 결정 2026-09-17, 'B안').
    body = _visible_text(soup, strip_boilerplate=True).strip()
    m = _SOFT404_PHRASES.search(body)
    if m:
        return {"pass": False,
                "value": f"HTTP 200 · '{m.group(0)[:36]}'",
                "hint": f"200 응답인데 본문에 404 문구가 있습니다 — Soft 404"}
    # 길이는 보조 신호로만 쓴다(본문이 거의 없는 껍데기).
    if len(body) < min_len:
        return {"pass": False, "value": f"본문 {len(body)}자",
                "hint": f"본문 {len(body)}자 — 내용 없는 200 응답 ({min_len}자 미만)"}
    return {"pass": True, "value": f"본문 {len(body)}자", "hint": None}


# ── 신규 핸들러: Accessibility ──────────────────────────────────────────────

def _eval_landmark_count_min(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    require_main = (params.get("require_main", "yes") or "yes").lower() == "yes"
    min_landmarks = int(params.get("min_landmarks", 3))

    landmarks = ["main", "nav", "header", "footer", "article", "section", "aside"]
    counts = {tag: len(soup.find_all(tag)) for tag in landmarks}
    heading_count = len(soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]))
    total = sum(counts.values()) + heading_count

    # role="main" 도 랜드마크로 인정한다 — <div role="main"> 을 쓰는 템플릿이 있다.
    role_main = len(soup.find_all(attrs={"role": "main"}))
    main_ok = (counts["main"] + role_main >= 1) if require_main else True
    passed = main_ok and total >= min_landmarks
    if require_main and not main_ok:
        hint = f"main {counts['main']}개 · role=main {role_main}개 — main 랜드마크 필요"
    elif not passed:
        hint = f"헤딩 {heading_count} + 랜드마크 {sum(counts.values())} = {total} — 의미 구조 {min_landmarks}+ 필요"
    else:
        hint = None
    # <main> 유무는 value 에 남겨 둔다 — 점수에서 빼더라도 접근성 리포트에는 쓴다.
    return {
        "pass": passed,
        "value": (f"헤딩={heading_count}, 랜드마크={sum(counts.values())}, 합계={total}"
                  f", main={'O' if counts['main'] + role_main else 'X'}"),
        "hint": hint,
    }


def _content_headings(soup):
    """GNB·헤더·푸터·쿠키·브레드크럼을 뺀 본문 영역의 헤딩만 돌려준다 (#11).

    문서 전체를 훑으면 GNB 의 <h2> 나 푸터의 <h3> 가 섞인다. LG.com 은 헤더가
    본문보다 먼저 나오므로 첫 헤딩이 GNB 것이 되고, 뒤에 오는 본문 <h1> 이
    '역순'으로 잡혀 실제 구조와 무관하게 FAIL 이 난다.
    판정 대상은 사람이 읽는 본문이어야 한다 — _visible_text 와 같은 기준으로 자른다.
    """
    skip = set()
    for el in soup.find_all(_BOILERPLATE_TAGS):
        for d in el.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
            skip.add(id(d))
    for el in soup.find_all(attrs={"class": True}):
        blob = " ".join(el.get("class", [])).lower() + " " + (el.get("id") or "").lower()
        if any(h in blob for h in _BOILERPLATE_HINTS):
            for d in el.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
                skip.add(id(d))
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                skip.add(id(el))
    return [h for h in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
            if id(h) not in skip]


def _eval_heading_no_jump(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    headings = _content_headings(soup)
    levels = [int(h.name[1]) for h in headings]
    if not levels:
        return {"pass": False, "value": "본문 헤딩 없음", "hint": "본문 영역에 헤딩 태그가 없습니다."}
    # #11 완화: 레벨 건너뛰기(h1→h3 처럼 깊이로 점프)는 허용 — 실제 역순(reversed)만 실패.
    # 역순 = 첫 헤딩보다 얕은(상위) 레벨이 뒤에 등장 (예: h2…→h1 — 본문 제목이 하위 섹션 뒤).
    first = levels[0]
    inversions = sum(1 for lv in levels[1:] if lv < first)
    passed = inversions == 0
    return {
        "pass": passed,
        "value": f"{len(levels)}개 헤딩, 첫 레벨 h{first}, 역순 {inversions}건",
        "hint": None if passed else f"헤딩 역순 {inversions}건 — 첫 헤딩(h{first})보다 상위 레벨이 뒤에 등장",
    }


def _eval_aria_missing_ratio_max(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    max_ratio = float(params.get("max_ratio", 0.1))
    # GNB(<header> 안) 요소는 분자·분모 모두 제외 (2026-12-16 사용자 결정)
    exclude_gnb = str(params.get("exclude_gnb", "no")).lower() in ("yes", "true", "1")

    # hidden input, href 없는 anchor는 인터랙티브 요소가 아님 (#10)
    interactive = []
    for el in soup.find_all(["button", "input", "a"]):
        if el.name == "input" and (el.get("type") or "").lower() == "hidden":
            continue
        if el.name == "a" and not el.get("href"):
            continue
        if exclude_gnb and el.find_parent("header"):
            continue
        interactive.append(el)
    if not interactive:
        return {"pass": True, "value": "인터랙티브 요소 없음", "hint": None}

    missing = 0
    for el in interactive:
        if el.get("aria-label") or el.get("aria-labelledby") or el.get("title"):
            continue
        if el.name == "input" and (el.get("value") or "").strip():
            continue
        if el.find("img", alt=True):
            continue
        if el.get_text(strip=True):
            continue
        missing += 1

    ratio = missing / len(interactive)
    passed = ratio < max_ratio
    return {
        "pass": passed,
        "value": f"{missing}/{len(interactive)} 누락 ({ratio*100:.1f}%)",
        "hint": None if passed else f"누락 {ratio*100:.1f}% — {max_ratio*100:.0f}% 미만 필요",
    }


# ── 신규 핸들러: SEO / 콘텐츠 ──────────────────────────────────────────────

def _normalize_url_for_canonical(u: str) -> str:
    if not u:
        return ""
    p = urlparse(u)
    scheme = (p.scheme or "https").lower()
    netloc = p.netloc.lower()
    path = re.sub(r"/+", "/", p.path or "/").rstrip("/") or "/"
    return f"{scheme}://{netloc}{path}"


def _eval_canonical_self(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    current = ctx.get("current_url") or ctx.get("page_data", {}).get("final_url", "")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    el = soup.select_one("link[rel='canonical']")
    if not el or not el.get("href"):
        return {"pass": False, "value": None, "hint": "canonical 태그 없음"}
    href = el["href"]
    if href.startswith("/"):
        href = urljoin(current, href)

    # match 기준 (사용자 결정 2026-09-17: 'host' 로 완화)
    #   host — canonical 이 있고 같은 사이트를 가리키면 통과. 경로 차이는 묻지 않는다.
    #   path — 경로까지 정확히 일치해야 통과 (구 기준).
    # 어느 쪽이든 쿼리스트링·프래그먼트·트레일링 슬래시는 무시한다(_normalize 참조).
    #
    # 'host' 완화로 통과하게 되는 것: 9/16 실측 434건. 대부분 같은 제품군의 여러
    # 페이지가 대표 1개를 정본으로 선언한 형태다
    # (예: /in/.../commercial-dryer/cdt → canonical /in/.../commercial-dryer/rv1).
    # 사이트 운영상 의도된 정규화일 수 있어 감점하지 않기로 했다.
    # 여전히 FAIL 인 것: canonical 태그 자체가 없는 336건, 외부 도메인을 가리키는 경우.
    mode = str(params.get("match", "host")).lower()
    a, b = _normalize_url_for_canonical(href), _normalize_url_for_canonical(current)
    if mode == "path":
        passed = a == b
        hint = None if passed else f"canonical='{href}' ≠ 현재 URL"
    else:
        passed = urlparse(a).netloc == urlparse(b).netloc
        hint = None if passed else f"canonical='{href}' — 다른 도메인을 가리킵니다"
    return {"pass": passed, "value": href, "hint": hint}


def _eval_mixed_content_zero(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    current = ctx.get("current_url") or ctx.get("page_data", {}).get("final_url", "")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    if not current.startswith("https://"):
        return {"pass": True, "value": "HTTPS 페이지 아님 (검증 대상 외)", "hint": None}

    found = []
    for tag, attr in [("img", "src"), ("script", "src"), ("link", "href"),
                      ("iframe", "src"), ("audio", "src"), ("video", "src"),
                      ("source", "src")]:
        for el in soup.find_all(tag):
            v = (el.get(attr) or "").strip()
            if v.startswith("http://"):
                found.append(f"<{tag}>")
    passed = len(found) == 0
    return {
        "pass": passed,
        "value": f"{len(found)}개" if found else "0개",
        "hint": None if passed else f"http:// 리소스 {len(found)}개: {', '.join(found[:5])}",
    }


def _eval_render_blocking_zero(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    head = soup.find("head")
    if not head:
        return {"pass": True, "value": "head 없음", "hint": None}
    blocking = []
    for s in head.find_all("script"):
        if not s.get("src"):
            continue  # 인라인은 제외
        if s.has_attr("defer") or s.has_attr("async") or (s.get("type") or "").lower() == "module":
            continue
        blocking.append(s.get("src", "")[:60])
    passed = len(blocking) == 0
    return {
        "pass": passed,
        "value": f"{len(blocking)}개",
        "hint": None if passed else f"head 내 blocking script {len(blocking)}개",
    }


def _eval_og_required_pairs(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    raw = params.get("required", "")
    keys = [k.strip().lower() for k in (raw if isinstance(raw, str) else ",".join(raw)).split(",") if k.strip()]
    if not keys:
        return {"pass": False, "value": None, "hint": "필수 og 키 미지정"}

    found = {}
    for el in soup.find_all("meta"):
        prop = (el.get("property") or "").strip().lower()
        if prop.startswith("og:"):
            content = (el.get("content") or "").strip()
            if content:
                found[prop[3:]] = content[:80]

    missing = [k for k in keys if k not in found]
    passed = not missing
    return {
        "pass": passed,
        "value": f"{len(found)}개 og 메타 발견" if found else None,
        "hint": None if passed else f"누락: {', '.join(missing)}",
    }


# ── 신규 핸들러: AI Readiness ─────────────────────────────────────────────

def _walk_jsonld(data, type_lower: str, results: list, skip_within: frozenset = frozenset()):
    """JSON-LD 트리에서 @type 일치 노드 수집.

    skip_within: 이 타입(소문자) 노드의 하위는 훑지 않는다. 리뷰 위젯(Bazaarvoice)이 넣는
    Review 안의 고객 사진(ImageObject)·영상(VideoObject)을 페이지 콘텐츠의 이미지·영상
    스키마로 세지 않기 위함 (2026-10-26 — #26 통과 PDP 전부가 리뷰 사진이었음).
    """
    if isinstance(data, dict):
        t = data.get("@type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        tl = [str(x).lower() for x in types]
        if type_lower in tl:
            results.append(data)
        if skip_within and any(x in skip_within for x in tl):
            return
        for v in data.values():
            _walk_jsonld(v, type_lower, results, skip_within)
    elif isinstance(data, list):
        for item in data:
            _walk_jsonld(item, type_lower, results, skip_within)


def _has_dotted_path(node: dict, path: str) -> bool:
    cur = node
    for part in path.split("."):
        if isinstance(cur, list) and cur:
            cur = cur[0]  # 배열은 첫 원소로 검사
        if not isinstance(cur, dict):
            return False
        if part not in cur:
            return False
        cur = cur[part]
    if isinstance(cur, (str, list, dict)) and not cur:
        return False
    return cur is not None and cur != ""


def _has_any_path(node: dict, spec: str) -> bool:
    """'sku|mpn|gtin13' 처럼 | 로 묶인 대체 필드 중 하나라도 있으면 충족.

    schema.org 는 식별자(sku/mpn/gtin)·영상 주소(url/contentUrl/embedUrl)를 동등하게
    인정하는데 한 이름만 요구하면 표준 마크업을 누락으로 오판한다 (LG PDP 는 mpn 96%
    sku 0%, VideoObject 는 contentUrl 100% url 0% — 2026-10 감사 실측).
    """
    return any(_has_dotted_path(node, p.strip()) for p in spec.split("|") if p.strip())


def _eval_schema_required_fields(params: dict, ctx: dict) -> dict:
    """@type 노드에서 필수 필드 존재를 확인. 필드는 | 로 대체 이름을 묶을 수 있다.

    alt_types: 동등하게 인정할 대체 타입(쉼표 구분). 예) Product ↔ ProductGroup.
      ProductGroup 은 색상/용량 변형이 있는 제품에 쓰는 schema.org 표준 타입으로,
      실제 제품 정보가 variant_field(기본 hasVariant) 배열 안에 들어간다. 이걸
      인정하지 않으면 정상 마크업을 '노드 없음'으로 오판한다 (LG US 액세서리 12건).
    """
    raw = ctx.get("jsonld_raw") or []
    type_name = (params.get("type") or "").strip()
    fields_raw = params.get("fields", "")
    fields = [f.strip() for f in (fields_raw if isinstance(fields_raw, str) else ",".join(fields_raw)).split(",") if f.strip()]
    if not type_name or not fields:
        return {"pass": False, "value": None, "hint": "type 또는 fields 미지정"}

    alt_types = [t.strip() for t in (params.get("alt_types") or "").split(",") if t.strip()]
    variant_field = params.get("variant_field") or "hasVariant"
    skip = frozenset(t.strip().lower() for t in (params.get("exclude_within") or "").split(",") if t.strip())

    nodes: list = []
    for d in raw:
        _walk_jsonld(d, type_name.lower(), nodes, skip)

    # 대체 타입 노드는 자신 + 변형(variant)을 합쳐 후보로 만든다.
    alt_hit = []
    for at in alt_types:
        found: list = []
        for d in raw:
            _walk_jsonld(d, at.lower(), found, skip)
        for node in found:
            variants = node.get(variant_field)
            if isinstance(variants, dict):
                variants = [variants]
            if isinstance(variants, list) and variants:
                for v in variants:
                    if isinstance(v, dict):
                        alt_hit.append({**node, **v})
            else:
                alt_hit.append(node)

    candidates = nodes + alt_hit
    if not candidates:
        label = "/".join([type_name] + alt_types)
        return {"pass": False, "value": None, "hint": f"@type='{label}' 노드 없음"}

    last_missing = fields
    for node in candidates:
        missing = [f for f in fields if not _has_any_path(node, f)]
        if not missing:
            src = type_name if node in nodes else "/".join(alt_types)
            return {"pass": True, "value": f"@type={src} 필수 필드 OK", "hint": None}
        last_missing = missing

    return {
        "pass": False,
        "value": f"@type 후보 {len(candidates)}개",
        "hint": f"필수 필드 누락: {', '.join(last_missing)}",
    }


_DEF_PATTERN = re.compile(
    r"(?:[가-힣A-Za-z0-9_]+(?:는|은|란|이란|이라는)\s+[가-힣A-Za-z0-9_,\s]+(?:이다|입니다|를 말한다|을 말한다))"
)

_NON_VISIBLE_TAGS = ("script", "style", "noscript", "svg", "path", "title")


def _eval_schema_for_page_type(params: dict, ctx: dict) -> dict:
    """페이지 타입에 정의된 expected_schemas (+선택 recommended_schemas)가 JSON-LD에 모두 있는지."""
    page_type = ctx.get("page_type") or {}
    expected = [s for s in (page_type.get("expected_schemas") or [])]
    if params.get("include_recommended", "no").lower() in ("yes", "true", "1"):
        expected = expected + [s for s in (page_type.get("recommended_schemas") or [])]

    pt_id = page_type.get("id", "unknown")
    if not expected:
        return {
            "pass": True,
            "value": f"{pt_id}: 검증할 expected_schemas 없음 (자동 PASS)",
            "hint": None,
        }

    jsonld_types = ctx.get("jsonld_types", set())
    expected_lower = [s.lower() for s in expected]
    found   = [s for s, sl in zip(expected, expected_lower) if sl in jsonld_types]
    missing = [s for s, sl in zip(expected, expected_lower) if sl not in jsonld_types]

    if missing:
        return {
            "pass":  False,
            "value": f"page_type={pt_id} / 발견 {found or '없음'} / 누락 {missing}",
            "hint":  f"이 페이지 타입({pt_id})에서 기대되는 schema {missing}가 JSON-LD에 없음",
        }
    return {
        "pass":  True,
        "value": f"page_type={pt_id} / 모든 expected_schemas 발견: {found}",
        "hint":  None,
    }


# 본문 밀도 측정에서 빼는 보일러플레이트. GNB/푸터/쿠키 배너가 분모를 부풀려
# 인용 밀도(#36)를 실제보다 낮게 만든다.
_BOILERPLATE_TAGS = ("nav", "header", "footer")
_BOILERPLATE_HINTS = ("gnb", "lnb", "global-nav", "site-header", "site-footer",
                      "cookie", "skip-to", "skiptocontent", "breadcrumb",
                      # PDP 스티키 바·탭 네비 — 제품명을 <h2> 로 중복 표기해 본문 <h1>
                      # 보다 먼저 나온다. 그 탓에 US 외 9개국 PDP 의 #11 이 0.5~4.8%
                      # 로 떨어졌다(실패 근거가 전부 «첫 레벨 h2, 역순 1건»).
                      # c-tabs 의 <h2>Specs</h2> 도 섹션 제목이 아니라 탭 버튼이다.
                      "info-sticky", "sticky", "c-tabs", "tab-list", "anchor-inner",
                      # 전 페이지 공통 프로모 스트립 — NL 실측(2026-09-30): "LG Member
                      # 2% korting"·"gratis verzending" 배너가 전 페이지에 붙어 #36 이
                      # 페이지당 5~7건 공짜 매칭(트러블슈팅 100% 허수). UK 99% 도 동류 의심.
                      "notification-banner",
                      # 카루셀 이전/다음 버튼의 sr-only 라벨이 본문 문장에 섞인다
                      "carousel-controls", "sr-only",
                      # 숨은 모달/다이얼로그 — US help-library 전 페이지의 브라우저 지원
                      # 안내 모달("LG.com utilizes responsive design…")이 본문 첫 문장으로
                      # 잡혀 #33 모델 탐색이 67/100 페이지를 허위 통과시켰다(2026-10-19).
                      "modal", "dialog")


def _visible_text(soup, strip_boilerplate: bool = False) -> str:
    """script/style 등 비가시 태그와 HTML 주석을 제외한 본문 텍스트 (#12).

    HTML 주석은 Comment 노드라 태그 이름 필터에 걸리지 않는다 — 걸러내지 않으면
    CSS/JS 주석과 skip-to-content 마크업이 본문으로 새어 들어와 문장 수와
    인용 밀도를 왜곡한다.
    """
    from bs4.element import PreformattedString
    skip = set()
    if strip_boilerplate:
        for el in soup.find_all(_BOILERPLATE_TAGS):
            skip.add(id(el))
        for el in soup.find_all(attrs={"class": True}):
            blob = " ".join(el.get("class", [])).lower() + " " + (el.get("id") or "").lower()
            if any(h in blob for h in _BOILERPLATE_HINTS):
                skip.add(id(el))

    parts = []
    for s in soup.find_all(string=True):
        # 주석뿐 아니라 doctype·CDATA 도 PreformattedString — doctype 의 'html' 이
        # <title> 과 이어 붙어 모든 페이지에 가짜 첫 문장을 만들었다(2026-10-17 판정).
        if isinstance(s, PreformattedString):
            continue
        par = s.parent
        if par and par.name in _NON_VISIBLE_TAGS:
            continue
        if skip:
            p2, drop = par, False
            while p2 is not None:
                if id(p2) in skip:
                    drop = True
                    break
                p2 = p2.parent
            if drop:
                continue
        parts.append(str(s))
    return " ".join(p.strip() for p in parts if p.strip())


def _next_pdp_overview(soup) -> str:
    """US PDP(Next.js) 기능 소개 본문 — 화면 DOM 에 없고 __NEXT_DATA__ 의
    cmsProductData.overview_feature_tab 를 JS 가 그린다. DOM 만 보면 US PDP 본문은
    상단 핵심기능 블록·각주뿐이라 #33·#36 이 기능 소개를 못 봤다
    (2026-11-12 실측, 11월 US PDP #36 30/499). 템플릿이 둘이다 — feature_tab 의
    headline + 리치텍스트 body(모니터·TV 등), tab_collection…bynder_accordion 의
    HTML title·body(냉장고·세탁기 등). 그래서 경로를 고정하지 않고 그 아래 headline·
    title·body 를 모은다. media(이미지 메타)는 제외, 각주 위첨자는 뺀다. HTML 이 아닌
    title 은 CMS 관리명("Monitor-25G590B-B-features-…")이라 쓰지 않는다.
    번들·세트(모니터 컬렉션·사운드 스위트·주방 패키지·세탁 세트)는 구성 제품마다
    productData.packageProducts.relatedItemOptions[].entries[].overview_feature_tab 에 있다.
    다른 페이지·국가는 빈 문자열."""
    import json as _json
    tag = soup.find("script", id="__NEXT_DATA__")
    if not tag or not tag.string or "overview_feature_tab" not in tag.string:
        return ""
    try:
        pp = _json.loads(tag.string)["props"]["pageProps"]
        tabs = list((pp.get("cmsProductData") or {}).get("overview_feature_tab") or [])
        pkg = (pp.get("productData") or {}).get("packageProducts") or {}
        for opt in pkg.get("relatedItemOptions") or []:
            for ent in (opt.get("entries") or []) if isinstance(opt, dict) else []:
                if isinstance(ent, dict):
                    tabs += ent.get("overview_feature_tab") or []
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""

    def rich(node):
        if isinstance(node, list):
            return "".join(rich(c) for c in node)
        if not isinstance(node, dict):
            return ""
        if node.get("superscript"):  # 각주 번호 — 뒤 공백까지 들고 있어 빈칸으로 바꾼다
            return " "
        if isinstance(node.get("text"), str):
            return node["text"]
        inner = rich(node.get("children") or [])
        return inner + "\n\n" if node.get("type") in ("p", "li", "h2", "h3", "h4") else inner

    def html(text):
        frag = BeautifulSoup(text, "html.parser")
        for sup in frag.find_all("sup"):
            sup.replace_with(" ")
        for blk in frag.find_all(["p", "li", "h2", "h3", "h4", "br"]):
            blk.append("\n\n")
        return frag.get_text()

    parts = []

    def walk(x):
        if isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k == "media":
                    continue
                if k in ("headline", "title", "body") and isinstance(v, str) and v.strip():
                    if k == "title" and "<" not in v:
                        continue
                    parts.extend(html(v).split("\n\n"))
                elif k == "body" and isinstance(v, dict):
                    parts.extend(rich(v).split("\n\n"))
                else:
                    walk(v)

    walk(tabs)
    parts = [re.sub(r"[ \t]{2,}", " ", re.sub(r"[¹²³⁰⁴-⁹]+", "", x)).strip() for x in parts]
    return "\n\n".join(dict.fromkeys(x for x in parts if x))


def _content_text(soup) -> str:
    """#33·#36 문장 추출용 본문 — 보일러플레이트 뺀 화면 텍스트 + US PDP 기능 소개."""
    text = _visible_text(soup, strip_boilerplate=True)
    extra = _next_pdp_overview(soup)
    return f"{text}\n\n{extra}" if extra else text


def _eval_definition_pattern_min(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    min_count = int(params.get("min_count", 1))

    dfn_count = len(soup.find_all(["dfn", "abbr"]))
    text = _content_text(soup)
    # 문장 단위로 보고 약관·결제·상표 고지 문장은 뺀다. 'PayPal Credit is a regulated
    # credit agreement' 같은 고지문이 정의문 패턴에 걸려 #33 오탐의 대부분을 차지했다.
    # 같은 문장이 Shadow DOM 과 일반 DOM 양쪽에서 추출돼 두 번 세어지는 일이 있어 중복을 걷어낸다.
    sentences = list(dict.fromkeys(x for x in re.split(r"(?<=[.!?。\n])\s+", text) if not _CITABLE_NOISE.search(x)))
    matched = [x for x in sentences if any(m.group(0).split()[0].lower() not in _DEF_DEMONSTRATIVES
                                           for p in _DEF_PATTERNS_MULTI for m in p.finditer(x))]
    pattern_count = sum(1 for x in sentences for p in _DEF_PATTERNS_MULTI for m in p.finditer(x)
                        if m.group(0).split()[0].lower() not in _DEF_DEMONSTRATIVES)
    total = dfn_count + pattern_count
    if params.get("_return_sentences"):
        return {"dfn": dfn_count, "matched": matched, "sentences": sentences}
    passed = total >= min_count
    return {
        "pass": passed,
        "value": f"dfn/abbr {dfn_count}개 + 패턴 {pattern_count}건",
        "hint": None if passed else f"정의문 {total}건 — {min_count}건 이상 필요",
    }


# 인용 가능 문장 패턴 — 감사 대상이 영어·스페인어·독일어·포르투갈어·베트남어라
# 한국어 전용 패턴(\d+년, \d+배, "에 따르면")은 어디서도 매칭되지 않았다.
# 숫자·단위·출처 표현을 다국어로 확장한다.
_CITABLE_PATTERNS = [
    re.compile(r"\d+(?:[.,]\d+)?\s*%"),                          # 퍼센트 (전 언어 공통)
    re.compile(r"[$€£¥₩]\s?[\d,.]+"),                             # 통화
    re.compile(r"\b(?:19|20)\d{2}\b"),                           # 연도 (숫자 표기)
    re.compile(r"\d{4}\s*년"),                                    # 연도 (한국어)
    # 1,000 이상 큰 수 — 자릿수 구분자가 있거나 4자리 이상인 것만.
    # 기존 \b\d[\d.,]{2,}\b 는 '1.2' '3,5' 같은 소수·목록번호까지 잡아
    # 18패턴 중 최다 적중(949건)인데 예시 문장에 숫자가 안 보이는 수준이었다.
    re.compile(r"\b\d{1,3}(?:[.,]\d{3})+\b|\b\d{4,}\b"),
    # 배수 — x2 / 2x / 2 times / veces / mal / vezes / lần / keer(nl)
    re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:x|배|times|veces|mal|fach|vezes|vees|keer|lần)\b", re.I),
    # 대규모 수 — million/billion/millón/millones/Millionen/milhões/triệu/tỷ
    re.compile(r"\d+(?:[.,]\d+)?\s*(?:만|억|천만|million|billion|mill[oó]n(?:es)?|"
               r"Millionen|Milliarden|milh[oõ]es|bilh[oõ]es|miljoen|miljard|tri[eệ]u|t[yỷ])\b", re.I),
    # 단위 — 물리량/전기/디스플레이
    # 끝은 \b 가 아니라 (?!\w) — 인치 축약(34")처럼 비단어 문자로 끝나는 단위 뒤에는
    # \b 가 성립하지 않아 '32" UHD' 가 안 잡혔다 (2026-09-20, US PDP 실측).
    re.compile(r"\d+(?:[.,]\d+)?\s*(?:kg|g|km|cm|mm|m²|°C|℃|°F|GB|TB|MB|kWh|W|V|Hz|"
               r"nits|ppi|dB|inch(?:es)?|\"|″|L|ml|rpm|BTU)(?!\w)", re.I),
    # 출처 표현 — according to / según / laut / segundo / theo
    re.compile(r"(?:에 따르면|보고서에 따르면|연구에 따르면|조사에 따르면|"
               r"according to|based on (?:a|the) (?:study|report|survey)|"
               r"seg[uú]n|de acuerdo con|laut|zufolge|segundo (?:o|a|um|uma)|"
               r"theo (?:báo cáo|nghiên cứu)|volgens (?:een )?(?:onderzoek|rapport|studie))", re.I),
    # 순위/최초 표현 + 숫자 — world's first, No.1, top 3
    re.compile(r"\b(?:world'?s first|first[- ]ever|no\.?\s?1|n[.º°]\s?1|top\s?\d+|"
               r"primer[oa]?|erste[rns]?|primeiro|đầu tiên)\b", re.I),
    # ── 2026-09-17 추가 ────────────────────────────────────────────────────
    # 해상도·화면비 — 1920x1080, 16:9, 3840 × 2160
    re.compile(r"\b\d{3,5}\s*[x×*]\s*\d{3,5}\b|\b\d{1,2}\s*:\s*\d{1,2}\b"),
    # 평점 — 4.5/5, 4.5 stars, ★4.5, 4,5 estrellas
    re.compile(r"\b\d(?:[.,]\d)?\s*(?:/\s*[510]|stars?|별점|estrellas?|Sterne|estrelas|sao)\b|★\s*\d", re.I),
    # 용량·규격 단위 (기존 단위 목록 보완) — cu. ft., sq ft, mAh, Wh, Mbps, ms, fps, K
    re.compile(r"\d+(?:[.,]\d+)?\s*(?:cu\.?\s?ft|sq\.?\s?ft|ft|mAh|Wh|Mbps|Gbps|ms|fps|K\b|"
               r"lbs?|oz|pt|qt|gal|㎡|평|인치|리터)\b", re.I),
    # 기간·주기 — 10-year warranty, 24 months, 5년 보증, 2 semanas
    re.compile(r"\b\d+(?:[-\s])?(?:year|month|week|day|hour|hr|min|second)s?\b|"
               r"\d+\s*(?:년|개월|주|일|시간|분|초)\b|"
               r"\b\d+\s*(?:años?|meses|semanas?|Jahre?|Monate|anos|meses|jaar|maanden|weken|năm|tháng)\b", re.I),
    # 인증·표준 — ISO 9001, ENERGY STAR, IP68, HDR10, Dolby Atmos 등 규격 식별자
    re.compile(r"\b(?:ISO|IEC|EN|ANSI|ASTM|IP)\s?\d{2,5}\b|"
               r"\b(?:ENERGY\s?STAR|EPEAT|TÜV|UL|CE|RoHS|Wi-?Fi\s?\d|Bluetooth\s?\d(?:\.\d)?|"
               r"HDMI\s?\d(?:\.\d)?|USB\s?\d(?:\.\d)?|HDR\s?\d+\+?|"
               # 가전·AV 제3자 인증/업계 표준 확장 (2026-09-20). LG 자사 기술명(ThinQ 등)은
               # 전 페이지에 있어 변별력을 없애므로 넣지 않는다. 실측: 인증 언급 페이지는
               # 대부분 이미 통과 중이라 점수 영향은 없고 카운트 충실도 개선이 목적.
               r"Dolby\s?(?:Vision|Atmos)|DTS(?::X)?|IMAX\s?Enhanced|THX|"
               r"FreeSync(?:\s?Premium(?:\s?Pro)?)?|G-?SYNC|VESA|DisplayHDR|ClearMR|Eyesafe|"
               r"NSF|CSA|ETL|Intertek|SGS|Quiet\s?Mark|Allergy\s?UK|"
               r"PROCEL|Inmetro|ISEER|eARC|VRR|ALLM|Energy\s?Rating)\b", re.I),
    # 비교·증감 표현 + 숫자 — up to 30%, reduces by 2x, ~보다 40% 빠른
    re.compile(r"\b(?:up to|as much as|over|more than|less than|reduces?|increases?|saves?|"
               r"hasta|m[aá]s de|bis zu|mehr als|at[eé]|mais de|l[eê]n t[ớo]i|h[ơo]n)\s+"
               r"[^.!?]{0,20}\d", re.I),
    re.compile(r"\d+(?:[.,]\d+)?\s*%?\s*(?:더|이상|미만|절감|향상|증가|감소|빠른|넓은|가벼운)"),
    # 수상·선정 — CES Innovation Award 2025, iF Design Award
    re.compile(r"\b(?:CES|iF|Red\s?Dot|IDEA|Good\s?Design|EISA|IFA)\b[^.!?]{0,40}"
               r"\b(?:award|winner|honou?ree|수상|선정|Preis|premio|pr[eê]mio)\b", re.I),
    # ── E-E-A-T 확장 4패턴 (2026-09-20) ─────────────────────────────────────
    # 숫자 없는 검증·권위 서술도 인용 가치가 있다. 코퍼스(양성 27/음성 23) 게이트와
    # 실측 게이트를 통과한 패턴만 등재 — 방법론: docs/citable-pattern-methodology.md
    # 'designed to'·'engineered for' 류는 마케팅 플러프라 제외(음성 코퍼스로 검증).
    # 경험(E) — 실측·시험 수행 서술: "Probado por Intertek"(ES 세탁기 각주 실측 확인)
    re.compile(
        r"(?:\b(?:we|our team)\s+(?:tested|measured|found|observed)\b|"
        r"\bin (?:our|the) (?:tests?|testing|lab)\b|"
        r"\b(?:lab|laboratory|field|real[- ]world)[- ]?tested\b|"
        r"\btested (?:by|under|against|in accordance|according to|for \d)|"
        r"\bindependently (?:tested|verified|certified)\b|"
        r"\bthird[- ]party (?:tested|verified|certified)\b|"
        r"\b(?:getestet|geprüft)\s+(?:von|nach|unter|durch)\b|\bunabhängig geprüft\b|"
        r"\bprobado (?:por|en|bajo|conforme|según)\b|\bverificado por\b|"
        r"\btestado (?:por|em|sob|conforme|de acordo)\b|\bcomprovado por\b|"
        r"\bđược (?:kiểm nghiệm|thử nghiệm|kiểm chứng)\b|"
        r"\bgetest (?:door|volgens|onder)\b|\bonafhankelijk getest\b|"
        r"시험 결과|테스트 결과|실험 결과|검증(?:됐|되었|된))", re.I),
    # 전문성(X) — 특허·공동 개발 (사실 확인 가능한 주장만)
    re.compile(
        r"(?:\bpatented\b|\bpatent[- ]pending\b|\bpatentiert\b|\bpatentad[oa]\b|"
        r"\bpatentead[oa]\b|\bđược cấp bằng sáng chế\b|특허|"
        r"\bdeveloped (?:with|in (?:collaboration|partnership) with)\b|"
        r"\bco[- ]developed with\b|\bentwickelt mit\b|"
        r"\bdesarrollad[oa] (?:con|en colaboración)\b|\bdesenvolvid[oa] (?:com|em parceria)\b)", re.I),
    # 권위(A) — 전문가·기관 추천, 연구 인용
    re.compile(
        r"(?:\brecommended by\s+(?:\w+\s+){0,2}?(?:experts?|professionals?|dermatologists?|"
        r"pediatricians?|chefs?|doctors?|specialists?|institutes?)\b|"
        r"\btrusted by\b|\bofficial partner\b|\boffizieller Partner\b|"
        r"\bsocio oficial\b|\bparceiro oficial\b|"
        r"\bempfohlen von\b|\brecomendado por\b|\bkhuyên dùng\b|전문가 추천|"
        r"\b(?:research|studies|a study)\s+(?:shows?|found|confirms?|demonstrates?)\b|"
        r"\b(?:laut|según|segundo)\s+(?:einer\s+)?(?:Studie|estudio|estudo)\b|"
        r"연구 결과|연구에 따르면)", re.I),
    # 신뢰(T) — 임상·과학적 입증
    re.compile(
        r"(?:\bclinically (?:proven|tested)\b|\bscientifically (?:proven|tested)\b|"
        r"\bproven to (?:reduce|remove|kill|eliminate|improve|prevent)\b|"
        r"\bdermatologist[- ](?:tested|recommended|approved)\b|"
        r"\bklinisch (?:getestet|geprüft|erwiesen)\b|"
        r"\bcl[íi]nicamente (?:probado|comprobado|demostrado)\b|"
        r"\bclinicamente (?:testado|comprovado)\b|"
        r"\bđược chứng minh (?:lâm sàng|khoa học)\b|임상적으로 입증|과학적으로 입증)", re.I),
]

# 정의문 패턴 — "X는 Y이다" 한국어 문법만 보던 것을 다국어로 확장.
# 독일어·스페인어·포르투갈어 '기본형'(계사 ist ein / es la / é a)은 2026-09-19 제거했다.
# 계사는 어디에나 나와 'Im letzten Zimmer ist ein' · 'Cuál es la' 같은 일반 문장을
# 정의문으로 잡았다. 확장형(steht für·se define como·trata-se de)과 질문형·약어정의는 유지.
# 지시대명사 주어는 정의가 아니다 — 'Đây là một cách…'(이것은 ~한 방법이다)
_DEF_DEMONSTRATIVES = {"this", "that", "it", "these", "those", "there", "here", "đây", "đó", "này",
                       "esto", "eso", "esta", "este", "das", "dies", "es", "isso", "isto", "dit", "dat"}

_DEF_PATTERNS_MULTI = [
    _DEF_PATTERN,
    # 영어: X is/are/refers to/means/stands for a|the ...
    re.compile(r"\b[A-Z][\w+\-]{1,30}(?:\s+[\w+\-]{1,20}){0,4}\s+"
               r"(?:is|are|refers? to|means?|stands for|is defined as|is known as)\s+"
               r"(?:a|an|the|one of|the process|a type)\b"),
    # 베트남어: X là một|các ...
    re.compile(r"\b[A-ZĐÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĨŨƠƯ][\w\-]{1,30}(?:\s+[\w\-]{1,20}){0,4}\s+"
               r"(?:là|nghĩa là)\s+(?:một|các|kiểu|loại)\b", re.I),
    # ── 2026-09-17 보강 ────────────────────────────────────────────────────
    # 한국어 추가 서술형 — ~를 의미한다 / 가리킨다 / 뜻한다 / 의 약자 / 로 정의된다
    re.compile(r"[가-힣A-Za-z0-9_]+(?:는|은|란|이란|이라는|라고 하는)\s+[가-힣A-Za-z0-9_,\s]{2,60}"
               r"(?:를 의미한다|을 의미한다|를 가리킨다|을 가리킨다|를 뜻한다|을 뜻한다|"
               r"라고 한다|로 정의된다|으로 정의된다|의 약자이다|의 줄임말이다)"),
    # 영어 — can be defined as / describes / denotes / consists of / is short for / also known as
    re.compile(r"\b[A-Z][\w+\-]{1,30}(?:\s+[\w+\-]{1,20}){0,4}\s+"
               r"(?:can be defined as|is also known as|are also known as|is short for|"
               r"describes?|denotes?|consists? of|comprises?|is a type of|are a type of|"
               r"is the term for|is what)\b"),
    # 영어 동격 — X, also called Y, ... / X (also known as Y)
    re.compile(r"\b[A-Z][\w+\-]{1,30}\s*[,(]\s*(?:also (?:called|known as|referred to as)|"
               r"or simply|a\.k\.a\.?)\s+", re.I),
    # 스페인어 — se define como / se conoce como / consiste en / es un tipo de
    re.compile(r"\b[A-ZÁÉÍÓÚÑ][\wáéíóúñ+\-]{1,30}(?:\s+[\wáéíóúñ\-]{1,20}){0,4}\s+"
               r"(?:se define como|se conoce como|consiste en|es un tipo de|"
               r"hace referencia a|se trata de)\b", re.I),
    # 독일어 — wird als ... bezeichnet / steht für / besteht aus / handelt es sich um
    re.compile(r"\b[A-ZÄÖÜ][\wäöüß+\-]{1,30}(?:\s+[\wäöüß\-]{1,20}){0,4}\s+"
               r"(?:wird als|werden als|steht für|stehen für|besteht aus|bestehen aus|"
               r"handelt es sich um|versteht man)\b", re.I),
    # 포르투갈어 — é um tipo de / consiste em / é conhecido como / trata-se de
    re.compile(r"\b[A-ZÁÂÃÉÊÍÓÔÕÚÇ][\wáâãéêíóôõúç+\-]{1,30}(?:\s+[\wáâãéêíóôõúç\-]{1,20}){0,4}\s+"
               r"(?:é um tipo de|consiste em|é conhecid[oa] como|trata-se de|"
               r"designa|corresponde a)\b", re.I),
    # 베트남어 — được gọi là / được định nghĩa là / viết tắt của / bao gồm
    re.compile(r"\b[A-ZĐÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĨŨƠƯ][\w\-]{1,30}(?:\s+[\w\-]{1,20}){0,4}\s+"
               r"(?:được gọi là|được định nghĩa là|viết tắt của|bao gồm|tức là)\b", re.I),
    # 네덜란드어 — betekent / staat voor / wordt gedefinieerd als / bestaat uit
    # 계사 기본형(is een)은 de/es/pt 와 같은 이유로 제외 — 일반 문장 오탐.
    re.compile(r"\b[A-Z][\w+\-]{1,30}(?:\s+[\w\-]{1,20}){0,4}\s+"
               r"(?:betekent|staat voor|staan voor|wordt gedefinieerd als|"
               r"bestaat uit|is een (?:type|soort)|wordt ook wel|verwijst naar)\b", re.I),
    # 약어 정의 — HDR (High Dynamic Range) / OLED stands for ...
    re.compile(r"\b[A-Z]{2,6}\s*\(\s*[A-Z][\w\-]+(?:\s+[\w\-]+){1,5}\s*\)"),
    # dfn/용어 정의 문형 — "What is X?" 바로 뒤 문장은 정의로 본다
    re.compile(r"\b(?:What (?:is|are)|Was ist|¿?Qué es|O que é|Wat (?:is|zijn)|X là gì)\b[^?]{2,60}\?", re.I),
]


# 인용 가치가 없는데 숫자 패턴에 걸리는 문장 (#36). 독일 사이트의 PayPal 할부
# 안내 블록이 통화·퍼센트·기간·큰수 패턴에 동시에 걸려 한 페이지에서 수십 건을
# 만들어냈다(2026-09-17 실측: 퍼센트 253건 중 다수가 '0% Finanzierung').
# 저작권 표기·약관·가격표도 같은 이유로 뺀다.
_CITABLE_NOISE = re.compile(
    r"(?:"
    r"copyright|©|all rights reserved|"
    r"paypal|klarna|finanzierung|kalkulationsbeispiel|laufzeit|bestellwert|"
    r"financ(?:ing|iaci[óo]n|iamento)|parcelamento|installment|"
    r"\bin3\b|betaal in \d|betalen met|0% rente|betaalvoorwaarden|achteraf betalen|"
    r"terms (?:and|&) conditions|allgemeine gesch[äa]ftsbedingungen|"
    r"t[ée]rminos y condiciones|termos e condi[çc][õo]es|"
    r"cookie|privacy policy|datenschutz|pol[íi]tica de privacidad|"
    # 2026-10-17 판정 반영 — 무이자·쿠폰·할부(vi)·할인·연락처·공유 UI·상표 고지
    r"\b0\s?%\s*(?:interest|apr|intereses|inter[eé]s|juros|zinsen)|interest[- ]free|"
    r"\bcoupons?\b|cup[oó]n(?:es)?|cupom|gutschein|voucher|"
    r"tr[aả] g[oó]p|\bt[aặ]ng\b[^.]{0,80}tr[iị] gi[aá]|gi[aả]m gi[aá]|"
    r"\d+\s?%\s*(?:de\s+)?(?:descuento|desconto|rabatt|off)\b|\bdto\b|[$€£]\s?[\d.,]+\s*off\b|"
    r"[\w.+-]+@[\w-]+\.[a-z]{2,}|media contacts?|for immediate release|"
    r"share (?:this )?content|comparte este contenido|compartilh|javascript|"
    r"\btrademarks?\b|marcas? registradas?|warenzeichen|"
    r"약관|개인정보|저작권"
    r")", re.I)

def _citable_min_count(params: dict, ctx: dict):
    """#36 최소 개수. 페이지 타입별 예외(min_count_by_type)가 있으면 그 값을 쓴다.

    기본 5개는 PDP·에디토리얼 아티클처럼 긴 본문을 전제로 한 값이다. 트러블슈팅은
    증상·원인·해결책 세 요소로 끝나는 짧은 콘텐츠고, PLP 는 카테고리 설명문 몇 줄이
    전부라 같은 잣대를 대면 콘텐츠가 있어도 떨어진다 → 둘은 3개(사용자 결정 2026-10-26,
    10월 감사부터 적용). 형식 "support_troubleshoot:3,plp:3". 없으면 min_count.
    """
    mc = params.get("min_count")
    pt = ((ctx.get("page_type") or {}).get("id") if isinstance(ctx.get("page_type"), dict) else ctx.get("page_type"))
    by_type = str(params.get("min_count_by_type") or "").strip()
    if pt and by_type:
        for part in by_type.split(","):
            if ":" in part:
                k, v = part.split(":", 1)
                if k.strip() == pt and v.strip().isdigit():
                    return int(v.strip())
    return mc


def _eval_citable_density_min(params: dict, ctx: dict) -> dict:
    """인용 가능 문장을 센다.

    min_count 가 있으면 절대 개수로, 없으면 기존대로 비율(min_ratio)로 판정한다.
    개수 기준으로 옮긴 이유(사용자 결정 2026-09-17): 비율은 본문이 길수록 불리하다.
    문서가 길다고 인용 가치가 떨어지는 게 아닌데, 긴 서포트 문서가 짧은 PLP 보다
    낮게 나왔다. AI 가 인용할 문장이 몇 개 있느냐가 실제로 보려던 것이다.
    """
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}

    # GNB/푸터가 분모를 부풀려 밀도를 낮추므로 보일러플레이트를 제외한다
    text = _content_text(soup)
    sentences = list(dict.fromkeys(s for s in re.split(r"(?<=[.!?。\n])\s+", text) if len(s.strip()) > 5))
    if not sentences:
        return {"pass": False, "value": "문장 없음", "hint": "분석할 문장이 없습니다."}
    if str(params.get("skip_noise", "yes")).lower() not in ("no", "false", "0"):
        sentences = [x for x in sentences if not _CITABLE_NOISE.search(x)]
        if not sentences:
            return {"pass": False, "value": "본문 없음(노이즈만)", "hint": "인용 가능 문장이 없습니다."}
    candidates = [s for s in sentences if any(p.search(s) for p in _CITABLE_PATTERNS)]
    if params.get("_return_sentences"):
        return {"candidates": candidates, "sentences": sentences}
    citable = len(candidates)
    ratio = citable / len(sentences)
    value = f"{citable}/{len(sentences)} ({ratio*100:.1f}%)"

    min_count = _citable_min_count(params, ctx)
    if min_count not in (None, "", 0):
        min_count = int(min_count)
        passed = citable >= min_count
        return {"pass": passed, "value": value,
                "hint": None if passed else f"인용 가능 문장 {citable}개 — {min_count}개 이상 필요"}

    min_ratio = float(params.get("min_ratio", 0.1))
    passed = ratio >= min_ratio
    return {"pass": passed, "value": value,
            "hint": None if passed else f"인용 가능 밀도 {ratio*100:.1f}% — {min_ratio*100:.0f}% 이상 필요"}


def _eval_image_filename_keyword(params: dict, ctx: dict) -> dict:
    soup = ctx.get("soup")
    if not soup:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    raw = params.get("keywords", "")
    keywords = [k.strip().lower() for k in (raw if isinstance(raw, str) else ",".join(raw)).split(",") if k.strip()]
    if not keywords:
        return {"pass": False, "value": None, "hint": "키워드 미지정"}
    min_ratio = float(params.get("min_ratio", 0.5)) if params.get("min_ratio") not in (None, "", 0) else 0.0

    # UI 자산 제외 — 로고·아이콘·스프라이트는 콘텐츠 이미지가 아니다.
    # logo-lg-100-44.svg 가 페이지마다 수십 번 반복 삽입되는데 'lg' 키워드에 걸려,
    # 제품 이미지가 많은 PDP 일수록 비율이 떨어지는 역전이 났다
    # (2026-09-18 실측: 트러블슈팅 85.6% vs PDP 7.9%). 지표가 거꾸로 서 있었다.
    ex_raw = params.get("exclude_filename", "logo,icon,ico-,sprite,placeholder,blank,spacer,dummy")
    excludes = [k.strip().lower() for k in (ex_raw if isinstance(ex_raw, str)
                                            else ",".join(ex_raw)).split(",") if k.strip()]

    # 본문 이미지만 (content_only=yes) — GNB·LNB 메뉴 배너가 전 페이지에 같은 파일로
    # 수십 장 들어가 판정을 사실상 차지했다(2026-10-31 실측: CA 트러블슈팅 88장 중 85장,
    # UK 45장 전부). 본문에 이미지가 없으면 고칠 파일명이 없으니 평가 대상에서 뺀다.
    content_only = str(params.get("content_only", "no")).lower() in ("yes", "true", "1")
    skip = set()
    if content_only:
        for el in soup.find_all(_BOILERPLATE_TAGS):
            skip.add(id(el))
        for el in soup.find_all(attrs={"class": True}):
            blob = " ".join(el.get("class", [])).lower() + " " + (el.get("id") or "").lower()
            if any(h in blob for h in _BOILERPLATE_HINTS):
                skip.add(id(el))

    names = []
    for img in soup.find_all("img"):
        src = (img.get("src") or img.get("data-src") or "").lower()
        if not src:
            continue
        if skip and any(id(a) in skip for a in img.parents):
            continue
        fname = src.split("?")[0].split("/")[-1]
        if not fname or any(x in fname for x in excludes):
            continue
        names.append(fname)
    if not names and content_only:
        return {"pass": None, "value": "본문 이미지 없음",
                "hint": "GNB·푸터·로고·아이콘을 제외하면 판정할 img 가 없어 평가 대상이 아닙니다."}
    if not names:
        return {"pass": False, "value": "콘텐츠 이미지 없음",
                "hint": "로고·아이콘을 제외하면 판정할 img 가 없습니다."}

    matched = sum(1 for f in names if any(kw in f for kw in keywords))
    ratio = matched / len(names)
    passed = ratio >= min_ratio if min_ratio > 0 else matched >= 1
    return {
        "pass": passed,
        "value": f"{matched}/{len(names)} ({ratio*100:.1f}%)",
        "hint": None if passed else f"서술적 파일명 {matched}/{len(names)} ({ratio*100:.1f}%) — {min_ratio*100:.0f}% 이상 필요",
    }


def _walk_jsonld_all(data, results: list):
    """JSON-LD 트리의 모든 dict 노드 수집 (@type 무관)."""
    if isinstance(data, dict):
        results.append(data)
        for v in data.values():
            _walk_jsonld_all(v, results)
    elif isinstance(data, list):
        for item in data:
            _walk_jsonld_all(item, results)


def _eval_author_or_source(params: dict, ctx: dict) -> dict:
    # #34 스키마 기반 — JSON-LD 의 author(Person/Organization) 또는 (datePublished + publisher/source).
    raw = ctx.get("jsonld_raw") or []
    nodes: list = []
    for d in raw:
        _walk_jsonld_all(d, nodes)
    if not nodes:
        return {"pass": False, "value": None, "hint": "JSON-LD 노드 없음 (author/source 스키마 검증 불가)"}

    # 1) author 필드 (Person/Organization name 또는 문자열)
    for node in nodes:
        if _has_dotted_path(node, "author"):
            return {"pass": True, "value": "JSON-LD author 발견", "hint": None}
    # 2) datePublished + (publisher | sourceOrganization | source)
    for node in nodes:
        if _has_dotted_path(node, "datePublished") and (
            _has_dotted_path(node, "publisher")
            or _has_dotted_path(node, "sourceOrganization")
            or _has_dotted_path(node, "source")
        ):
            return {"pass": True, "value": "JSON-LD datePublished+publisher 조합 발견", "hint": None}

    return {
        "pass": False,
        "value": f"JSON-LD {len(nodes)}개 노드",
        "hint": "JSON-LD author 또는 (datePublished+publisher) 조합 없음",
    }


def _eval_ssr_text_ratio_min(params: dict, ctx: dict) -> dict:
    min_ratio = float(params.get("min_ratio", 0.6))
    csr = ctx.get("csr_ratio_dict", {}) or {}
    ratio = csr.get("ratio")
    status = csr.get("status", "unavailable")
    if ratio is None:
        return {
            "pass": False,
            "value": f"status={status}",
            "hint": "CSR 비율 측정 불가 (Playwright 미설치 또는 차단)",
        }
    passed = ratio >= min_ratio
    return {
        "pass": passed,
        "value": f"SSR {ratio*100:.0f}%",
        "hint": None if passed else f"SSR 비율 {ratio*100:.0f}% — {min_ratio*100:.0f}% 이상 필요",
    }


# ── 신규 ASYNC 핸들러: Sitemap ─────────────────────────────────────────────

# 일반적으로 사용되는 국가/언어 디렉토리 패턴 (LG.com 기준 + 국제 표준)
_COUNTRY_DIR_PATTERN = re.compile(
    r"^/((?:[a-z]{2}(?:[-_][a-z]{2,4})?))(?:/|$)",
    re.IGNORECASE,
)


def _detect_country_dir(url: str) -> Optional[str]:
    """URL의 첫 path segment가 국가/언어 코드면 반환 (예: '/kr/foo' → 'kr')."""
    try:
        path = urlparse(url).path or "/"
    except Exception:
        return None
    m = _COUNTRY_DIR_PATTERN.match(path)
    if not m:
        return None
    code = m.group(1).lower()
    # 흔한 false-positive 제외 (예: /js/, /css/는 2글자지만 국가 아님)
    if code in {"js", "css", "img", "api", "v1", "v2", "ws"}:
        return None
    return code


def _parse_sitemap_lastmod(text: str, last_mod_header: Optional[str]) -> Optional[datetime]:
    """Last-Modified 헤더 또는 XML 본문에서 가장 최근 lastmod 추출."""
    # 1) Last-Modified 헤더
    if last_mod_header:
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(last_mod_header)
            if dt:
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    # 2) XML 본문의 <lastmod>
    last_mods = re.findall(r"<lastmod[^>]*>([^<]+)</lastmod>", text or "")
    latest = None
    for lm in last_mods:
        try:
            dt = datetime.fromisoformat(lm.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if latest is None or dt > latest:
                latest = dt
        except Exception:
            continue
    return latest


async def _eval_sitemap_recent(params: dict, ctx: dict) -> dict:
    base_url = ctx.get("base_url", "")
    if not base_url:
        return {"pass": False, "value": None, "hint": "base_url 없음"}
    fallback_path = params.get("path", "/sitemap.xml")
    max_days = int(params.get("max_days", 30))
    auto_country = (params.get("auto_country", "yes") or "yes").lower() == "yes"

    # 국가 디렉토리를 캐시 키에 넣어야 한다. base_url 은 전 국가가
    # https://www.lg.com 으로 같아서, 키에 국가가 없으면 먼저 돈 국가의 결과를
    # 나머지 10개국이 그대로 물려받는다 — 2026-09-16 실측: 판정 근거값이
    # 전 국가 «국가 디렉토리(/us/sitemap.xml)» 로 찍혀 있었다. 감사 순서에 따라
    # 통과율이 78% → 26% 로 뒤집혀 사이트 변화로 오독하기 쉽다.
    country = _detect_country_dir(ctx.get("current_url", "")) if auto_country else None
    cache_key = f"sitemap_recent_{base_url}_{country}_{fallback_path}_{max_days}_{auto_country}"
    cached = _get_cache(cache_key)
    if cached:
        return await cached

    threshold = datetime.now(timezone.utc) - timedelta(days=max_days)

    # 시도할 경로 목록 — 국가 디렉토리 우선 → 도메인 루트 fallback
    paths_to_try: List[str] = []
    if country:
        paths_to_try.append(f"/{country}{fallback_path}")
        paths_to_try.append(f"/{country}/sitemap_index.xml")
    if fallback_path not in paths_to_try:
        paths_to_try.append(fallback_path)
    if "/sitemap_index.xml" not in paths_to_try:
        paths_to_try.append("/sitemap_index.xml")

    # dedicated UA — Akamai 등 봇 보호 우회 (#14)
    from analyzer import build_request_headers

    async def _fetch():
        tried_results = []
        headers = build_request_headers()
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
                for path in paths_to_try:
                    try:
                        r = await client.get(f"{base_url}{path}", headers=headers)
                    except Exception as e:
                        tried_results.append(f"{path}: 오류({type(e).__name__})")
                        continue
                    if r.status_code != 200:
                        tried_results.append(f"{path}: HTTP {r.status_code}")
                        continue
                    # 200 발견 — lastmod 파싱
                    latest = _parse_sitemap_lastmod(r.text, r.headers.get("Last-Modified"))
                    if latest is None:
                        # 국가 sitemap 이 존재하는데 lastmod 가 없으면 그 자체가 FAIL 이다.
                        # 루트(/sitemap.xml)로 넘어가면 전 국가 공통 파일의 lastmod 로
                        # 통과해 버린다 — 2026-09-30 실측: BE/NL 100%(허수), DE 도
                        # 루트 통과 298건 혼입. #19 의 취지는 "국가 sitemap 의 최신성"이고
                        # LG 전달 리포트 1번(US 외 lastmod 0개)과도 맞아야 한다.
                        if country and path.startswith(f"/{country}"):
                            return {
                                "pass": False,
                                "value": f"국가 디렉토리({path}) lastmod 없음",
                                "hint": "국가 sitemap 에 <lastmod> 가 없어 갱신 여부 판별 불가",
                            }
                        tried_results.append(f"{path}: 날짜 정보 없음")
                        continue
                    passed = latest >= threshold
                    origin = "국가 디렉토리" if country and path.startswith(f"/{country}") else "도메인 루트"
                    return {
                        "pass": passed,
                        "value": f"{origin}({path}) lastmod={latest.date().isoformat()}",
                        "hint": None if passed else f"마지막 갱신 {latest.date().isoformat()} — {max_days}일 이내 필요",
                    }
            return {
                "pass": False,
                "value": f"{len(paths_to_try)}개 경로 시도",
                "hint": "; ".join(tried_results[:3]) if tried_results else "sitemap 부재",
            }
        except Exception as e:
            return {"pass": False, "value": None, "hint": f"요청 실패: {str(e)}"}

    task = asyncio.create_task(_fetch())
    _set_cache(cache_key, task)
    return await task


# ── 핸들러 레지스트리 ─────────────────────────────────────────────────────────

def _eval_schema_any_of(params: dict, ctx: dict) -> dict:
    """jsonld_types 중 하나라도 매칭되면 PASS (OR 관계)."""
    types_raw = params.get("types", "") or ""
    types = [t.strip() for t in types_raw.split(",") if t.strip()]
    if not types:
        return {"pass": False, "value": None, "hint": "types 파라미터 비어있음"}
    jsonld_types = ctx.get("jsonld_types", set())
    types_lower = [t.lower() for t in types]
    found = [orig for orig, lo in zip(types, types_lower) if lo in jsonld_types]
    passed = len(found) > 0
    return {
        "pass": passed,
        "value": f"발견: {found}" if found else f"{types} 모두 없음",
        "hint": None if passed else f"types {types} 중 하나도 JSON-LD에 없음 (둘 중 하나 필요)",
    }


def _eval_area_coverage(params: dict, ctx: dict) -> dict:
    """여러 영역 중 N개 이상이 SSR에 존재하면 PASS.

    영역은 다음 중 '하나라도' 충족하면 매칭으로 본다 (데이터 형태 무관):
      - selector   : 렌더된 DOM 요소(CSS)
      - jsonld_any : JSON-LD 원본에 등장하는 토큰(가격/사양/리뷰 구조화 데이터)
      - raw_any    : raw HTML 토큰(__NEXT_DATA__ 등 임베디드 JSON)

    params:
      groups: list of {"label", "selector"?, "jsonld_any"?[], "raw_any"?[]}
      min_groups: int — 최소 매칭 영역 수
    """
    soup = ctx.get("soup")
    if soup is None:
        return {"pass": False, "value": None, "hint": "HTML 파싱 실패"}
    groups = params.get("groups") or []
    min_groups = int(params.get("min_groups", 1))

    import json as _json
    jsonld_text = _json.dumps(ctx.get("jsonld_raw") or [], ensure_ascii=False).lower()
    raw_html = ((ctx.get("page_data") or {}).get("raw_html") or "").lower()

    def _hit(tokens, haystack):
        for t in tokens or []:
            t = (t or "").strip().lower()
            if t and t in haystack:
                return t
        return None

    matched_labels, missing_labels = [], []
    for g in groups:
        label = (g.get("label") or "?").strip()
        sel = (g.get("selector") or "").strip()
        src = None
        if sel:
            try:
                if len(soup.select(sel)) > 0:
                    src = "dom"
            except Exception:
                pass
        if not src and _hit(g.get("jsonld_any"), jsonld_text):
            src = "jsonld"
        if not src and _hit(g.get("raw_any"), raw_html):
            src = "raw"
        if src:
            matched_labels.append(f"{label}({src})")
        else:
            missing_labels.append(label)

    matched_n = len(matched_labels)
    total_n = len(matched_labels) + len(missing_labels)
    passed = matched_n >= min_groups
    return {
        "pass": passed,
        "value": f"{matched_n}/{total_n} 영역",
        "hint": None if passed else
                f"매칭: [{', '.join(matched_labels) or '없음'}] · 누락: [{', '.join(missing_labels)}] · 최소 {min_groups}개 필요",
    }


_HANDLERS = {
    # 기존
    "css_exists":             _eval_css_exists,
    "css_count":              _eval_css_count,
    "css_text_min_length":    _eval_css_text_min_length,
    "css_attr_exists":        _eval_css_attr_exists,
    "css_all_have_attr":      _eval_css_all_have_attr,
    "css_attr_not_contains":  _eval_css_attr_not_contains,
    "class_id_contains":      _eval_class_id_contains,
    "text_has_pattern":       _eval_text_has_pattern,
    "schema_type_exists":     _eval_schema_type_exists,
    "heading_order":          _eval_heading_order,
    "redirect_max":           _eval_redirect_max,
    # 신규: Performance / HTTP
    "header_value_in":        _eval_header_value_in,
    "header_max_age_min":     _eval_header_max_age_min,
    "header_no_value":        _eval_header_no_value,
    "ttfb_under_ms":          _eval_ttfb_under_ms,
    "noindex_absent":         _eval_noindex_absent,
    "psi_metric":             _eval_psi_metric,
    "psi_agentic_audit":      _eval_psi_agentic_audit,
    "http_protocol_min":      _eval_http_protocol_min,
    "html_size_under_kb":     _eval_html_size_under_kb,
    "status_code_eq":         _eval_status_code_eq,
    "soft_404_check":         _eval_soft_404_check,
    # 신규: Accessibility
    "landmark_count_min":     _eval_landmark_count_min,
    "heading_no_jump":        _eval_heading_no_jump,
    "aria_missing_ratio_max": _eval_aria_missing_ratio_max,
    # 신규: SEO / 콘텐츠
    "canonical_self":         _eval_canonical_self,
    "mixed_content_zero":     _eval_mixed_content_zero,
    "render_blocking_zero":   _eval_render_blocking_zero,
    "og_required_pairs":      _eval_og_required_pairs,
    # 신규: AI Readiness
    "schema_required_fields": _eval_schema_required_fields,
    "schema_for_page_type":   _eval_schema_for_page_type,
    "definition_pattern_min": _eval_definition_pattern_min,
    "citable_density_min":    _eval_citable_density_min,
    "image_filename_keyword": _eval_image_filename_keyword,
    "author_or_source":       _eval_author_or_source,
    "ssr_text_ratio_min":     _eval_ssr_text_ratio_min,
    "area_coverage":          _eval_area_coverage,
    "schema_any_of":          _eval_schema_any_of,
}

# async 핸들러
# ── 문장 판정 모델 결합 (#33·#36) ─────────────────────────────────────────
# 우선순위: DOM/셀렉터 규칙(#35 등)은 절대 규칙이라 모델이 개입하지 않는다.
# #36: 정규식 후보 문장을 모델이 확인(과잉 매칭 제거). min_count 를 채우면 조기 종료.
# #33: 정규식 매칭 문장을 모델이 확인하고, 매칭이 0건이면 본문 앞 model_scan_max 문장을
#      모델로 훑어 정의문을 찾는다(정규식 OR 모델).
# 모델 미연결(AUDIT_MODEL_URL 미설정·올라마 다운)이면 정규식 판정으로 돌아가고 value 에 표시한다.
import audit_model as _am


def _model_on(params: dict) -> bool:
    return _am.enabled() and str(params.get("model", "yes")).lower() not in ("no", "false", "0")


def _page_type_id(ctx: dict):
    pt = ctx.get("page_type")
    return pt.get("id") if isinstance(pt, dict) else pt


def _model_name(params: dict, ctx: dict):
    """페이지 타입별 판정 모델(실험용). "support_troubleshoot:hiro" 형식, 없으면 model_name, 그것도 없으면
    환경변수. 기본 설정은 비워 둔다 — 2026-11-10 부터 모든 페이지가 단일 모델 hiro(v5c) 를 쓴다(사용자 결정)."""
    pt = _page_type_id(ctx)
    for part in str(params.get("model_by_type") or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if pt and k.strip() == pt and v.strip():
                return v.strip()
    return (params.get("model_name") or "").strip() or None


def _scan_allowed(params: dict, ctx: dict) -> bool:
    """#36 본문 탐색 허용 타입(쉼표). 비우면 전 타입 — 기본 설정. 11-09 기준 확장(고유 기술 작동 설명·
    구체적 사용 편익도 인용 y)으로 일반 페이지도 숫자 없는 인용문이 있어 본문을 훑는다(2026-11-10)."""
    types = {t.strip() for t in str(params.get("model_scan_types") or "").split(",") if t.strip()}
    return not types or _page_type_id(ctx) in types


async def _eval_citable_density_min_async(params: dict, ctx: dict) -> dict:
    regex = _eval_citable_density_min(params, ctx)
    min_count = _citable_min_count(params, ctx)
    if not _model_on(params) or min_count in (None, "", 0):
        return regex
    cand = _eval_citable_density_min({**params, "_return_sentences": 1}, ctx)
    if "candidates" not in cand:
        return regex
    min_count = int(min_count)
    # 정규식 후보(숫자·단위 문장)를 먼저 확인하고, 그래도 못 채우면 본문 앞 model_scan_max 문장을
    # 모델로 훑는다. 트러블슈팅 본문(원인·증상 설명)은 숫자가 없어 정규식 후보가 중앙값 1개라
    # 모델에 보이지도 않았다 (2026-10-24 사용자 결정으로 #33 과 같이 본문 탐색 추가).
    scan_max = int(params.get("model_scan_max", 40) or 40) if _scan_allowed(params, ctx) else 0
    model = _model_name(params, ctx)
    cand_set = set(cand["candidates"])
    body = [x for x in cand["sentences"] if x not in cand_set and len(x.strip()) > 20][:scan_max]
    confirmed, checked, whys, scanned = 0, 0, [], 0
    try:
        async with httpx.AsyncClient() as client:
            for s in cand["candidates"] + body:
                if confirmed >= min_count:
                    break
                lab = await _am.label_sentence(s, client, model)
                checked += 1
                if s not in cand_set:
                    scanned += 1
                if lab.get("citable") == "y":
                    confirmed += 1
                elif lab.get("why"):
                    whys.append(lab["why"])
    except _am.ModelUnavailable:
        regex["value"] = f"{regex['value']} · 정규식(모델 미연결)"
        return regex
    n_cand = len(cand["candidates"])
    passed = confirmed >= min_count
    value = f"모델 확인 {confirmed}/{checked} (정규식 후보 {n_cand}/{len(cand['sentences'])}문장"
    value += f", 본문 {scanned}문장 추가 탐색)" if scanned else ")"
    hint = None
    if not passed:
        hint = f"인용 가능 문장 {confirmed}개 — {min_count}개 이상 필요"
        if whys:
            top = sorted(set(whys), key=whys.count, reverse=True)[:2]
            hint += f" (모델 제외 사유: {', '.join(top)})"
    return {"pass": passed, "value": value, "hint": hint}


async def _eval_definition_pattern_min_async(params: dict, ctx: dict) -> dict:
    regex = _eval_definition_pattern_min(params, ctx)
    if not _model_on(params):
        return regex
    info = _eval_definition_pattern_min({**params, "_return_sentences": 1}, ctx)
    if "matched" not in info:
        return regex
    min_count = int(params.get("min_count", 1))
    if info["dfn"] >= min_count:
        return regex
    scan_max = int(params.get("model_scan_max", 40) or 40)
    confirmed, checked, whys = 0, 0, []
    pool = info["matched"] or [x for x in info["sentences"] if len(x.strip()) > 20][:scan_max]
    path = "정규식 후보 확인" if info["matched"] else f"패턴 0건 → 본문 {len(pool)}문장 모델 탐색"
    try:
        async with httpx.AsyncClient() as client:
            model = _model_name(params, ctx)
            for s in pool:
                lab = await _am.label_sentence(s, client, model)
                checked += 1
                if lab.get("definition") == "y":
                    confirmed += 1
                elif lab.get("why") and info["matched"]:
                    whys.append(lab["why"])
                if info["dfn"] + confirmed >= min_count:
                    break
    except _am.ModelUnavailable:
        regex["value"] = f"{regex['value']} · 정규식(모델 미연결)"
        return regex
    total = info["dfn"] + confirmed
    passed = total >= min_count
    value = f"dfn/abbr {info['dfn']}개 + 모델 확인 정의문 {confirmed}건 ({path}, {checked}문장 판정)"
    hint = None
    if not passed:
        hint = f"정의문 {total}건 — {min_count}건 이상 필요"
        if whys:
            top = sorted(set(whys), key=whys.count, reverse=True)[:2]
            hint += f" (모델 제외 사유: {', '.join(top)})"
    return {"pass": passed, "value": value, "hint": hint}


_ASYNC_HANDLERS = {
    "http_status":     _eval_http_status,
    "sitemap_recent":  _eval_sitemap_recent,
    "citable_density_min":    _eval_citable_density_min_async,
    "definition_pattern_min": _eval_definition_pattern_min_async,
}


async def evaluate_rule_async(rule: dict, context: dict) -> dict:
    """동기 + 비동기 규칙을 모두 평가합니다."""
    rule_type = rule.get("type", "")
    params = rule.get("params", {})

    # async 핸들러 먼저 확인
    async_handler = _ASYNC_HANDLERS.get(rule_type)
    if async_handler:
        try:
            return await async_handler(params, context)
        except Exception as e:
            return {"pass": False, "value": None, "hint": f"규칙 평가 오류: {str(e)}"}

    # sync 핸들러
    return evaluate_rule(rule, context)
