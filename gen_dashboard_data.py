"""data/run_results 의 국가별 최신 run 을 읽어 대시보드용 집계 JSON 생성.

gen_audit_report.py 와 동일한 '국가별 최신 run 1개' 선정 로직을 쓴다.
출력: reports/dashboard_data.json (countries → breakdown/items)

저장된 run 을 그대로 합산하지 않고 scoring_config.json 의 '현재' 기준으로 재채점한다.
과거 run 을 다시 돌리지 않고도 기준 변경이 대시보드에 반영되게 하기 위함이다.

재채점 규칙 (우선순위 순):
  1. 카테고리 재매핑   — 저장된 run 은 옛 4개 카테고리 구조다. 항목 ID 로 현재 설정의
                        카테고리(6개)에 다시 붙인다. 총점은 passed/total 이라 영향 없고
                        breakdown 만 바뀐다.
  2. 비활성 항목 제외  — enabled:false 인 항목(#5, #8 등)은 분모에서 뺀다.
  3. 페이지타입 제한   — applies_to_page_types 가 있으면 해당 타입에서만 평가 (#34).
  4. psi_metric        — data/psi_cache.json 의 PSI 측정값으로 판정 (#1). 미수집이면 N/A.
  5. 임계값 변경       — header_max_age_min(#4) 등은 저장된 value 문자열로 재판정.
  6. 그 외             — 저장된 pass 를 그대로 쓴다.

집계 대상에서 빠지는 페이지:
  - B2B(business) / 프로모션(promotion)  — GEO 대상이 아님
  - 분류불가(unknown) / 홈페이지(home)   — 측정 의미 없음
  - 회사소개(about)                      — GEO 검수 대상 아님 (2026-08-28 결정)
  - 비-200 페이지(404·500·fetch 실패)    — 전 체크가 cascade-FAIL 이라 개선 대상이 아님
  전부 sample_size 에도 포함하지 않는다.

같은 PSI 캐시의 agentic-browsing 관측치는 채점과 분리해 "agentic" 블록으로 보고한다
(9월 감사부터 채점 예정 — 현재는 수집·관측만).
"""
import hashlib
import json
import os
import re
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, "data", "run_results")
CONFIG = os.path.join(HERE, "scoring_config.json")
PSI_CACHE = os.path.join(HERE, "data", "psi_cache.json")
OUT = os.path.join(HERE, "reports", "dashboard_data.json")

STRATEGIC = ["us", "uk", "de", "es", "ca", "au", "br", "mx", "in", "vn", "be", "nl", "global", "hs"]
# hs = 감사 국가 밖 HS(가전) 콘텐츠 URL 묶음(HS-Others, 40여 사이트). 모집단이 달라 전체 가중평균에는 넣지 않는다.
NON_WEIGHTED = {"hs"}

# 표시명. 코드와 다르게 부르는 곳만 적는다.
COUNTRY_LABELS = {"global": "Global-Site", "hs": "HS-Others"}

# 집계 제외 page_type
# support(서포트-일반)는 아웃데이트된 URL이 많아 집계·감사 모두 제외 (사용자 결정 2026-09-20).
# support_troubleshoot(트러블슈팅)은 별개 타입으로 계속 집계한다.
EXCLUDED_PAGE_TYPES = {"business", "promotion", "unknown", "home", "about", "support"}

# ── 단종/비활성 PDP 제외 (사용자 결정 2026-09-21) ─────────────────────────────
# PLP 상품 API(Coveo) 활성 목록(reports/plp/<cc>.txt, plp_discover.py 수집) 밖의
# PDP 는 단종·판매종료로 보고 집계에서 뺀다. 검증(2026-09-21):
#   - US 후보 3/3 이 페이지에 DISCONTINUED 배지 보유, 활성 대조군 10건은 0
#   - AEM(비US)은 단종을 페이지에 표기하지 않아(후보 12건 무표기) 목록 대조가 유일 신호
# JSON-LD availability 는 66%가 미제공 + US 는 재고없음(OutOfStock)과 뒤섞여 못 쓴다.
_PDP_SEG2CC = {"us": "us", "uk": "uk", "de": "de", "es": "es", "ca_en": "ca",
               "au": "au", "br": "br", "mx": "mx", "in": "in", "vn": "vn", "be": "be", "nl": "nl"}
_active_pdp_cache = None


def _norm_pdp_url(u):
    return u.split("?")[0].split("#")[0].rstrip("/").lower()


