import json,re,sys,collections
forms=collections.OrderedDict([
 ('D1 정의 "X is a/refers to/means"', r"\b(?:is an?|are an?|refers to|means|stands for|is short for|is a type of|is designed to)\b"),
 ('D2 코드 의미 "E1/CH05 ... indicates/means"', r"\b(?:[A-Z]{1,3}\d{1,3}|[A-Z]{2}|\b[A-Z]-?\d)\b[^.]{0,40}\b(?:indicates?|means|signals?|code|error)\b|\b(?:error|code)\b[^.]{0,20}\b[A-Z]{1,3}-?\d{1,3}\b"),
 ('C1 원인 "caused by/because/usually due to"', r"\b(?:caused by|because|due to|usually|often|typically|common cause|can be|may be)\b"),
 ('C3 정상/서비스 판정 "normal/needs service"', r"\b(?:is normal|normal(?:ly)?|technician|service center|warranty|repair)\b"),
 ('S 해결 지시 "Check/Clean/Reset..."', r"^\W*(?:\*\*[^*]+\*\*\W*)?(?:Check|Clean|Reset|Turn|Unplug|Make sure|Ensure|Press|Remove|Replace|Try|Contact|Call|Restart|Set|Wait)\b"),
 ('B 대시/라벨 "**X** — / X:"', r"\*\*[^*]{2,60}\*\*\s*[—–:]|^\W*\*\*[^*]{2,60}:\*\*"),
 ('N 수치', r"\d"),
])
for path in sys.argv[1:]:
  d=json.load(open(path)); d=[r for r in d if r['brand']=='LG' or 'LG' in r['evidence']] or d
  print(f"\n##### {path.split('/')[-1]}  {d[0]['country']} {d[0]['product']} lv2={d[0]['lv2']}  n={len(d)}")
  lg=lambda r: ('lg.com' in r['evidence']) or ('lg.com' in (r['url'] or ''))
  print(' lg.com 인용', sum(lg(r) for r in d), ' citation_status',collections.Counter(r['citation_link_status'] for r in d).most_common(4))
  c=collections.Counter(); cl=collections.Counter(); ex=collections.defaultdict(list)
  for r in d:
    s=re.sub(r'!\[\]\([^)]*\)','',r['evidence']).strip()
    for k,p in forms.items():
      if re.search(p,s):
        c[k]+=1; cl[k]+=lg(r)
        if len(ex[k])<4: ex[k].append(('[lg] ' if lg(r) else '')+s[:200])
  for k in forms: print(f'  {k:42s} {c[k]:4d} (lg.com {cl[k]})')
  for k in list(forms)[:6]:
    for e in ex[k][:3]: print(f'     {k[:2]}| {e}')
