# -*- coding: utf-8 -*-
"""构建带专家严重度标签的独立清单（3 类：healthy / mild / severe）。

来源：Kaggle isaacritharson/severity-based-rice-leaf-diseases-dataset（Mendeley/UCI 派生，专家分级）。
原包只有 train(2826) / validation(180)；本脚本把 validation 作为独立 test，
train 内按类别 9:1 划出 val（按图像 sha 分组，组间不重叠）。
"""
from __future__ import annotations
import hashlib, io, zipfile
from pathlib import Path
import pandas as pd
from PIL import Image
from . import config

ZIP = config.ROOT/'data_v3'/'external'/'kaggle'/'isaacritharson_severity.zip'
OUT_DIR = config.ROOT/'data_v3'/'external'/'kaggle'/'severity'
COLS = ['image_id','crop','label','label_raw','source','path','sha256','dhash64','width','height','group','split','split_hint','license']

def feats(raw):
    sha=hashlib.sha256(raw).hexdigest()
    im=Image.open(io.BytesIO(raw)); w,h=im.size
    px=list(im.convert('L').resize((9,8),Image.BILINEAR).getdata())
    bits=0
    for r in range(8):
        for c in range(8): bits=(bits<<1)|(1 if px[r*9+c]>px[r*9+c+1] else 0)
    return sha,f'{bits:016x}',w,h

def sev(name):
    n=name.lower()
    if 'healthy' in n: return 'healthy'
    if 'mild' in n: return 'mild'
    if 'severe' in n: return 'severe'
    return None

def build():
    if not ZIP.exists(): raise FileNotFoundError(ZIP)
    z=zipfile.ZipFile(ZIP); rows=[]
    for e in z.infolist():
        if e.is_dir() or not e.filename.lower().endswith(('.jpg','.jpeg','.png')): continue
        parts=e.filename.split('/')
        cls=parts[2] if len(parts)>2 else ''
        s=sev(cls)
        if s is None: continue
        folder=parts[1].lower()
        raw=z.read(e)
        sha,dh,w,h=feats(raw)
        p=OUT_DIR/e.filename; p.parent.mkdir(parents=True,exist_ok=True)
        if not p.exists(): p.write_bytes(raw)
        rows.append({'image_id':f'sev_{sha[:12]}','crop':'rice','label':s,'label_raw':cls,
                     'source':'kaggle_severity','path':str(p.resolve()).replace('\\','/'),
                     'sha256':sha,'dhash64':dh,'width':w,'height':h,'group':sha,
                     'split':'test' if folder.startswith('valid') else 'train',
                     'split_hint':folder,'license':'see Kaggle dataset page'})
    df=pd.DataFrame(rows)
    # train 内按类别 9:1 划 val
    out=[]
    for lab,g in df[df.split=='train'].groupby('label'):
        g=g.sample(frac=1,random_state=42).reset_index(drop=True)
        k=max(1,int(len(g)*0.1)); g.loc[:k-1,'split']='val'; out.append(g)
    train_val=pd.concat(out,ignore_index=True)
    df=pd.concat([train_val,df[df.split=='test']],ignore_index=True)
    dst=config.ROOT/'data_v3'/'severity_manifest.csv'
    df.to_csv(dst,index=False,encoding='utf-8-sig')
    print('severity manifest',len(df),'->',dst)
    print(df.groupby(['split','label']).size().to_dict())

if __name__=='__main__': build()