def _active_pdp_sets():
    global _active_pdp_cache
    if _active_pdp_cache is None:
        _active_pdp_cache = {}
        for cc in set(_PDP_SEG2CC.values()):
            path = os.path.join(HERE, "reports", "plp", f"{cc}.txt")
            try:
                with open(path, encoding="utf-8") as f:
                    urls = {_norm_pdp_url(l.strip()) for l in f
                            if l.strip().startswith("http")}
                if urls:
                    _active_pdp_cache[cc] = urls
            except FileNotFoundError:
                pass  # 목록 없는 국가는 판정 불가 → 제외하지 않음
    return _active_pdp_cache


def is_inactive_pdp_url(url):
    """활성 목록이 있는 국가의 PDP URL 이 목록 밖이면 True (단종/비활성)."""
    try:
        seg = url.split("://", 1)[-1].split("/", 2)[1].lower()
    except IndexError:
        return False
    cc = _PDP_SEG2CC.get(seg)
    sets_ = _active_pdp_sets()
    if not cc or cc not in sets_:
        return False
    return _norm_pdp_url(url) not in sets_[cc]


# ── 악세사리 PDP 제외 (사용자 결정 2026-09-21) ───────────────────────────────
# 필터·리모컨·설치키트 등 악세사리 PDP 는 콘텐츠가 빈약해 PDP 평균을 왜곡한다
# (실측 -2.7, US -5.8). 판정은 두 신호의 합집합 — 서로 보완적이다:
#   1) Coveo 카테고리(reports/plp/<cc>_cat.json)에 Accessories/Accesorios/
#      Peças e Acessórios 세그먼트 (DE 등 URL 에 표가 없는 케이스를 잡음)
#   2) URL 키워드 (ES 프리고리피코 악세사리처럼 카테고리가 'Accesorios' 단독이거나
#      CA/US 처럼 Coveo 카테고리가 상위 계층뿐인 케이스를 잡음)
_ACC_CAT = re.compile(r"(acces+or|pe[çc]as e acess[óo]rios|\bremotes\b|installation kit|"
                      r"keyboard-mouse)", re.I)
_ACC_URL = re.compile(r"(accessor|acessorio|accesorio|zubehoer|zubeh[öo]r|phu-kien|-kit\b|"
                      r"installation-kit|remote|-grille|-filter|wall-mount|bracket)", re.I)
_pdp_cat_cache = None


def _pdp_categories():
    global _pdp_cat_cache
    if _pdp_cat_cache is None:
        _pdp_cat_cache = {}
        import glob as _glob
        for path in _glob.glob(os.path.join(HERE, "reports", "plp", "*_cat.json")):
            try:
                for u, c in json.load(open(path, encoding="utf-8")).items():
                    _pdp_cat_cache[_norm_pdp_url(u)] = c or ""
            except Exception:
                pass
    return _pdp_cat_cache


def is_accessory_pdp_url(url):
    if _ACC_URL.search(url):
        return True
    return bool(_ACC_CAT.search(_pdp_categories().get(_norm_pdp_url(url), "")))

# 페이지타입별 집계 상한 (None = 상한 없음). PDP 는 제품군 대표성 때문에 면제.
TYPE_CAP = 100
TYPE_CAP_EXEMPT = {"pdp"}

_CITABLE_N = re.compile(r"^\s*(\d+)\s*/")
_MODEL_N = re.compile(r"^모델 확인\s*(\d+)\s*/")
_MAXAGE = re.compile(r"max-age\s*=\s*(\d+)")


