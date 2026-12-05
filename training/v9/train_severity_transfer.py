# -*- coding: utf-8 -*-
"""12.5 步骤 2：跨作物迁移严重度头（ResNet18 + LAD 标量 + 作物辅任务）。

输出：models_v9/severity_transfer/{model.pt,config.json,severity_head_metrics.json}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from PIL import Image
from scipy.stats import spearmanr
from sklearn.metrics import roc_auc_score
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels" / "final_labels.parquet"
LAD = ROOT / "data_v9" / "features" / "lad_full.parquet"
CACHE = ROOT / "data_v9" / "cache" / "v2_256"
OUT = ROOT / "models_v9" / "severity_transfer"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
CROPS = ["rice", "durian", "coffee", "banana"]


def cache_name(image_id: str) -> str:
    return hashlib.sha1(image_id.encode()).hexdigest()[:20] + ".jpg"


def severity_label(row) -> float:
    s = float(row.severity)
    if row.crop == "rice":
        return {0.0: 0.0, 1.0: 0.33, 3.0: 1.0}.get(s, np.nan)
    if row.crop == "coffee":
        return s / 4.0
    return np.nan


class DS(Dataset):
    def __init__(self, df, train, size=224):
        self.df = df.reset_index(drop=True)
        self.train = train
        self.size = size
        from torchvision import transforms as T
        if train:
            self.tf = T.Compose([
                T.RandomResizedCrop(size, scale=(0.6, 1.0), ratio=(0.75, 1.33)),
                T.RandomHorizontalFlip(), T.RandomRotation(12),
                T.ColorJitter(0.2, 0.2, 0.2, 0.05),
                T.ToTensor(), T.Normalize(MEAN, STD)])
        else:
            self.tf = T.Compose([T.Resize(int(size * 256 / 224)), T.CenterCrop(size),
                                 T.ToTensor(), T.Normalize(MEAN, STD)])

    def __len__(self):
        return len(self.df)

    def __getitem__(self, i):
        r = self.df.iloc[i]
        p = CACHE / cache_name(r.image_id)
        try:
            im = Image.open(p if p.exists() else r.path).convert("RGB")
        except Exception:  # noqa: BLE001
            im = Image.new("RGB", (self.size, self.size), (128, 128, 128))
        scal = torch.tensor([
            float(np.clip(r.lad if pd.notna(r.lad) else 0.0, 0, 1)),
            float(np.clip((r.lesion_count if pd.notna(r.lesion_count) else 0.0) / 200.0, 0, 1)),
            float(np.clip((r.color_contrast if pd.notna(r.color_contrast) else 0.0) / 160.0, 0, 1)),
        ], dtype=torch.float32)
        return self.tf(im), scal, torch.tensor(float(r.label) if pd.notna(r.label) else np.nan,
                                              dtype=torch.float32), CROPS.index(str(r["crop"]))


class Head(nn.Module):
    def __init__(self):
        super().__init__()
        import torchvision.models as M
        m = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
        self.backbone = nn.Sequential(*list(m.children())[:-1])
        self.drop = nn.Dropout(0.2)
        self.sev = nn.Linear(512 + 3, 1)
        self.crop = nn.Linear(512 + 3, 4)

    def forward(self, x, s):
        f = self.backbone(x).flatten(1)
        z = self.drop(torch.cat([f, s], dim=1))
        return torch.sigmoid(self.sev(z)).squeeze(1), self.crop(z)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    random.seed(20261124); np.random.seed(20261124); torch.manual_seed(20261124)
    torch.cuda.manual_seed_all(20261124)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    OUT.mkdir(parents=True, exist_ok=True)

    lab = pd.read_parquet(LABELS, columns=["image_id", "crop", "class", "path", "severity",
                                           "severity_status", "group_id", "split"])
    lab = lab[(lab["severity_status"] == "assessed") &
              lab["crop"].isin(["rice", "coffee"])].copy()
    lab["label"] = [severity_label(r) for r in lab.itertuples(index=False)]
    lab = lab[lab["label"].notna()].copy()
    lad = pd.read_parquet(LAD)
    lab = lab.merge(lad, on="image_id", how="left")
    # 辅任务：未标注的榴莲/香蕉训练图只参与作物分类
    all_lab = pd.read_parquet(LABELS, columns=["image_id", "crop", "class", "path", "split"])
    aux = all_lab[(all_lab["split"] == "train") &
                  all_lab["crop"].isin(["durian", "banana"])].groupby("crop").head(4000).copy()
    aux = aux.reset_index(drop=True)
    aux = aux.merge(lad, on="image_id", how="left")
    aux["severity"] = np.nan
    aux["severity_status"] = "aux"
    aux["group_id"] = ""
    aux["label"] = np.nan
    tr = pd.concat([lab[lab["split"] == "train"], aux], ignore_index=True)
    tr = tr[tr["crop"].isin(CROPS)].reset_index(drop=True)
    va = lab[lab["split"] == "val"]
    te = lab[lab["split"] == "test"]
    print(json.dumps({"labels": len(lab), "train": len(tr), "val": len(va), "test": len(te),
                      "aux": len(aux), "by_crop": lab.groupby("crop").size().to_dict()}), flush=True)

    trl = DataLoader(DS(tr, True), batch_size=args.bs, shuffle=True, num_workers=args.workers,
                     pin_memory=True, drop_last=True, persistent_workers=args.workers > 0)
    val = DataLoader(DS(va, False), batch_size=128, shuffle=False,
                     num_workers=max(2, args.workers // 2), pin_memory=True)
    tel = DataLoader(DS(te, False), batch_size=128, shuffle=False,
                     num_workers=max(2, args.workers // 2), pin_memory=True)

    model = Head().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, len(trl)) * args.epochs)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")
    reg, ce = nn.SmoothL1Loss(), nn.CrossEntropyLoss()
    best_mae, best_ep = 1e9, 0

    def eval_loader(loader):
        model.eval()
        ps, ys, cs = [], [], []
        with torch.no_grad():
            for x, s, y, c in loader:
                p, cl = model(x.to(device), s.to(device))
                ps.append(p.cpu()); ys.append(y); cs.append(c)
        return torch.cat(ps).numpy(), torch.cat(ys).numpy(), torch.cat(cs).numpy()

    for ep in range(1, args.epochs + 1):
        model.train(); run = 0.0; seen = 0
        for x, s, y, c in trl:
            x, s, y, c = x.to(device), s.to(device), y.to(device), c.to(device)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                p, cl = model(x, s)
                mask = ~torch.isnan(y)
                loss = reg(p[mask], y[mask]) + 0.2 * ce(cl, c)
            scaler.scale(loss).backward(); scaler.step(opt); scaler.update(); sched.step()
            run += float(loss.item()) * y.size(0); seen += y.size(0)
        pv, yv, _ = eval_loader(val)
        mae = float(np.mean(np.abs(pv - yv)))
        print(json.dumps({"epoch": ep, "loss": round(run / seen, 4), "val_mae": round(mae, 4)}), flush=True)
        if mae < best_mae:
            best_mae, best_ep = mae, ep
            torch.save({"state_dict": model.state_dict(), "epoch": ep, "val_mae": mae,
                        "crops": CROPS}, OUT / "model.pt")

    ck = torch.load(OUT / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    pt, yt, ct = eval_loader(tel)
    pv, yv, cv = eval_loader(val)
    metrics = {"labels": len(lab), "train": len(tr), "val": len(va), "test": len(te),
               "best_epoch": best_ep, "val_mae": round(float(np.mean(np.abs(pv - yv))), 4),
               "test_mae": round(float(np.mean(np.abs(pt - yt))), 4)}
    for name, p, y, c in (("val", pv, yv, cv), ("test", pt, yt, ct)):
        per = {}
        sub = te if name == "test" else va
        for crop, i in (("rice", 0), ("coffee", 2)):
            m = c == i
            if m.sum() > 5:
                yy = (y[m] > 0).astype(int)
                per[crop] = {"n": int(m.sum()), "auc_healthy_vs_disease":
                             round(float(roc_auc_score(yy, p[m])), 4) if len(set(yy)) > 1 else None,
                             "spearman_s0_lad": None}
                mm = (sub["crop"] == crop).to_numpy()
                if mm.sum() > 5:
                    rho = spearmanr(p[m], sub["lad"].to_numpy()[mm], nan_policy="omit").statistic
                    per[crop]["spearman_s0_lad"] = round(float(rho), 4) if np.isfinite(rho) else None
        metrics[name] = per
    (OUT / "config.json").write_text(json.dumps({
        "arch": "resnet18", "size": 224, "scalars": ["lad", "lesion_count/200", "color_contrast/160"],
        "label_map": {"rice": {"0": 0.0, "1": 0.33, "3": 1.0}, "coffee": "severity/4"},
        "crops": CROPS, "seed": 20261124}, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "severity_head_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
