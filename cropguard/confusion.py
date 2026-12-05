# -*- coding: utf-8 -*-
"""生成原图管线 test 集的混淆矩阵（供前端 ECharts 热力图读取）。"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np, pandas as pd, torch, torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from torchvision.models import resnet18, resnet50
from . import config

class DS(Dataset):
    def __init__(self, d, c2i, tf): self.d=d.reset_index(drop=True); self.c2i=c2i; self.tf=tf
    def __len__(self): return len(self.d)
    def __getitem__(self,i):
        with Image.open(self.d.path[i]) as im: x=self.tf(im.convert('RGB'))
        return x, self.c2i[self.d.label[i]]

def run(crop='durian'):
    ck=torch.load(config.MODELS/crop/'model.pt',map_location='cpu',weights_only=False)
    classes=ck['classes']; c2i={c:i for i,c in enumerate(classes)}
    m={'resnet18':resnet18,'resnet50':resnet50}[ck['arch']](weights=None)
    m.fc=nn.Linear(m.fc.in_features,len(classes)); m.load_state_dict(ck['state_dict'])
    dev=torch.device('cuda' if torch.cuda.is_available() else 'cpu'); m=m.to(dev).eval()
    tf=transforms.Compose([transforms.Resize(240),transforms.CenterCrop(224),transforms.ToTensor(),
        transforms.Normalize([0.485,0.456,0.406],[0.229,0.224,0.225])])
    man=pd.read_csv(config.DATA/'manifest.csv')
    te=man[(man.crop==crop)&(man.split=='test')&(man.label.isin(classes))]
    dl=DataLoader(DS(te,c2i,tf),batch_size=128)
    ys=[];ps=[]
    with torch.no_grad():
        for x,y in dl:
            ps.append(m(x.to(dev)).argmax(1).cpu().numpy()); ys.append(y.numpy())
    y=np.concatenate(ys); p=np.concatenate(ps)
    mat=np.zeros((len(classes),len(classes)),dtype=int)
    for a,b in zip(y,p): mat[a,b]+=1
    out={'available':True,'crop':crop,'labels':classes,'matrix':mat.tolist(),'n':int(len(y))}
    d=config.ROOT/'models_v3'/'confusion'; d.mkdir(parents=True,exist_ok=True)
    (d/f'{crop}.json').write_text(json.dumps(out,ensure_ascii=False),encoding='utf-8')
    print('confusion',crop,len(y),'rows',len(classes))
    return out

if __name__=='__main__':
    import sys; run(sys.argv[1] if len(sys.argv)>1 else 'durian')