class Criteria:
    """scoring_config.json 을 재채점에 필요한 형태로 펼쳐둔 것."""

    def __init__(self, path=CONFIG):
        cfg = json.load(open(path, encoding="utf-8"))
        self.cats = [k for k in cfg if k != "grade"]
        self.grade = cfg.get("grade", {})
        self.label = {}       # item_id → 표시명
        self.category = {}    # item_id → 카테고리 키
        self.applies = {}     # item_id → 평가 대상 page_type 집합
        self.min_count = {}   # item_id → 개수 임계 (#36 citable)
        self.min_count_by_type = {}  # item_id → {page_type: 개수} (#36 트러블슈팅·PLP 3개)
        self.jsonld_rules = {}  # item_id → (rule type, params): 저장된 JSON-LD 로 재판정 (#26·#27)
        self.psi_rules = {}   # item_id → (metric, max_value)
        self.maxage = {}      # item_id → min_seconds
        self.ssr_min = {}     # item_id → min_ratio (#37, baseline 값으로 재판정)
        self.cat_label = {c: cfg[c].get("label", c) for c in self.cats}

        for cat in self.cats:
            for cr in cfg[cat].get("criteria", []):
                if not cr.get("enabled", True):
                    continue
                iid = cr["id"]
                self.label[iid] = cr.get("name", iid)
                self.category[iid] = cat
                if cr.get("applies_to_page_types"):
                    self.applies[iid] = set(cr["applies_to_page_types"])
                rule = cr.get("rule") or {}
                params = rule.get("params", {})
                # citable 전용 — ai_definition 도 min_count 를 쓰므로 룰 타입으로 한정한다.
                # 타입을 안 보고 min_count 만 보면 definition 까지 재판정해 통째로
                # N/A 가 된다(항목 38 → 37 로 줄어 평균이 1.2 튀었다).
                mc = (rule.get("params") or {}).get("min_count")
                if rule.get("type") == "citable_density_min" and mc not in (None, "", 0):
                    self.min_count[iid] = int(mc)
                    bt = {}
                    for part in str(params.get("min_count_by_type") or "").split(","):
                        if ":" in part:
                            k, v = part.split(":", 1)
                            if v.strip().isdigit():
                                bt[k.strip()] = int(v.strip())
                    if bt:
                        self.min_count_by_type[iid] = bt
                # 리뷰 안 미디어 제외(#26·#27)는 저장된 JSON-LD 원본으로
                # 다시 판정한다 (2026-10-26 — 재감사 없이 10월 run 에 적용).
                if params.get("exclude_within"):
                    self.jsonld_rules[iid] = (rule.get("type"), params)
                if rule.get("type") == "psi_metric":
                    self.psi_rules[iid] = (params.get("metric"), float(params.get("max_value", 0)))
                elif rule.get("type") == "header_max_age_min":
                    self.maxage[iid] = int(params.get("min_seconds", 1))
                elif rule.get("type") == "ssr_text_ratio_min":
                    self.ssr_min[iid] = float(params.get("min_ratio", 0.6))


