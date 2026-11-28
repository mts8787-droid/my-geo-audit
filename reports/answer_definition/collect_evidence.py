import csv,re,io,sys,json,collections
csv.field_size_limit(10**9)
out=[]
for path in sys.argv[2:]:
  t=open(path,encoding='utf-8-sig').read()
  t=re.sub(r'\\([_*#\[\]()\-.!>+`|~&])',r'\1',t)
  rd=csv.DictReader(io.StringIO(t)); n=0
  try:
    for r in rd:
      n+=1
      ev=(r.get('evidence') or '').strip()
      if not ev: continue
      out.append({k:r.get(k) for k in ['country','product','brand','lv2','lv3','evidence','url','citation_text','citation_link_status','answer_id']})
  except Exception as e: print('cut',path,n,e,file=sys.stderr)
  print(path.split('/')[-1],n,file=sys.stderr)
# dedupe by (answer, evidence)
seen=set(); d=[]
for r in out:
  k=(r['answer_id'],r['evidence'])
  if k in seen: continue
  seen.add(k); d.append(r)
json.dump(d,open(sys.argv[1],'w'),ensure_ascii=False)
print('evidence rows',len(d),collections.Counter(r['lv2'] for r in d).most_common(),file=sys.stderr)
