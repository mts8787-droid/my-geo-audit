import json,re,collections,sys
S=sys.argv[1]
feat=r"(TurboWash\w*|AI ?DD|AI Direct ?Drive|Direct ?Drive|Inverter|ThinQ|TrueSteam|Steam|Allergiene|EasyLoad|ezDispense|Styler|WashTower|AI Sensing|6 ?Motion|Smart Diagnosis|TwinWash|SideKick|Pet Care|ColdWash|Dual Inverter|Instaview|Craft Ice|AI Wash|AI ?Sensor)"
rows=json.load(open(f'{S}/data/US_WM_rows.json'))
sents=[]
for r in rows:
  for line in r['response_text'].split('\n'):
    lgcite=('lg.com' in line)
    for s in re.split(r'(?<=[.!?])\s+(?=[A-Z*])',line):
      if re.search(feat,s,re.I) and len(s)>30: sents.append(('US',s.strip(),lgcite))
for r in json.load(open(f'{S}/data/ev_de33.json')):
  if r['brand']=='LG' or 'LG' in r['evidence']:
    sents.append(('DE',r['evidence'].strip(),'lg.com' in (r['evidence']+(r['url'] or ''))))
forms=collections.OrderedDict([
 ('A 라벨:설명  "**X:** ..."', r"^\W*\*\*[^*]{2,60}\*\*\s*[:：]|^\W*\*\*[^*]{2,60}[:：]\*\*"),
 ('B 대시 설명 "**X** — ..."', r"\*\*[^*]{2,60}\*\*\s*[—–]\s"),
 ('C 괄호 설명 "X (which uses ...)"', r"\((?:which|that|it|das|die|der)\b[^)]{8,}\)"),
 ('D 작동원리 "X uses/works by ... to"', r"\b(?:uses?|works by|employs|relies on|nutzt|verwendet|arbeitet mit)\b"),
 ('E 계사 "X is a/an ..."', r"\b(?:is|are|ist|sind) (?:an?|the|ein|eine)\b"),
 ('F 효과 "X reduces/eliminates/...“', r"\b(?:reduc|eliminat|remov|prevent|cut|save|kill|reduziert|entfernt|spart)\w*"),
 ('G 수치 포함', r"\d"),
 ('H 출처귀속 "LG says/explains/according to LG"', r"\b(?:LG (?:says|states|explains|claims|notes)|according to LG|laut LG|LG (?:gibt an|erklärt))"),
])
c=collections.Counter(); cl=collections.Counter(); ex=collections.defaultdict(list)
for cc,s,lg in sents:
  for k,p in forms.items():
    if re.search(p,s,re.I):
      c[k]+=1; cl[k]+=lg
      if len(ex[k])<5: ex[k].append(f'[{cc}{" lg.com" if lg else ""}] {s[:230]}')
print('LG 기능 언급 문장',len(sents),' lg.com 인용',sum(x[2] for x in sents))
for k in forms: print(f'{k:40s} {c[k]:4d}  (lg.com 인용 {cl[k]})')
for k in forms:
  print('\n==',k); [print('  ',e) for e in ex[k]]
print('\n== lg.com 인용 문장 전체 샘플')
for cc,s,lg in [x for x in sents if x[2]][:25]: print(f'  [{cc}] {re.sub(r"!\[\]\([^)]*\)","",s)[:260]}')
