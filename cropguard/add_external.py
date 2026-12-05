# -*- coding: utf-8 -*-
"""把外部新增数据集并入一份新清单（不改 data_v2/manifest.csv）。"""
from __future__ import annotations
import hashlib
from pathlib import Path
from PIL import Image
import pandas as pd
from . import config

LABEL_MAP = {"Leaf_Algal":"algal","Leaf_Blight":"blight","Leaf_Colletotrichum":"anthracnose",
             "Leaf_Healthy":"healthy","Leaf_Phomopsis":"phomopsis","Leaf_Rhizoctonia":"rhizoctonia"}
ROOT = config.ROOT / "data_v3" / "external" / "kaggle" / "durian_subset2"

def feats(p: Path):
    raw=p.read_bytes()
    sha=hashlib.sha256(raw).hexdigest()
    with Image.open(p) as im:
        w,h=im.size
        px=list(im.convert("L").resize((9,8),Image.BILINEAR).getdata())
    bits=0
    for r in range(8):
        for c in range(8): bits=(bits<<1)|(1 if px[r*9+c]>px[r*9+c+1] else 0)
    return sha,f"{bits:016x}",w,h

def build():
    man=pd.read_csv(config.DATA/"manifest.csv")
    rows=[]
    for p in ROOT.rglob("*.jpg"):
        cls=p.parent.name
        if cls not in LABEL_MAP: continue
        sha,dh,w,h=feats(p)
        rows.append({"image_id":f"kaggle_s2_{sha[:12]}","crop":"durian","label":LABEL_MAP[cls],
                     "label_raw":cls,"source":"kaggle_durian_subset2","path":str(p.resolve()).replace("\\","/"),
                     "sha256":sha,"dhash64":dh,"width":w,"height":h,"group":sha,
                     "split":"train","split_hint":"","license":"Apache-2.0"})
    add=pd.DataFrame(rows)
    out=pd.concat([man,add[man.columns]],ignore_index=True)
    dst=config.ROOT/"data_v3"/"manifest_aug.csv"
    out.to_csv(dst,index=False,encoding="utf-8-sig")
    print(f"[aug] base {len(man)} + new {len(add)} = {len(out)} -> {dst}")
    print(add.groupby("label").size().to_dict())

if __name__=="__main__": build()
