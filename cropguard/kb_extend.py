# -*- coding: utf-8 -*-
"""补齐 KB 覆盖：为 11 个缺失的榴莲类建立“显式未收录”条目，不编造危害/减产数字。"""
from __future__ import annotations
import json
from . import config
from .taxonomy import classes_for

SRC=config.ROOT/'data'/'risk'/'risk_kb.json'
DST=config.ROOT/'data_v3'/'risk_kb_extended.json'

def build():
    kb=json.loads(SRC.read_text(encoding='utf-8'))
    hz=kb.setdefault('hazard',{}).setdefault('durian',{})
    ls=kb.setdefault('loss',{}).setdefault('durian',{})
    added=[]
    for k,v in classes_for('durian').items():
        if k in hz: continue
        hz[k]={'level':'unknown','basis':None,'status':'not_curated','source':None,
               'host':None,'symptom':None,'environment':None,'transmission':None,'control':None,
               'zh':v.get('zh'),'note':'知识库未收录；禁止输出危害等级、减产或防治建议'}
        ls[k]={'pct_range':None,'qualitative':None,'source':None,'status':'not_curated'}
        added.append(k)
    kb['kb_version']='v3-extended-20261115'
    kb['coverage']={'durian':len(hz),'rice':len(kb.get('loss',{}).get('rice',{})),
                    'durian_missing':len(added)}
    DST.write_text(json.dumps(kb,ensure_ascii=False,indent=1),encoding='utf-8')
    print('added',len(added),'placeholder entries ->',DST)
    print(added)

if __name__=='__main__': build()
