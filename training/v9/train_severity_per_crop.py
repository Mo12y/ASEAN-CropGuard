# -*- coding: utf-8 -*-
"""12.9 步骤 3：分作物严重度头——用 12.5 的 severity_transfer 权重初始化，再按本作物数据微调。

初始化来源（设计 12.9 步骤 3）：
  骨干  <- models_v9/<crop>_clf/model.pt（该作物病种模型，已在本作物数据上训练）
  严重度头 <- models_v9/severity_transfer/model.pt 的 sev 层（12.5 的迁移头）
目标：本作物的图像级 s0（data_v9/labels/severity_s0.parquet，12.5 产出）。
输出：
  models_v9/<crop>_clf/severity_head.pt
  models_v9/<crop>_clf/severity.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from PIL import Image
from scipy.stats import spearmanr
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels" / "final_labels.parquet"
S0 = ROOT / "data_v9" / "labels" / "severity_s0.parquet"
LAD = ROOT / "data_v9" / "features" / "lad_full.parquet"
CACHE = ROOT / "data_v9" / "cache" / "v2_256"
TRANSFER = ROOT / "models_v9" / "severity_transfer"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
BACKBONE_MAP = {"conv1.": "backbone.0.", "bn1.": "backbone.1.", "layer1.": "backbone.4.",
                "layer2.": "backbone.5.", "layer3.": "backbone.6.", "layer4.": "backbone.7."}


def cache_name(image_id: str) -> str:
    return hashlib.sha1(image_id.encode()).hexdigest()[:20] + ".jpg"


class DS(Dataset):
    def __init__(self, paths, scal, target, size):
        self.paths = paths
        self.scal = scal
        self.target = target
        self.size = size
        from torchvision import transforms as T
        self.tf = T.Compose([T.Resize(int(size * 256 / 224)), T.CenterCrop(size),
                             T.ToTensor(), T.Normalize(MEAN, STD)])

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        try:
            im = Image.open(self.paths[i]).convert("RGB")
        except Exception:  # noqa: BLE001
            im = Image.new("RGB", (self.size, self.size), (128, 128, 128))
        return self.tf(im), torch.from_numpy(self.scal[i]), float(self.target[i])


class Head(nn.Module):
    """与 severity_transfer 完全同构，便于直接搬运 sev 层权重。"""

    def __init__(self):
        super().__init__()
        import torchvision.models as M
        m = M.resnet18(weights=None)
        self.backbone = nn.Sequential(*list(m.children())[:-1])
        self.drop = nn.Dropout(0.2)
        self.sev = nn.Linear(512 + 3, 1)

    def forward(self, x, s):
        f = self.backbone(x).flatten(1)
        z = self.drop(torch.cat([f, s], 1))
        return torch.sigmoid(self.sev(z)).squeeze(1)


def init_backbone(model, cls_path):
    ck = torch.load(cls_path, map_location="cpu", weights_only=False)
    sd = ck["state_dict"]
    mov, matched = {}, []
    for k, v in sd.items():
        for old, new in BACKBONE_MAP.items():
            if k.startswith(old):
                mov[new + k[len(old):]] = v
                matched.append(k)
                break
    missing, unexpected = model.load_state_dict(mov, strict=False)
    return {"from": str(cls_path.relative_to(ROOT)).replace("\\", "/"),
            "matched_tensors": len(matched), "moved": len(mov),
            "missing_after": len(missing), "unexpected": len(unexpected),
            "cls_epoch": int(ck.get("epoch", -1)), "cls_val_macro_f1": ck.get("val_macro_f1")}


def init_sev(model):
    ck = torch.load(TRANSFER / "model.pt", map_location="cpu", weights_only=False)
    sd = ck["state_dict"]
    w = sd["sev.weight"]
    if w.shape != model.sev.weight.shape:
        raise RuntimeError(f"sev shape mismatch {tuple(w.shape)} vs {tuple(model.sev.weight.shape)}")
    model.sev.weight.data.copy_(w)
    model.sev.bias.data.copy_(sd["sev.bias"])
    return {"from": "models_v9/severity_transfer/model.pt", "sev_shape": list(w.shape),
            "transfer_epoch": int(ck.get("epoch", -1))}


@torch.no_grad()
def predict(model, loader, device):
    model.eval()
    ps, ys = [], []
    for x, s, y in loader:
        ps.append(model(x.to(device), s.to(device)).float().cpu())
        ys.append(y)
    return torch.cat(ps).numpy(), torch.cat(ys).numpy()


def rho(a, b):
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return None, int(m.sum())
    r = spearmanr(a[m], b[m]).statistic
    return (None if not np.isfinite(r) else round(float(r), 4)), int(m.sum())


def level3(v, cuts=(0.33, 0.67)):
    """三档：健康 / 轻度 / 重度。cuts 可换成本作物自己的 s0 三分位。"""
    lo, hi = cuts
    return np.where(v < lo, 0, np.where(v < hi, 1, 2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", required=True)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--bs", type=int, default=128)
    ap.add_argument("--size", type=int, default=192)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    torch.manual_seed(20261124); np.random.seed(20261124)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    out = ROOT / "models_v9" / f"{args.crop}_clf"
    if not out.exists():
        raise RuntimeError(f"missing {out}; 先跑 training/v9/train_unified.py --crop {args.crop}")

    lab = pd.read_parquet(LABELS, columns=["image_id", "crop", "class", "path", "split"])
    s0 = pd.read_parquet(S0, columns=["image_id", "s0"])
    lad = pd.read_parquet(LAD, columns=["image_id", "lad", "lesion_count", "color_contrast"])
    d = (lab[(lab["crop"] == args.crop) & (~lab["class"].str.startswith("xd_"))]
         .merge(s0, on="image_id", how="left").merge(lad, on="image_id", how="left"))
    d = d[d["split"].isin(["train", "val", "test"]) & d["s0"].notna()].copy()
    d["path"] = [str(CACHE / cache_name(i)) if (CACHE / cache_name(i)).exists() else p
                 for i, p in zip(d["image_id"], d["path"])]
    tr, va, te = d[d["split"] == "train"], d[d["split"] == "val"], d[d["split"] == "test"]
    # 固定 0.33/0.67 只适用 0–1 尺度的作物；香蕉 s0 定标在 0–0.199（CIRAD 病程尺度），
    # 用固定阈值会让全部样本落进同一档、macro-F1 退化成 1/3。这里同时给出本作物三分位口径。
    cuts_fixed = (0.33, 0.67)
    cuts_crop = tuple(float(x) for x in np.quantile(tr["s0"], [1 / 3, 2 / 3]))
    print(json.dumps({"crop": args.crop, "train": len(tr), "val": len(va), "test": len(te),
                      "classes": int(d["class"].nunique()),
                      "s0_mean": round(float(d["s0"].mean()), 4)}), flush=True)

    def scal(df):
        return np.stack([
            np.clip(pd.to_numeric(df["lad"], errors="coerce").fillna(0).to_numpy(float), 0, 1),
            np.clip(pd.to_numeric(df["lesion_count"], errors="coerce").fillna(0).to_numpy(float)
                    / 200.0, 0, 1),
            np.clip(pd.to_numeric(df["color_contrast"], errors="coerce").fillna(0).to_numpy(float)
                    / 160.0, 0, 1)], axis=1).astype(np.float32)

    mk = lambda df, sh: DataLoader(
        DS(df["path"].tolist(), scal(df), df["s0"].to_numpy(np.float32), args.size),
        batch_size=args.bs, shuffle=sh, num_workers=args.workers, pin_memory=True,
        drop_last=sh, persistent_workers=args.workers > 0)

    model = Head().to(device)
    init_bb = init_backbone(model, out / "model.pt")
    init_sv = init_sev(model)
    print(json.dumps({"init": {"backbone": init_bb, "sev": init_sv}}, ensure_ascii=False), flush=True)

    opt = torch.optim.AdamW([
        {"params": model.backbone.parameters(), "lr": args.lr},
        {"params": model.sev.parameters(), "lr": args.lr * 3},
    ], weight_decay=1e-4)
    trl = mk(tr, True)
    steps = max(1, len(trl)) * args.epochs
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")
    lossf = nn.SmoothL1Loss()
    best, best_ep = 1e9, 0
    t0 = time.time()
    for ep in range(1, args.epochs + 1):
        model.train(); run = 0.0; seen = 0
        for x, s, y in trl:
            x, s, y = x.to(device, non_blocking=True), s.to(device, non_blocking=True), y.to(device)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                p = model(x, s)
                loss = lossf(p.float(), y)
            scaler.scale(loss).backward(); scaler.step(opt); scaler.update(); sched.step()
            run += float(loss.item()) * y.size(0); seen += y.size(0)
        pv, yv = predict(model, mk(va, False), device)
        mae = float(np.mean(np.abs(pv - yv)))
        print(json.dumps({"epoch": ep, "loss": round(run / seen, 4), "val_mae": round(mae, 4),
                          "sec": round(time.time() - t0, 1)}), flush=True)
        if mae < best:
            best, best_ep = mae, ep
            torch.save({"state_dict": model.state_dict(), "epoch": ep, "val_mae": mae,
                        "crop": args.crop}, out / "severity_head.pt")

    ck = torch.load(out / "severity_head.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    res = {}
    for name, df in (("train", tr), ("val", va), ("test", te)):
        p, y = predict(model, mk(df, False), device)
        def lv_stats(cuts):
            yl, pl = level3(y, cuts), level3(p, cuts)
            f1s = []
            for c in range(3):
                tp = int(((yl == c) & (pl == c)).sum())
                fp = int(((yl != c) & (pl == c)).sum())
                fn = int(((yl == c) & (pl != c)).sum())
                f1s.append(2 * tp / max(2 * tp + fp + fn, 1))
            return {"acc": round(float((yl == pl).mean()), 4),
                    "macro_f1": round(float(np.mean(f1s)), 4),
                    "support": [int((yl == c).sum()) for c in range(3)]}

        st_fixed, st_crop = lv_stats(cuts_fixed), lv_stats(cuts_crop)
        lv_acc, lv_f1 = st_fixed["acc"], st_fixed["macro_f1"]
        r_s0, n_s0 = rho(p, y)
        r_lad, n_lad = rho(p, pd.to_numeric(df["lad"], errors="coerce").to_numpy(float))
        res[name] = {"n": int(len(df)), "mae": round(float(np.mean(np.abs(p - y))), 4),
                     "spearman_pred_s0": r_s0, "spearman_pred_s0_n": n_s0,
                     "spearman_pred_lad": r_lad, "spearman_pred_lad_n": n_lad,
                     "level3_acc": round(lv_acc, 4),
                     "level3_macro_f1": round(lv_f1, 4),
                     "level3_fixed_scale": st_fixed,
                     "level3_crop_tertiles": {**st_crop, "cuts": list(cuts_crop)}}
    per_class = {}
    p, y = predict(model, mk(te, False), device)
    te2 = te.reset_index(drop=True)
    for cls, g in te2.groupby("class"):
        m = (te2["class"] == cls).to_numpy()
        per_class[cls] = {"n": int(m.sum()), "mae": round(float(np.mean(np.abs(p[m] - y[m]))), 4),
                          "s0_mean": round(float(y[m].mean()), 4)}
    # 三档（0.33/0.67）是给 0–1 尺度的；香蕉 s0 定标在 0–0.199（CIRAD 病程尺度），
    # 全部样本落在同一档，macro-F1 会退化成 1/3，必须在产物里说明，避免被当成模型失效。
    y_te = te["s0"].to_numpy(float)
    lv_note = None
    if len(set(level3(y_te, cuts_fixed))) == 1:
        lv_note = (f"本作物 s0 落在 {float(y_te.min()):.3f}–{float(y_te.max()):.3f}，"
                   f"固定阈值 0.33/0.67 下全部样本同一档，level3_macro_f1(固定) 不可用；"
                   f"三档指标请看 level3_crop_tertiles（用本作物 s0 三分位 {cuts_crop} 定档）")
    meta = {"crop": args.crop, "epochs": args.epochs, "best_epoch": best_ep,
            "level3_note": lv_note, "s0_scale": [round(float(y_te.min()), 4),
                                                 round(float(y_te.max()), 4)],
            "val_mae_best": round(best, 4), "size": args.size, "lr": args.lr,
            "init": {"backbone": init_bb, "sev": init_sv}, "splits": res,
            "per_class_test": per_class,
            "fingerprint": hashlib.sha256(
                np.round(p, 6).tobytes()).hexdigest()[:32]}
    (out / "severity.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print(json.dumps({"crop": args.crop, "test": res["test"], "val": res["val"]},
                     ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