def load_psi_cache():
    try:
        with open(PSI_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def psi_group_medians(results, psi, metric):
    """(page_type) 별 실측 중앙값. 미측정 URL 의 추정 보정에 쓴다.

    PSI 는 호출당 60초라 전수 측정이 비현실적이다(5,065건 = 11시간+). 그룹별
    무작위 표본만 측정하고 나머지는 같은 그룹 중앙값으로 채운다 — 같은 국가
    안에서도 page_type 간 중앙값이 55~391ms 로 갈리는 반면 그룹 내 편차는
    그보다 작아, 그룹 대표값 근사가 전수 대비 비용 효율이 높다.
    """
    buckets = defaultdict(list)
    for r in results:
        rec = psi.get(r["url"])
        if rec and not rec.get("error") and rec.get(metric) is not None:
            buckets[current_page_type(r)].append(float(rec[metric]))
    med = {k: sorted(v)[len(v) // 2] for k, v in buckets.items() if v}
    allv = [x for v in buckets.values() for x in v]
    med["__all__"] = sorted(allv)[len(allv) // 2] if allv else None
    return med


def item_pass(iid, it, url, page_type, cr, psi, psi_med=None, jsonld_raw=None):
    """항목 pass 판정. None 이면 N/A — 집계 분모에서 빠진다."""
    applies = cr.applies.get(iid)
    if applies and page_type not in applies:
        return None

    if iid in cr.psi_rules:
        metric, max_v = cr.psi_rules[iid]
        rec = psi.get(url)
        if rec and not rec.get("error") and rec.get(metric) is not None:
            return float(rec[metric]) < max_v
        # 미측정 → 같은 page_type 실측 중앙값으로 추정 보정. 그룹 표본이 아예
        # 없으면 전체 중앙값, 그것도 없으면 N/A.
        if psi_med:
            est = psi_med.get(page_type)
            if est is None:
                est = psi_med.get("__all__")
            if est is not None:
                return float(est) < max_v
        return None

    if iid in cr.jsonld_rules and jsonld_raw is not None:
        import rule_engine as _re
        rtype, rparams = cr.jsonld_rules[iid]
        h = _re._HANDLERS.get(rtype)
        if h:
            return bool(h(rparams, {"jsonld_raw": jsonld_raw}).get("pass"))

    if iid == "ai_soft_404" and it.get("pass") is False:
        # 문구로 걸린 FAIL 은 저장된 문구를 현재 패턴으로 다시 본다(패턴 축소 반영,
        # 2026-10-26 DE 'nicht gefunden werden' 오탐). 본문 길이 FAIL 은 저장값 그대로.
        m = re.match(r"HTTP 200 · '(.*)'$", str(it.get("value") or ""))
        if m:
            import rule_engine as _re
            return not _re._SOFT404_PHRASES.search(m.group(1))

    if iid in cr.maxage:
        # max-age 디렉티브가 있으면(0 포함) 통과. no-cache/no-store 동반은 무관.
        m = _MAXAGE.search(str(it.get("value") or ""))
        return bool(m) and int(m.group(1)) >= cr.maxage[iid]

    if iid in cr.min_count:
        # #36 은 2026-09-17 에 비율 → 개수 기준으로 바뀌었다. 저장된 value
        # ("6/42 (14.3%)")의 앞 숫자가 실측 개수라 재감사 없이 다시 판정한다.
        # 판정이 아니라 원측정값에서 계산하므로 몇 번 돌려도 결과가 같다.
        # 모델 판정값("모델 확인 3/7 (정규식 후보 …)")은 정규식 개수로 다시 재면 모델
        # 판정을 덮어쓰게 되므로 저장된 pass 를 그대로 쓴다.
        need = cr.min_count_by_type.get(iid, {}).get(page_type, cr.min_count[iid])
        val = str(it.get("value") or "")
        if val.startswith("모델 확인"):
            # 모델 확인 개수("모델 확인 3/46 …")는 min_count 를 채우면 조기 중단하므로
            # 측정 당시 임계(5) 이상은 5 로 잘려 있다. 임계를 낮출 때(트러블슈팅·PLP 3개,
            # 2026-10-26)는 저장 개수로 정확히 재판정되고, 높일 때는 저장 pass 를 믿는다.
            m = _MODEL_N.match(val)
            if m and need < cr.min_count[iid]:
                return int(m.group(1)) >= need
            return bool(it.get("pass"))
        m = _CITABLE_N.match(val)
        if m:
            return int(m.group(1)) >= need
        return None

    return it.get("pass")


_ITEM_OVERRIDES = None


def _item_overrides():
    global _ITEM_OVERRIDES
    if _ITEM_OVERRIDES is None:
        try:
            with open(os.path.join(HERE, "data", "item_overrides.json"), encoding="utf-8") as f:
                _ITEM_OVERRIDES = json.load(f)
        except FileNotFoundError:
            _ITEM_OVERRIDES = {}
    return _ITEM_OVERRIDES


def _hs_lookup(url):
    try:
        from page_type import hs_lookup
        return hs_lookup(url)
    except Exception:
        return None


def current_page_type(r):
    """저장된 page_type 대신 현재 분류기로 다시 판정한다.

    분류 규칙이 바뀌면(예: content → experience 로 축소, Coveo 상품목록 반영)
    재감사 없이 집계만 다시 돌려 반영할 수 있다. 저장값을 그대로 쓰면 옛 분류에
    묶인다.
    """
    url = r.get("url")
    if url:
        try:
            from page_type import detect_page_type
            return detect_page_type(None, url).get("id")
        except Exception:
            pass
    return (r.get("page_type") or {}).get("id")


def is_excluded(r):
    """집계 대상에서 빼야 할 페이지면 사유 문자열, 아니면 None."""
    # 사업부 삭제 요청 URL(시트 'Appendix.Delet URL', delete_urls.py) — 타입과 무관하게 뺀다.
    from delete_urls import is_deleted
    if is_deleted(r.get("url")):
        return "delete_request"
    pt = current_page_type(r)
    if pt in EXCLUDED_PAGE_TYPES:
        return pt
    # HS 콘텐츠 시트(사업부 지정, 어워드 배너·뱃지 PDP)는 단종/악세사리 판정을 적용하지 않는다.
    # Coveo 활성 목록이 늦게 반영되는 경우가 있어(AU 10건) 지정 페이지가 집계에서 빠지는 것을 막는다.
    hs_listed = bool(_hs_lookup(r.get("url") or ""))
    if pt == "pdp" and not hs_listed and is_inactive_pdp_url(r.get("url") or ""):
        return "pdp_inactive"
    if pt == "pdp" and not hs_listed and is_accessory_pdp_url(r.get("url") or ""):
        return "pdp_accessory"
    if r.get("page_error"):
        return "non_200"
    # fetch 는 됐지만 상태코드가 200 이 아닌 경우 — 저장된 #41 항목으로 판별
    for b in (r.get("score", {}).get("breakdown") or {}).values():
        st = (b.get("items") or {}).get("ai_status_200")
        if st and st.get("pass") is False:
            return "non_200"
    return None


# 리다이렉트 도착지가 다른 페이지 타입이면 집계에서 뺀다(2026-12-21 사용자 결정, 다음 감사부터).
# 리다이렉트는 도착지 콘텐츠로 채점하는데, 삭제된 글을 Support 홈·PLP·홈 등으로 301 하면
# 원래 URL 의 타입(트러블슈팅, PDP …) 기준으로 전혀 다른 페이지가 채점된다.
# 같은 타입으로 옮긴 경우(주소 변경)는 지금처럼 도착지 페이지를 채점한다.
REDIRECT_TYPE_RULE_FROM = "2027-01-01"


def redirect_type_changed(r):
    rd = r.get("redirect") or {}
    dest = rd.get("final_url")
    if not rd.get("count") or not dest:
        return False
    from page_type import detect_page_type
    return detect_page_type(None, dest).get("id") != current_page_type(r)


def counted_results(doc):
    """집계에 실제로 들어가는 페이지 목록과 제외 사유 집계.

    is_excluded → 리다이렉트 타입 변경 제외(2027-01 run 부터) → 리다이렉트 도착지 중복 제거 → PLP 필터 URL 중복 제거 → 타입별 상한(TYPE_CAP) 순으로 거른다.
    aggregate_country 가 쓰며, 비정기 재감사(run_support_ts_audit.sh)도 "리포트에 올라간
    페이지"를 이 함수로 뽑아 같은 기준을 공유한다.
    """
    excluded = defaultdict(int)
    results = []
    seen_dest = {}
    for x in doc.get("summary", []):
        r = x.get("result") or {}
        if not r.get("score"):
            continue
        why = is_excluded(r)
        if why:
            excluded[why] += 1
            continue
        if (doc.get("started_at") or "") >= REDIRECT_TYPE_RULE_FROM and redirect_type_changed(r):
            excluded["redirect_type_change"] += 1
            continue
        # 리다이렉트는 도착지 콘텐츠로 채점된다. 구 URL 여러 개가 같은 페이지로
        # 몰리면(2026-08 US: 구 URL 3개 → /us/tvs/tv-buying-guide 1개) 같은 페이지가
        # 중복 채점돼 그 페이지에만 가중치가 붙는다. 도착지 기준으로 1건만 남긴다.
        dest = (r.get("redirect") or {}).get("final_url") or r["url"]
        if dest in seen_dest:
            excluded["redirect_dup"] += 1
            continue
        seen_dest[dest] = r["url"]
        results.append(r)

    # PLP 필터 URL(?ec_ft_…=55_inch 등)은 같은 카테고리 페이지의 변형이다. 사이트맵에
    # 사이즈별로 실려 MX PLP 100건 중 52건이 11개 페이지의 변형이었다(nanocell 9건,
    # 2026-10-31). 카테고리당 1건만 남긴다 — 쿼리 없는 원본이 있으면 원본을.
    def _plp_base(r):
        return r["url"].split("?", 1)[0].rstrip("/").lower()
    plp_bases = {_plp_base(r) for r in results
                 if "?" not in r["url"] and current_page_type(r) == "plp"}
    kept = []
    for r in results:
        if "?" in r["url"] and current_page_type(r) == "plp":
            b = _plp_base(r)
            if b in plp_bases:
                excluded["plp_query_dup"] += 1
                continue
            plp_bases.add(b)
        kept.append(r)
    results = kept

    # 페이지타입별 집계 상한. 국가마다 타입 비중이 제각각이면(US 트러블슈팅 34% vs
    # DE 13%) 국가 점수가 콘텐츠 품질이 아니라 표본 구성을 반영하게 된다.
    # 100 으로 맞춰 같은 구성으로 비교한다. PDP 는 제품군이 수십 종이라 100 으로
    # 자르면 카테고리 대표성이 깨지므로 제외한다(감사 단계에서 이미 500 상한).
    #
    # 선별은 URL 해시 순 — 무작위지만 실행마다 같은 결과가 나온다(멱등).
    # '상위 점수 100' 도 검토했으나 채택하지 않았다: 나쁜 페이지가 통째로 집계에서
    # 빠져 개선해도 점수가 안 움직이고, 방치해도 안 떨어진다. 2026-09-16 실측으로도
    # 효과의 대부분은 '상위 선별'이 아니라 '비중 균형'에서 나왔다
    # (무작위 100 = 현재와 동일한 76.55, 상위 100 만 +0.23).
    if TYPE_CAP:
        capped, over = [], defaultdict(list)
        for r in results:
            pt = current_page_type(r)
            (capped if pt in TYPE_CAP_EXEMPT else over[pt]).append(r)
        for pt, group in over.items():
            if len(group) <= TYPE_CAP:
                capped += group
                continue
            group.sort(key=lambda x: hashlib.sha1(x["url"].encode()).hexdigest())
            capped += group[:TYPE_CAP]
            excluded["type_cap"] += len(group) - TYPE_CAP
        results = capped
    return results, excluded


_BASELINE_CACHE = {}


def _baseline_ratio(page_type, url):
    """그 국가 자체 baseline 값만. 다른 국가 평균(fallback)으로 빌린 값은 재판정하지
    않는다 — BE·NL 처럼 자체 표본이 없는 나라가 남의 재측정으로 바뀌면 안 된다."""
    import csr_baseline as _cb
    if not _BASELINE_CACHE:
        _BASELINE_CACHE.update(_cb.load_baseline_all() or {})
    gid = _cb._detect_group_id_from_url(url)
    ent = (_BASELINE_CACHE.get(gid) or {}).get(page_type)
    if not isinstance(ent, dict):
        return None
    # PDP 는 제품군마다 템플릿이 달라 카테고리별 baseline 이 있으면 그 값을 쓴다
    # (2026-11-07). 국가 평균 하나로는 10건 표본 운에 국가 PDP 전체가 함께 뒤집혔다.
    if page_type == "pdp" and ent.get("by_category"):
        from run_render_audit import pdp_category
        sub = ent["by_category"].get(pdp_category(url) or "")
        if isinstance(sub, dict) and sub.get("avg_ratio") is not None:
            return sub["avg_ratio"]
    return ent.get("avg_ratio")


def aggregate_country(doc, cr, psi):
    results, excluded = counted_results(doc)
    n = len(results)
    if not n:
        return None

    psi_metric = next((m for m, _ in cr.psi_rules.values()), None)
    psi_med = psi_group_medians(results, psi, psi_metric) if psi_metric else None
    psi_measured = sum(1 for r in results
                       if (psi.get(r["url"]) or {}).get(psi_metric) is not None) if psi_metric else 0

    grade_dist = defaultdict(int)
    total_sum = 0
    cat_pts = defaultdict(float)
    cat_pass = defaultdict(int)
    cat_total = defaultdict(int)
    items_agg = {}
    hs_pages = []            # HS(가전) 콘텐츠 시트 페이지: (content_type2, product, page_type, 점수)

    for r in results:
        pt = current_page_type(r)
        url = r["url"]
        # 저장된 카테고리 구조는 무시하고 항목만 모아 현재 카테고리로 재매핑한다
        stored = {}
        for b in (r["score"].get("breakdown") or {}).values():
            stored.update(b.get("items") or {})

        # #17 통합 백필 — seo_indexable 은 신규 id 라 과거 run 에 없다.
        # 저장된 meta/헤더 판정을 OR 로 합성해 재감사 없이 채운다.
        if "seo_indexable" in cr.category and "seo_indexable" not in stored:
            parts = [stored.get("seo_robots"), stored.get("seo_robots_hdr")]
            parts = [x for x in parts if x and x.get("pass") is not None]
            if parts:
                stored["seo_indexable"] = {
                    "label": cr.label["seo_indexable"],
                    "pass": any(x.get("pass") for x in parts),
                    "value": " · ".join(str(x.get("value"))[:24] for x in parts),
                    "hint": None,
                }

        # 사후 재판정(data/item_overrides.json, run id → url → 항목): 저장값만으로는 다시
        # 판정할 수 없는 룰 수정을 그 run 에 한해 반영한다. 근거·날짜는 각 항목 note 에.
        for iid, ov in (_item_overrides().get(doc.get("id"), {}).get(url) or {}).items():
            if iid in stored:
                stored[iid] = {**stored[iid], **ov}

        # #37 은 페이지 실측이 아니라 국가×타입 baseline 값이다. 저장값 대신 현재
        # baseline 으로 다시 판정해 baseline 재측정이 재감사 없이 반영되게 한다 (2026-11-05).
        if (r.get("csr_ratio") or {}).get("status") == "baseline":
            ratio = _baseline_ratio(pt, url)
            for iid, mn in cr.ssr_min.items():
                if iid in stored and ratio is not None:
                    stored[iid] = {**stored[iid], "pass": ratio >= mn,
                                   "value": f"SSR {ratio*100:.0f}%"}

        c_passed = defaultdict(int)
        c_total = defaultdict(int)
        for iid, it in stored.items():
            cat = cr.category.get(iid)
            if cat is None:          # 현재 기준에서 비활성 (#5, #8 등)
                continue
            if it.get("pass") is None and iid not in cr.psi_rules:
                continue             # 저장 시점에 이미 N/A
            p = item_pass(iid, it, url, pt, cr, psi, psi_med,
                          jsonld_raw=(r.get("json_ld") or {}).get("raw"))
            if p is None:
                continue
            a = items_agg.setdefault(iid, {
                "label": cr.label[iid], "category": cat, "pass_cnt": 0, "applicable_n": 0})
            a["applicable_n"] += 1
            c_total[cat] += 1
            if p:
                a["pass_cnt"] += 1
                c_passed[cat] += 1

        r_passed = sum(c_passed.values())
        r_total = sum(c_total.values())
        for cat in cr.cats:
            cat_pass[cat] += c_passed[cat]
            cat_total[cat] += c_total[cat]
            cat_pts[cat] += round(c_passed[cat] / c_total[cat] * 100) if c_total[cat] else 0

        total = round(r_passed / r_total * 100) if r_total else 0
        total_sum += total
        hs = _hs_lookup(url)
        if hs:
            hs_pages.append((hs.get("content_type2") or "", hs.get("product") or "", pt, total))
        grade_dist[
            "Good" if total >= cr.grade.get("good", 90) else
            "Need Improvement" if total >= cr.grade.get("need_improvement", 70) else
            "Poor"
        ] += 1

    breakdown = {
        cat: {
            "label": cr.cat_label[cat],
            "points_avg": round(cat_pts[cat] / n, 2),
            "max": 100,
            "pass_rate": round(cat_pass[cat] / cat_total[cat], 4) if cat_total[cat] else None,
            "items_n": len([i for i, c in cr.category.items() if c == cat]),
        }
        for cat in cr.cats
    }
    items = {
        iid: {
            "label": a["label"], "category": a["category"],
            "pass_rate": round(a["pass_cnt"] / a["applicable_n"], 4) if a["applicable_n"] else None,
            "applicable_n": a["applicable_n"],
        }
        for iid, a in items_agg.items()
    }

    def _hs_group(idx):
        g = defaultdict(list)
        for row in hs_pages:
            g[row[idx]].append(row[3])
        return {k: {"n": len(v), "total_avg": round(sum(v) / len(v), 2)} for k, v in sorted(g.items())}
    hs_block = {
        "n": len(hs_pages),
        "total_avg": round(sum(x[3] for x in hs_pages) / len(hs_pages), 2) if hs_pages else None,
        "by_content_type2": _hs_group(0),
        "by_product": _hs_group(1),
        "by_page_type": _hs_group(2),
    }

    return {
        "sample_size": n,
        "excluded": dict(excluded),
        "hs": hs_block,
        "excluded_count": sum(excluded.values()),
        "total_avg": round(total_sum / n, 2),
        "max": 100,
        "grade_dist": dict(grade_dist),
        "breakdown": breakdown,
        "items": items,
        "agentic": agentic_summary(results, psi),
        "psi_coverage": {"measured": psi_measured, "estimated": n - psi_measured,
                         "rate": round(psi_measured / n, 4) if n else None},
    }


def agentic_summary(results, psi):
    """agentic-browsing 관측 집계. 9월 감사부터 채점 예정 — 지금은 관측만."""
    scores, audits = [], defaultdict(lambda: {"pass": 0, "measured": 0})
    for r in results:
        rec = psi.get(r["url"])
        if not rec or rec.get("error"):
            continue
        ag = rec.get("agentic") or {}
        if ag.get("score") is not None:
            scores.append(ag["score"])
        for aid, sc in (ag.get("audits") or {}).items():
            if sc is None:      # 평가 불가(WebMCP 미배포 등) — 분모에도 넣지 않는다
                continue
            audits[aid]["measured"] += 1
            if sc >= 1:
                audits[aid]["pass"] += 1
    if not scores and not audits:
        return None
    return {
        "measured_n": len(scores),
        "score_avg": round(sum(scores) / len(scores), 4) if scores else None,
        "audits": {a: {"pass_rate": round(v["pass"] / v["measured"], 4), "measured_n": v["measured"]}
                   for a, v in sorted(audits.items())},
    }


def pick_latest_runs():
    """국가별 최신 정식 run 1개씩. 백업/파생 파일 무시.

    미완성 run(status != "ok")은 후보에서 제외한다. 진행 중인 감사가 더 최신 날짜라는
    이유로 이전 완료본을 밀어내면, 표본이 절반만 찬 상태로 집계돼 점수가 왜곡된다
    (2026-08-28 UK 를 부분 데이터로 -3.9 오판한 사례).
    같은 날짜에 완료본이 여럿이면 성공 건수가 많은 것을 쓴다.
    """
    pat = re.compile(r"^([a-z][a-z_]*)_(\d{4}-\d{2}-\d{2})_run_[0-9a-f]+\.json$")
    best = {}
    for fn in os.listdir(RUNS):
        m = pat.match(fn)
        if not m:
            continue
        code, date = m.group(1), m.group(2)
        try:
            doc = json.load(open(os.path.join(RUNS, fn)))
        except Exception:
            continue
        if doc.get("status") != "ok":
            continue                      # 진행 중/중단된 run 은 집계하지 않는다
        ok = sum(1 for x in doc.get("summary", []) if (x.get("result") or {}).get("score"))
        rank = (date, ok)
        if code not in best or rank > best[code][0]:
            best[code] = (rank, fn)
    return {c: (v[0][0], v[1]) for c, v in best.items()}


def main():
    cr = Criteria()
    psi = load_psi_cache()
    latest = pick_latest_runs()
    countries, missing = {}, []

    for c in STRATEGIC:
        if c not in latest:
            missing.append(c)
            continue
        date, fn = latest[c]
        # 감사 날짜 이전에 잰 PSI 값은 쓰지 않는다 — 지난 측정 재사용 금지(2026-10-23 사용자 규칙).
        psi_c = {u: v for u, v in psi.items() if (v.get("fetched_at") or "")[:10] >= date}
        agg = aggregate_country(json.load(open(os.path.join(RUNS, fn))), cr, psi_c)
        if agg is None:
            missing.append(c)
            continue
        agg["date"], agg["run_file"] = date, fn
        agg["label"] = COUNTRY_LABELS.get(c, c.upper())
        countries[c] = agg

    wc = {c: v for c, v in countries.items() if c not in NON_WEIGHTED}
    sample_total = sum(v["sample_size"] for v in wc.values())
    weighted = sum(v["total_avg"] * v["sample_size"] for v in wc.values())
    excl = defaultdict(int)
    for v in countries.values():
        for k, num in v["excluded"].items():
            excl[k] += num

    out = {
        "countries": countries,
        "criteria": {
            "categories": {c: {"label": cr.cat_label[c],
                               "items_n": len([i for i, k in cr.category.items() if k == c])}
                           for c in cr.cats},
            "scored_items": len(cr.category),
        },
        "overall": {
            "countries": len(countries),
            "sample_total": sample_total,
            "excluded_total": sum(excl.values()),
            "excluded_breakdown": dict(excl),
            "total_avg_weighted": round(weighted / sample_total, 2) if sample_total else None,
            "missing": missing,
        },
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"[dashboard] {len(countries)}국 · 채점항목 {len(cr.category)}개 "
          f"({len(cr.cats)}개 카테고리) → {OUT}")
    if missing:
        print(f"[dashboard] 누락: {missing}")
    for c in STRATEGIC:
        v = countries.get(c)
        if v:
            print(f"  {v.get('label', c.upper()):<12} {v['total_avg']:5.1f}  "
                  f"n={v['sample_size']:<5} (제외 {v['excluded_count']})  {v['date']}")
    print(f"  가중평균 {out['overall']['total_avg_weighted']}  "
          f"(표본 {sample_total}, 제외 {sum(excl.values())} {dict(excl)})")


if __name__ == "__main__":
    main()
