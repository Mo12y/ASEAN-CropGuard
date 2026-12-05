# -*- coding: utf-8 -*-
"""在独立新来源测试集（external_test）上评测对照模型，回答跨来源泛化。"""
from __future__ import annotations
import argparse, json
from pathlib import Path
import numpy as np, pandas as pd, torch, torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from torchvision.models import resnet18, resnet50
from . import config

class DS(Dataset):
    def __init__(self, df, c2i, tf):
        self.d=df.reset_index(drop=True); self.c2i=c2i; self.tf=tf
    def __len__(self): return len(self.d)
    def __getitem__(self,i):
        with Image.open(self.d.path[i]) as im: x=self.tf(im.convert('RGB'))
        return x, self.c2i[self.d.label[i]]

def run(model_dir, manifest='data_v3/manifest_holdout.csv'):
    root=config.ROOT
    ck=torch.load(root/model_dir/'model.pt',map_location='cpu',weights_only=False)
    classes=ck['classes']; c2i={c:i for i,c in enumerate(classes)}
    m={'resnet18':resnet18,'resnet50':resnet50}[ck['arch']](weights=None)
    m.fc=nn.Linear(m.fc.in_features,len(classes)); m.load_state_dict(ck['state_dict'])
    dev=torch.device('cuda' if torch.cuda.is_available() else 'cpu'); m=m.to(dev).eval()
    tf=transforms.Compose([transforms.Resize(240),transforms.CenterCrop(224),transforms.ToTensor(),
        transforms.Normalize([0.485,0.456,0.406],[0.229,0.224,0.225])])
    man=pd.read_csv(root/manifest); ext=man[(man.crop=='durian')&(man.split=='external_test')]
    dl=DataLoader(DS(ext,c2i,tf),batch_size=128)
    zs=[];ys=[]
    with torch.no_grad():
        for x,y in dl:
            zs.append(m(x.to(dev)).float().cpu().numpy()); ys.append(y.numpy())
    z=np.concatenate(zs); y=np.concatenate(ys); p=torch.softmax(torch.tensor(z),1).numpy()
    pred=p.argmax(1)
    from sklearn.metrics import f1_score
    res={'model':str(model_dir),'n':int(len(y)),'acc':round(float((pred==y).mean()),4),
         'macro_f1':round(float(f1_score(y,pred,average='macro')),4),
         'ece15':round(float(np.mean([abs((pred==y)[(p.max(1)>i/15)&(p.max(1)<=(i+1)/15)].mean()
                 - p.max(1)[(p.max(1)>i/15)&(p.max(1)<=(i+1)/15)].mean())
                 if ((p.max(1)>i/15)&(p.max(1)<=(i+1)/15)).sum() else 0 for i in range(15)])),4)}
    print(json.dumps(res,ensure_ascii=False,indent=1))
    return res

if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--model-dir',required=True); a=ap.parse_args()
    run(Path(a.model_dir))
