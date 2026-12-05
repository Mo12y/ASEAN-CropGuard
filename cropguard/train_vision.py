# -*- coding: utf-8 -*-
"""第 2 步：训练识别模型（本地 GPU，不走集群）。

一个作物一个模型：
  榴莲：合并后的 18 类统一标签（原 lab 5 类 + 田间 10 类，去重合并）
  水稻：既有 12 类

产物：models_v2/<crop>/{model.pt, model_ts.pt, classes.json, metrics.json}
口径：train/val/test 已按"近重复组"隔离；test 指标是留出集指标，不是田间精度。
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import random
import torch
import torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from torchvision.models import resnet18, resnet50

from . import config
from .taxonomy import classes_for, order_for


def pick_device() -> torch.device:
    """用户口径：深度学习一律走本机 GPU，不因量小退回 CPU。"""
    if torch.cuda.is_available():
        return torch.device("cuda")
    raise RuntimeError("未检测到 CUDA：本机 GPU 不可用，按项目口径不退回 CPU 训练")


class CropDataset(Dataset):
    def __init__(self, df: pd.DataFrame, class_to_idx: dict, tf, cache_dir: Path | None = None):
        self.paths = df["path"].tolist()
        self.labels = [class_to_idx[y] for y in df["label"]]
        self.tf = tf
        self.cache_dir = cache_dir
        if cache_dir is not None:
            self.cache = [cache_dir / s[:2] / f"{s}.jpg" for s in df["sha256"]]
        else:
            self.cache = [None] * len(self.paths)

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        p = self.cache[i] if self.cache[i] is not None and self.cache[i].exists() else self.paths[i]
        with Image.open(p) as im:
            # JPEG 按 1/2、1/4 尺度解码，避免 4000px 原图拖慢数据管线（对 224 输入无损）
            im.draft("RGB", (320, 320))
            img = im.convert("RGB")
        return self.tf(img), self.labels[i]


class FocalLoss(nn.Module):
    """多分类 focal loss（可选类别权重）；用于与 CE 对照，不替代默认损失。"""

    def __init__(self, weight: torch.Tensor | None = None, gamma: float = 2.0):
        super().__init__()
        self.weight, self.gamma = weight, gamma

    def forward(self, logits, target):
        ce = nn.functional.cross_entropy(logits, target, weight=self.weight, reduction="none")
        pt = torch.exp(-ce)
        return ((1 - pt) ** self.gamma * ce).mean()


def build_model(arch: str, n_cls: int):
    fn = {"resnet18": resnet18, "resnet50": resnet50}[arch]
    m = fn(weights="DEFAULT")
    m.fc = nn.Linear(m.fc.in_features, n_cls)
    return m


def macro_f1(y, p, n_cls):
    f1s = []
    for c in range(n_cls):
        tp = int(((p == c) & (y == c)).sum())
        fp = int(((p == c) & (y != c)).sum())
        fn_ = int(((p != c) & (y == c)).sum())
        if tp + fp + fn_ == 0:
            continue
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn_) if tp + fn_ else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return float(np.mean(f1s)) if f1s else 0.0


@torch.no_grad()
def evaluate(model, loader, device, n_cls):
    model.eval()
    ys, ps, confs = [], [], []
    for x, y in loader:
        x = x.to(device, non_blocking=True)
        logits = model(x)
        prob = logits.softmax(1)
        conf, pred = prob.max(1)
        ys.append(y.numpy())
        ps.append(pred.cpu().numpy())
        confs.append(conf.cpu().numpy())
    y = np.concatenate(ys)
    p = np.concatenate(ps)
    c = np.concatenate(confs)
    acc = float((y == p).mean())
    ece = 0.0
    for lo in np.linspace(0, 0.9, 10):
        m = (c >= lo) & (c < lo + 0.1)
        if m.sum():
            ece += m.mean() * abs(float((y[m] == p[m]).mean()) - float(c[m].mean()))
    return {"n": int(len(y)), "acc": acc, "macro_f1": macro_f1(y, p, n_cls), "ece": ece}, y, p


def train(crop: str, arch: str, epochs: int, batch: int, lr: float, img_size: int,
          workers: int, out_root: Path, limit: int | None = None, min_samples: int = 50,
          loss_name: str = "ce", gamma: float = 2.0, manifest: str | None = None, seed: int = 0):
    torch.manual_seed(seed); np.random.seed(seed); random.seed(seed)
    device = pick_device()
    print(f"[train] device={device} ({torch.cuda.get_device_name(0)})  crop={crop} arch={arch}")
    man = pd.read_csv(Path(manifest) if manifest else (config.DATA / "manifest.csv"))
    if manifest:
        print(f"[train] 使用增强清单 {manifest}（{len(man)} 行）")
    df = man[man.crop == crop].reset_index(drop=True)
    # 样本过少的类不进模型（保留在清单里，指标里如实登记被排除的类）
    cnt_all = df.label.value_counts()
    rare = sorted([c for c, n in cnt_all.items() if n < min_samples])
    if rare:
        print(f"[train] 样本 <{min_samples} 的类不进模型：{[(c, int(cnt_all[c])) for c in rare]}")
        df = df[~df.label.isin(rare)].reset_index(drop=True)
    # 自定义清单（如严重度标签 healthy/mild/severe）不在 taxonomy 里时，按清单自身类别构建
    custom = sorted(set(df.label) - set(order_for(crop)))
    classes = (sorted(df.label.unique().tolist()) if custom
               else [c for c in order_for(crop) if (df.label == c).any()])
    class_to_idx = {c: i for i, c in enumerate(classes)}
    meta = classes_for(crop)
    tr, va, te = (df[df.split == s].reset_index(drop=True) for s in ("train", "val", "test"))
    if limit:
        tr = tr.sample(min(limit, len(tr)), random_state=0).reset_index(drop=True)
    print(f"[train] 类别 {len(classes)}；train {len(tr)} / val {len(va)} / test {len(te)}")

    norm = transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])
    tf_tr = transforms.Compose([
        transforms.RandomResizedCrop(img_size, scale=(0.65, 1.0)),
        transforms.RandomHorizontalFlip(),
        transforms.RandomVerticalFlip(p=0.2),
        transforms.ColorJitter(0.2, 0.2, 0.15),
        transforms.ToTensor(), norm,
    ])
    tf_ev = transforms.Compose([
        transforms.Resize(int(img_size * 240 / 224)), transforms.CenterCrop(img_size),
        transforms.ToTensor(), norm,
    ])
    cache_dir = config.DATA / "cache320"
    if not cache_dir.exists():
        cache_dir = None
    else:
        print(f"[train] 使用预缩图缓存 {cache_dir}")
    dl_tr = DataLoader(CropDataset(tr, class_to_idx, tf_tr, cache_dir), batch_size=batch, shuffle=True,
                       num_workers=workers, drop_last=True, pin_memory=True,
                       persistent_workers=False, prefetch_factor=4 if workers > 0 else None)
    dl_va = DataLoader(CropDataset(va, class_to_idx, tf_ev, cache_dir), batch_size=batch * 2, shuffle=False,
                       num_workers=workers, pin_memory=True,
                       persistent_workers=False, prefetch_factor=4 if workers > 0 else None)
    dl_te = DataLoader(CropDataset(te, class_to_idx, tf_ev, cache_dir), batch_size=batch * 2, shuffle=False,
                       num_workers=workers, pin_memory=True,
                       persistent_workers=False, prefetch_factor=4 if workers > 0 else None)

    model = build_model(arch, len(classes)).to(device)
    cnt = Counter(tr.label)
    w = torch.tensor([math.sqrt(max(cnt.get(c, 1), 1)) for c in classes], dtype=torch.float)
    w = (w.sum() / (w * len(w))).to(device)
    crit = (FocalLoss(weight=w, gamma=gamma) if loss_name == "focal"
            else nn.CrossEntropyLoss(weight=w, label_smoothing=0.1))
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps = max(1, len(dl_tr)) * epochs
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps, pct_start=0.25)
    scaler = torch.amp.GradScaler("cuda", enabled=True)

    best_f1, best_state, hist = -1.0, None, []
    for ep in range(1, epochs + 1):
        model.train()
        t0, seen, loss_sum = time.time(), 0, 0.0
        for x, y in dl_tr:
            x = x.to(device, non_blocking=True)
            y = y.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda"):
                loss = crit(model(x), y)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            sched.step()
            seen += x.size(0)
            loss_sum += float(loss.detach()) * x.size(0)
        vm, _, _ = evaluate(model, dl_va, device, len(classes))
        hist.append({"epoch": ep, "loss": loss_sum / max(seen, 1), "val_macro_f1": vm["macro_f1"],
                     "val_acc": vm["acc"], "s": round(time.time() - t0, 1)})
        print(f"[epoch {ep}/{epochs}] loss={hist[-1]['loss']:.4f} val_f1={vm['macro_f1']:.4f} "
              f"val_acc={vm['acc']:.4f} {hist[-1]['s']}s", flush=True)
        if vm["macro_f1"] > best_f1:
            best_f1 = vm["macro_f1"]
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

    model.load_state_dict(best_state)
    test_m, y, p = evaluate(model, dl_te, device, len(classes))

    per_class = {}
    for i, c in enumerate(classes):
        tp = int(((p == i) & (y == i)).sum()); fp = int(((p == i) & (y != i)).sum()); fnn = int(((p != i) & (y == i)).sum())
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fnn) if tp + fnn else 0.0
        per_class[c] = {"zh": meta.get(c, {}).get("zh", c), "n": int((y == i).sum()),
                        "precision": round(prec, 4), "recall": round(rec, 4),
                        "f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0}
    conf = np.zeros((len(classes), len(classes)), dtype=int)
    for t, q in zip(y, p):
        conf[t, q] += 1

    # 逐来源表现（换产地/换采集批次会不会掉，是论文里必须交代的）
    te2 = te.copy()
    te2["pred"] = [classes[i] for i in p]
    by_source = {}
    for src, g in te2.groupby("source"):
        if len(g) < 10:
            continue
        by_source[src] = {"n": int(len(g)), "acc": round(float((g.label == g.pred).mean()), 4)}

    out = out_root / crop
    out.mkdir(parents=True, exist_ok=True)
    torch.save({"state_dict": best_state, "arch": arch, "classes": classes,
                "img_size": img_size, "normalize": "imagenet"}, out / "model.pt")
    model.eval().cpu()
    example = torch.randn(1, 3, img_size, img_size)
    ts = torch.jit.trace(model, example)
    ts.save(str(out / "model_ts.pt"))
    (out / "classes.json").write_text(json.dumps(
        {"crop": crop, "class_order": classes,
         "classes": {c: {"zh": meta.get(c, {}).get("zh", c), "type": meta.get(c, {}).get("type", "disease")}
                     for c in classes}}, ensure_ascii=False, indent=2), encoding="utf-8")

    metrics = {
        "crop": crop, "arch": arch, "img_size": img_size, "epochs": epochs, "loss": loss_name,
        "n_train": int(len(tr)), "n_val": int(len(va)), "n_test": int(len(te)),
        "classes": len(classes), "best_val_macro_f1": round(best_f1, 4),
        "test": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in test_m.items()},
        "per_class": per_class, "by_source": by_source,
        "confusion": conf.tolist(), "history": hist,
        "excluded_rare_classes": {c: int(cnt_all[c]) for c in rare},
        "min_samples": min_samples,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "note": "test 为去重组隔离留出集；不代表任意新果园/新设备。",
    }
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[train] {crop} test macro-F1={test_m['macro_f1']:.4f} acc={test_m['acc']:.4f} "
          f"ECE={test_m['ece']:.4f} n={test_m['n']}")
    return metrics


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", required=True, choices=["durian", "rice"])
    ap.add_argument("--arch", default="resnet18")
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--img-size", type=int, default=224)
    ap.add_argument("--workers", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--loss", default="ce", choices=["ce", "focal"])
    ap.add_argument("--gamma", type=float, default=2.0)
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=str(config.MODELS))
    a = ap.parse_args()
    train(a.crop, a.arch, a.epochs, a.batch, a.lr, a.img_size, a.workers, Path(a.out), a.limit or None,
          loss_name=a.loss, gamma=a.gamma, manifest=a.manifest, seed=a.seed)


if __name__ == "__main__":
    main()
