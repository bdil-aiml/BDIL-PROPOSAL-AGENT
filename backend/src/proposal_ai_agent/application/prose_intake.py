"""Conservative deterministic prose relations; never fabricates absent specifications."""
from __future__ import annotations
import json,re

END=r"(?=\.(?:\s|$)|[;\n]|$)"
VALUE=r"(?P<value>[^;\n]+?)"+END

def extract_prose(text):
    values={};evidence={};conflicts=set()
    def add(path,value,start,end,modality='EXPLICIT_STATEMENT'):
        if path in conflicts:return
        if path in values and values[path]!=value:
            conflicts.add(path);values.pop(path);evidence.pop(path,None);return
        values[path]=value
        evidence[path]=json.dumps({'authority':'USER_SUPPLIED','start':start,'end':end,'source_text':text[start:end],'modality':modality},ensure_ascii=False)
    patterns={
        'project_name':r"(?:the\s+)?(?:fictional\s+)?project(?:\s+name)?\s+is\s+",
        'purpose':r"(?:its\s+|the\s+)?purpose\s+is\s+",
        'objective':r"(?:its\s+|the\s+)?objective\s+is\s+",
        'scope':r"(?:its\s+|the\s+)?scope\s+(?:is\s+|restricted\s+to\s+)",
        'technical_submission.challenge':r"(?:has\s+the\s+)?challenge\s+(?:is|of)\s+",
        'technical_submission.ip_clause':r"(?:an?\s+)?IP\s+clause\s+(?:is|of)\s+",
        'shipping_facts.jurisdiction':r"(?:has\s+)?jurisdiction\s+(?:is\s+)?",
        'shipping_facts.total_elapsed_duration':r"total\s+elapsed\s+duration\s+is\s+",
        'technical_submission.submission_constraint':r"(?:the\s+)?submission\s+constraint\s+is\s+",
    }
    for path,prefix in patterns.items():
        for match in re.finditer(prefix+VALUE,text,re.I):
            value=match.group('value').strip()
            start=match.start('value');add(path,value,start,start+len(value))
    # Explicit fictional names are delimited by a grammatical relation, never guessed from capitals.
    for match in re.finditer(r"(?i:\b(?:for\s+)?fictional\s+)(?P<value>[A-Z][^,.\n]+?)(?=,|\s+(?i:is|has|requires|requests|targets|lists|uses|concerns|needs|describes|proposes|metrics\s+are|proposed\s+locations)\b)",text):
        if match.group('value').lower().startswith('project '):continue
        add('project_name',match.group('value'),match.start('value'),match.end('value'))
    # Explicit subject/purpose relation and jurisdiction wording retain source spans.
    for match in re.finditer(r"purpose\s+of\s+fictional\s+(?P<name>[^,.\n]+?)\s+is\s+"+VALUE,text,re.I):
        add('project_name',match.group('name'),match.start('name'),match.end('name'))
        add('purpose',match.group('value'),match.start('value'),match.end('value'))
    for match in re.finditer(r"concerns\s+(?P<value>[^;.\n]+?)\s+jurisdiction\b",text,re.I):
        add('shipping_facts.jurisdiction',match.group('value'),match.start('value'),match.end('value'))
    for match in re.finditer(r"(?:proposed\s+locations\s+are|proposes)\s+"+VALUE,text,re.I):
        raw=re.split(r',\s*with\b',match.group('value'),maxsplit=1,flags=re.I)[0]
        parts=list(re.finditer(r"[^,]+?(?=,|\s+and\s+|$)",raw))
        locations=[]
        for part in parts:
            value=part.group().strip()
            if not value or value.lower()=='and':continue
            # Match source words without converting units or inventing approval.
            if value.lower().startswith('and '):value=value[4:]
            locations.append(value)
        add('shipping_facts.proposed_locations',locations,match.start('value'),match.end('value'))
    for match in re.finditer(r"no\s+approved\s+locations(?:\s+yet)?",text,re.I):
        add('shipping_facts.approved_locations',[],match.start(),match.end(),'EXPLICIT_ABSENCE_STATEMENT')
    for match in re.finditer(r"(?P<value>Site\s+[^;,.\n]+?)\s+is\s+explicitly\s+approved\b",text,re.I):
        add('shipping_facts.approved_locations',[match.group('value')],match.start('value'),match.end('value'),'EXPLICIT_APPROVAL_STATEMENT')
    for match in re.finditer(r"site\s+requirement\s+values:\s*"+VALUE,text,re.I):
        for item in re.finditer(r"(?P<key>[a-z][a-z ]+?)\s+is\s+(?P<value>\d+(?:\.\d+)?\s+[a-z ]+?)(?=\s+and\s+|$)",match.group('value'),re.I):
            start=match.start('value')+item.start('value')
            add('shipping_facts.site_requirement_values.'+re.sub(r'^and\s+', '', item.group('key').strip(), flags=re.I),item.group('value').strip(),start,start+len(item.group('value').strip()))
    for match in re.finditer(r"metrics\s+are\s+(?P<key>[a-z][a-z ]+?):\s*"+VALUE,text,re.I):
        add('shipping_facts.metrics.'+match.group('key').strip(),match.group('value'),match.start('value'),match.end('value'),'REQUESTED_TARGET' if 'target' in match.group('key').lower() else 'EXPLICIT_STATEMENT')
    modules=list(re.finditer(r"\bModule\s+([1-6])\s+is\s+"+VALUE,text,re.I))
    for i,match in enumerate(modules):
        base='module_facts.module_'+match.group(1)
        add(base+'.name',match.group('value').strip(),match.start('value'),match.end('value'))
        section_end=modules[i+1].start() if i+1<len(modules) else len(text)
        region=text[match.end():section_end];offset=match.end()
        for field,prefix in [('introduction',r"(?:its\s+)?introduction\s+is\s+"),('platform_specifications.voltage',r"(?:its\s+)?platform\s+voltage\s+specification\s+is\s+")]:
            for child in re.finditer(prefix+VALUE,region,re.I):
                value=child.group('value').strip()
                add(base+'.'+field,[value] if field=='introduction' else value,offset+child.start('value'),offset+child.end('value'))
    # Retain numeric target modality verbatim in the fact, so prompting cannot silently assert performance.
    targets={'mtow':'maximum takeoff weight','endurance':'endurance','range_los':'line-of-sight range'}
    for path,label in targets.items():
        for match in re.finditer(r"(?P<value>"+label+r"\s+target\s+(?:is|of)\s+\d+(?:\.\d+)?\s*(?:kg|g|min|minutes|h|hours|km|m))\b",text,re.I):
            add(path,match.group('value'),match.start('value'),match.end('value'),'REQUESTED_TARGET')
    facts={}
    for path,value in values.items():
        cursor=facts;parts=path.split('.')
        for part in parts[:-1]:cursor=cursor.setdefault(part,{})
        cursor[parts[-1]]=value
    if facts:facts['provenance']=evidence
    return facts,sorted(conflicts)
