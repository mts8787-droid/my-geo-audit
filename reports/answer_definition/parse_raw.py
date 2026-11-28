import csv,re,sys,io,json
csv.field_size_limit(10**9)
t=open(sys.argv[1],encoding='utf-8-sig').read()
t=re.sub(r'\\([_*#\[\]()\-.!>+`|~])',r'\1',t)
rows=[]
try:
  for r in csv.DictReader(io.StringIO(t)): rows.append(r)
except Exception as e: print('stop',e,file=sys.stderr)
rows=[r for r in rows if r.get('response_text')]
print(len(rows),file=sys.stderr)
json.dump(rows,open(sys.argv[2],'w'),ensure_ascii=False)
