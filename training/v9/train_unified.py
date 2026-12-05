# -*- coding: utf-8 -*-
"""Unified recognition model (all taxonomy classes, no class dropped).

Reads data_v9/labels/final_labels.parquet (labels v2.0) and uses the Spark v2
grouped split.  The 10 Vinh Long `xd_durian_*` classes are kept in the labels
but held out of the softmax: they are the cross-domain test-only set (role =
cross_domain), so they are scored as an OOD/reject block instead of being
silently dropped or given a fake train split.

Everything else is trained, including the 10-image durian_pink_disease class and
the 17-image banana_skipper class; they are reported individually instead of
being merged away.

Outputs (model artifacts only, no report files):
  <out>/model.pt  model.ts  classes.json  calibration.json

Run:
  D:/DSH/thesis/.venv_gpu/Scripts/python.exe training/v9/train_unified.py \
      --epochs 8 --size 192 --bs 128 --workers 8
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.metrics import roc_auc_score
from PIL import Image
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels"
CACHE = ROOT / "data_v9" / "cache" / "v2_256"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
# 评估期水平翻转 TTA 开关（由 --tta-hflip 置位，只影响 infer）
_TTA_HFLIP = False
OOD_PREFIX = "xd_"


def seed_all(s: int) -> None:
    random.seed(s)
    np.random.seed(s)
    torch.manual_seed(s)
    torch.cuda.manual_seed_all(s)


def cache_name(image_id: str) -> str:
    return hashlib.sha1(image_id.encode()).hexdigest()[:20] + ".jpg"


class BatchFeeder:
    """单进程多线程预取。

    为什么不用 DataLoader 多进程：每个 spawn 出来的 worker 都要独立加载一份 torch
    （~500-700 MB），本机 15.2 GB 内存下 8 个 worker 直接 bad allocation；
    而 JPEG 解码与 resize 都是 PIL 的 C 实现、会释放 GIL，线程足够把 GPU 喂满。
    """

    def __init__(self, ds, batch_size: int, nthreads: int, shuffle: bool, seed: int = 0):
        self.ds = ds
        self.bs = max(1, batch_size)
        self.nthreads = max(1, nthreads)
        self.shuffle = shuffle
        self.seed = seed
        self.drop_last = shuffle

    def __len__(self):
        n = len(self.ds)
        return (n // self.bs) if self.drop_last else ((n + self.bs - 1) // self.bs)

    def _make(self, idxs):
        xs, ys = [], []
        for i in idxs:
            x, y = self.ds[i]
            xs.append(x)
            ys.append(y)
        return torch.stack(xs), torch.tensor(ys, dtype=torch.long)

    def epoch(self, ep: int = 0):
        n = len(self.ds)
        order = np.arange(n)
        if self.shuffle:
            np.random.default_rng(self.seed + ep).shuffle(order)
        idxs = [order[i:i + self.bs] for i in range(0, n, self.bs)]
        if self.drop_last and len(idxs) and len(idxs[-1]) < self.bs:
            idxs = idxs[:-1]
        from collections import deque
        from concurrent.futures import ThreadPoolExecutor
        ex = ThreadPoolExecutor(max_workers=self.nthreads)
        pend = deque()
        it = iter(idxs)

        def push():
            try:
                b = next(it)
            except StopIteration:
                return False
            pend.append(ex.submit(self._make, b))
            return True

        try:
            for _ in range(self.nthreads):
                if not push():
                    break
            while pend:
                out = pend.popleft().result()
                push()
                yield out
        finally:
            ex.shutdown(wait=False)


def _worker_init(_):
    """每个 DataLoader worker 只用 1 个 CPU 线程，避免和主进程抢核导致过订阅。"""
    import torch as _t
    try:
        _t.set_num_threads(1)
    except Exception:  # noqa: BLE001
        pass


def _cache_one(item):
    """Module-level so Windows spawn can pickle it."""
    image_id, path, long_side = item
    out = CACHE / cache_name(image_id)
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > long_side:
                sc = long_side / max(w, h)
                im = im.resize((max(1, int(w * sc)), max(1, int(h * sc))), Image.BICUBIC)
            im.save(out, "JPEG", quality=92)
        return True
    except Exception:  # noqa: BLE001
        return False


def build_cache(rows: pd.DataFrame, long_side: int, workers: int) -> dict[str, str]:
    """Resize every image once to a 256px JPEG so epochs are not JPEG-decode bound."""
    CACHE.mkdir(parents=True, exist_ok=True)
    todo = [(r.image_id, r.path, long_side) for r in rows.itertuples(index=False)
            if not (CACHE / cache_name(r.image_id)).exists()]
    print(f"[cache] {len(rows) - len(todo)} present, {len(todo)} to build", flush=True)
    if not todo:
        return {i: str(CACHE / cache_name(i)) for i in rows["image_id"]}

    from concurrent.futures import ProcessPoolExecutor

    ok, bad = 0, 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, res in enumerate(ex.map(_cache_one, todo, chunksize=64), 1):
            ok += int(res)
            bad += int(not res)
            if i % 20000 == 0:
                print(f"[cache] {i}/{len(todo)} ok={ok} bad={bad}", flush=True)
    print(f"[cache] done ok={ok} bad={bad}", flush=True)
    return {i: str(CACHE / cache_name(i)) for i in rows["image_id"]}


def _leaf_crop(im, margin: float = 0.06):
    """按 HSV 最大绿色连通域裁到叶片外框（与 eval_background.py 同一套判据）。

    训练期以一定概率替换整图，使模型不能只靠背景做判断。
    """
    import cv2
    a = np.array(im.convert("RGB"))
    bgr = cv2.cvtColor(a, cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    H, S, V = [hsv[..., k] for k in range(3)]
    green = ((H >= 30) & (H <= 90) & (S >= 40) & (V >= 40)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(green, 8)
    if n <= 1:
        return im
    k = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    leaf = (lab == k).astype(np.uint8)
    leaf = cv2.morphologyEx(leaf, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    ys, xs = np.where(leaf > 0)
    if len(xs) < 500:
        return im
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    dx, dy = int((x1 - x0) * margin), int((y1 - y0) * margin)
    box = (max(0, x0 - dx), max(0, y0 - dy),
           min(a.shape[1], x1 + dx + 1), min(a.shape[0], y1 + dy + 1))
    if box[2] - box[0] < 32 or box[3] - box[1] < 32:
        return im
    return im.crop(box)


class DS(Dataset):
    def __init__(self, df: pd.DataFrame, paths: dict[str, str], classes: list[str],
                 train: bool, size: int, label_col: str = "class",
                 leaf_aug: bool = False, leaf_aug_p: float = 0.5,
                 light_aug: bool = False, randaug: bool = False) -> None:
        self.ids = df["image_id"].tolist()
        self.paths = [paths[i] for i in self.ids]
        if label_col == "class":
            # 跨域留出集含不在 softmax 内的 xd_* 类：标签记 -1，只用于推理
            index = {c: i for i, c in enumerate(classes)}
            self.y = [index.get(c, -1) for c in df["class"]]
        else:
            self.y = df[label_col].astype(int).tolist()
        self.train = train
        self.size = size
        self.leaf_aug = bool(leaf_aug)
        self.leaf_aug_p = float(leaf_aug_p)
        from torchvision import transforms as T
        if train and light_aug:
            # 轻量增广：去掉旋转与四项 ColorJitter（两者占单样本 CPU 一半以上），
            # 保留随机裁剪与水平翻转这两个对叶片病害最有效的。
            self.tf = T.Compose([
                T.RandomResizedCrop(size, scale=(0.65, 1.0), ratio=(0.8, 1.25)),
                T.RandomHorizontalFlip(),
                T.ColorJitter(brightness=0.2, contrast=0.2),
                T.ToTensor(), T.Normalize(MEAN, STD),
            ])
        elif train:
            ops = [T.RandomResizedCrop(size, scale=(0.6, 1.0), ratio=(0.75, 1.33)),
                   T.RandomHorizontalFlip()]
            if randaug:
                # T4：RandAugment 与 ColorJitter 叠加，只在显式开启时生效
                ops.append(T.RandAugment(num_ops=2, magnitude=9))
            ops += [T.RandomRotation(15),
                    T.ColorJitter(0.25, 0.25, 0.2, 0.05),
                    T.ToTensor(), T.Normalize(MEAN, STD)]
            self.tf = T.Compose(ops)
        else:
            self.tf = T.Compose([T.Resize(int(size * 256 / 224)),
                                 T.CenterCrop(size), T.ToTensor(), T.Normalize(MEAN, STD)])

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, i: int):
        try:
            im = Image.open(self.paths[i]).convert("RGB")
        except Exception:  # noqa: BLE001
            im = Image.new("RGB", (self.size, self.size), (128, 128, 128))
        if self.train and self.leaf_aug and np.random.rand() < self.leaf_aug_p:
            try:
                im = _leaf_crop(im)
            except Exception:  # noqa: BLE001
                pass
        return self.tf(im), self.y[i]


def build_model(arch: str, n_cls: int) -> nn.Module:
    import torchvision.models as M
    if arch == "resnet50":
        m = M.resnet50(weights=M.ResNet50_Weights.IMAGENET1K_V2)
    elif arch == "efficientnet_b0":
        m = M.efficientnet_b0(weights=M.EfficientNet_B0_Weights.IMAGENET1K_V1)
        m.classifier[1] = nn.Linear(m.classifier[1].in_features, n_cls)
        return m
    else:
        m = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
    m.fc = nn.Linear(m.fc.in_features, n_cls)
    return m


def features_of(model, x):
    if hasattr(model, "forward_features"):
        return model.forward_features(x)
    import torchvision.models as M
    if isinstance(model, M.ResNet):
        f = model.maxpool(model.relu(model.bn1(model.conv1(x))))
        f = model.layer4(model.layer3(model.layer2(model.layer1(f))))
        return model.avgpool(f).flatten(1)
    f = model.features(x)
    return model.avgpool(f).flatten(1)


@torch.no_grad()
def infer(model, loader, device, want_feat: bool = False):
    model.eval()
    logits, ys, feats = [], [], []
    for x, y in loader:
        x = x.to(device, non_blocking=True)
        out = model(x)
        if _TTA_HFLIP:
            # 评估期水平翻转 TTA：与原图 logits 取平均（不改训练目标）
            out = (out + model(torch.flip(x, dims=[3]))) / 2.0
        logits.append(out.float().cpu())
        ys.append(y)
        if want_feat:
            feats.append(features_of(model, x).float().cpu())
    return (torch.cat(logits), torch.cat(ys),
            torch.cat(feats) if feats else None)


def macro_f1(y: np.ndarray, p: np.ndarray, n_cls: int):
    f1s, recs, precs, sup = [], [], [], []
    for c in range(n_cls):
        tp = int(((y == c) & (p == c)).sum())
        fp = int(((y != c) & (p == c)).sum())
        fn = int(((y == c) & (p != c)).sum())
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
        recs.append(rc)
        precs.append(pr)
        sup.append(tp + fn)
    return (float(np.mean(f1s)) if f1s else 0.0, f1s, recs, precs, sup)


def ece(probs: np.ndarray, y: np.ndarray, bins: int = 15) -> float:
    conf = probs.max(axis=1)
    pred = probs.argmax(axis=1)
    acc = (pred == y).astype(float)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (conf >= edges[i]) & (conf < edges[i + 1] if i < bins - 1 else conf <= 1.0)
        if m.sum():
            e += m.mean() * abs(acc[m].mean() - conf[m].mean())
    return float(e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", default="resnet18")
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--bs", type=int, default=128)
    ap.add_argument("--size", type=int, default=192)
    ap.add_argument("--lr", type=float, default=4e-4)
    ap.add_argument("--wd", type=float, default=1e-4)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--patience", type=int, default=3)
    ap.add_argument("--out", default="")
    ap.add_argument("--crop", default="", help="rice/durian/coffee/banana; 空=全部")
    ap.add_argument("--class-set", default="",
                    help="asean_class_set.json；按 recognition_detail 过滤到东盟可支撑类")
    ap.add_argument("--eval-only", action="store_true")
    ap.add_argument("--resume", action="store_true",
                    help="从 <out>/model.pt 续训（只恢复权重与 best_f1，优化器重置）")
    ap.add_argument("--bench", type=int, default=0)
    ap.add_argument("--balanced-sampler", action="store_true",
                    help="训练时按类别倒数加权采样，缓解长尾（不删类、不改指标口径）")
    ap.add_argument("--logit-adjust", action="store_true",
                    help="推理时按训练先验做 logit 调整，tau 在 val 上按 macro-F1 选")
    ap.add_argument("--leaf-aug", action="store_true",
                    help="训练期以 leaf-aug-p 概率裁到叶片外框，压背景伪线索")
    ap.add_argument("--leaf-aug-p", type=float, default=0.5)
    ap.add_argument("--extra-train", default="",
                    help="额外训练池 parquet（image_id,class,path,source）；只进训练，不动 val/test")
    ap.add_argument("--light-aug", action="store_true",
                    help="轻量增广（去旋转与四项 ColorJitter），CPU 快很多")
    ap.add_argument("--randaug", action="store_true",
                    help="训练期叠加 RandAugment(num_ops=2, magnitude=9)")
    ap.add_argument("--label-smoothing", type=float, default=0.0,
                    help="交叉熵标签平滑系数（0=关闭）")
    ap.add_argument("--class-weight", choices=("sqrt", "balanced"), default="sqrt",
                    help="sqrt=原有 sqrt 逆频率；balanced=严格按类逆频率")
    ap.add_argument("--tta-hflip", action="store_true",
                    help="评估期水平翻转 TTA（logits 平均）")
    ap.add_argument("--threads", type=int, default=8,
                    help="单进程预取线程数（--threaded 时生效）")
    ap.add_argument("--dataloader", action="store_true",
                    help="改回 DataLoader 多进程（默认用单进程多线程，省内存且不掉吞吐）")
    ap.add_argument("--init-from", default="",
                    help="用已有模型的骨干初始化（支持 severity_transfer 的 backbone.* 与普通 resnet18）")
    args = ap.parse_args()

    seed_all(20261122)
    global _TTA_HFLIP
    _TTA_HFLIP = bool(args.tta_hflip)
    if torch.cuda.is_available():
        torch.backends.cudnn.benchmark = True   # 输入尺寸固定，自动选最快卷积算法
        torch.backends.cuda.matmul.allow_tf32 = True
    device = "cuda" if torch.cuda.is_available() else "cpu"
    lab = pd.read_parquet(LABELS / "final_labels.parquet")
    lab = lab[lab["split"].isin(["train", "val", "test"])].copy()
    if args.crop:
        lab = lab[lab["crop"] == args.crop].copy()
    if lab.empty:
        raise RuntimeError(f"no images for crop={args.crop}")
    if lab["image_id"].duplicated().any():
        raise RuntimeError("duplicate image_id in final_labels")

    if args.class_set:
        spec = json.loads(Path(args.class_set).read_text(encoding="utf-8"))
        allowed = set((spec.get("recognition_detail") or {}).get(args.crop or "", []))
        if allowed:
            before = lab["class"].nunique()
            lab = lab[lab["class"].isin(allowed)
                      | lab["class"].str.startswith(OOD_PREFIX)].copy()
            print(f"[class-set] {args.crop}: {before} -> {lab['class'].nunique()} 类",
                  flush=True)

    ood = lab[lab["class"].str.startswith(OOD_PREFIX)].copy()
    lab = lab[~lab["class"].str.startswith(OOD_PREFIX)].copy()
    if (lab["class"].str.startswith("rbb") & (lab["split"] == "train")).any():
        pass
    classes = sorted(lab["class"].unique())
    l2i = {c: i for i, c in enumerate(classes)}

    # exact duplicates: one representative per sha256 in train, duplicates only
    # in val/test (they carry the same label by construction)
    train = lab[(lab["split"] == "train") & (lab["is_exact_duplicate"] == 0)]
    val = lab[lab["split"] == "val"]
    test = lab[lab["split"] == "test"]

    # 外部补数据：只并入训练集，val/test 保持冻结（保证指标与历史可比）
    n_extra = 0
    if args.extra_train:
        ex = pd.read_parquet(args.extra_train)
        if "crop" not in ex.columns:
            ex["crop"] = args.crop
        ex = ex[ex["crop"] == args.crop].copy()
        unknown = sorted(set(ex["class"]) - set(classes))
        if unknown:
            raise RuntimeError(f"--extra-train 出现训练集里没有的类: {unknown}")
        ex["split"] = "train"
        ex["is_exact_duplicate"] = 0
        ex["path"] = ex["path"].astype(str)
        n_extra = len(ex)
        train = pd.concat([train, ex.reindex(columns=train.columns.intersection(ex.columns))],
                          ignore_index=True)
        # reindex 会丢掉 ex 独有列，这里按 train 的列补齐
        train = train.reindex(columns=lab.columns)
        print(json.dumps({"extra_train": args.extra_train, "extra_rows": n_extra,
                          "train_rows_after": int(len(train)),
                          "extra_per_class": ex["class"].value_counts().to_dict()},
                         ensure_ascii=False))
    print(json.dumps({"classes": len(classes), "train": len(train), "val": len(val),
                      "test": len(test), "ood_xd": len(ood)}, ensure_ascii=False))

    allrows = pd.concat([train, val, test])
    paths = build_cache(allrows, 256, args.workers)

    sampler = None
    if args.balanced_sampler:
        # 长尾作物（如咖啡 4,201 张 8 类、个别类仅 40 余张）靠 sqrt 权重不够，
        # 这里只改采样分布，不改类别集合、不改评估口径。
        from torch.utils.data import WeightedRandomSampler
        cnt_tr = train["class"].value_counts()
        w_row = train["class"].map(lambda c: 1.0 / float(cnt_tr[c])).to_numpy(float)
        sampler = WeightedRandomSampler(torch.as_tensor(w_row, dtype=torch.double),
                                        num_samples=len(train), replacement=True)
        print(json.dumps({"balanced_sampler": True,
                          "per_class_train": cnt_tr.to_dict()}, ensure_ascii=False))
    train_ds = DS(train, paths, classes, True, args.size,
                  leaf_aug=args.leaf_aug, leaf_aug_p=args.leaf_aug_p,
                  light_aug=args.light_aug, randaug=args.randaug)
    if args.dataloader:
        tr = DataLoader(train_ds, batch_size=args.bs, shuffle=sampler is None,
                        sampler=sampler, num_workers=args.workers, pin_memory=True,
                        drop_last=True, persistent_workers=args.workers > 0,
                        prefetch_factor=4 if args.workers > 0 else None,
                        worker_init_fn=_worker_init if args.workers > 0 else None)
        feeder = None
    else:
        # 单进程多线程：不复制 torch，线程数可远多于进程数
        tr = None
        feeder = BatchFeeder(train_ds, args.bs, args.threads, shuffle=True, seed=20261122)
        print(json.dumps({"loader": "threaded", "threads": args.threads,
                          "batches_per_epoch": len(feeder)}, ensure_ascii=False))
    va = DataLoader(DS(val, paths, classes, False, args.size), batch_size=256,
                    shuffle=False, num_workers=max(2, args.workers // 2), pin_memory=True)
    te = DataLoader(DS(test, paths, classes, False, args.size), batch_size=256,
                    shuffle=False, num_workers=max(2, args.workers // 2), pin_memory=True)

    model = build_model(args.arch, len(classes)).to(device)
    if args.init_from:
        ck0 = torch.load(args.init_from, map_location="cpu", weights_only=False)
        sd0 = ck0.get("state_dict", ck0)
        MAP = {"backbone.0.": "conv1.", "backbone.1.": "bn1.", "backbone.4.": "layer1.",
               "backbone.5.": "layer2.", "backbone.6.": "layer3.", "backbone.7.": "layer4."}
        cur = model.state_dict()
        moved = {}
        for k, v in sd0.items():
            nk = k
            for a, b in MAP.items():
                if k.startswith(a):
                    nk = b + k[len(a):]
                    break
            if nk in cur and cur[nk].shape == v.shape and not nk.startswith("fc."):
                moved[nk] = v
        model.load_state_dict(moved, strict=False)
        print(json.dumps({"init_from": args.init_from, "moved_tensors": len(moved),
                          "total_tensors": len(cur)}, ensure_ascii=False))
    cnt = Counter(l2i[c] for c in train["class"])
    if args.class_weight == "balanced":
        # 严格逆频率：w_i = N / (C * n_i)
        w = torch.tensor([len(train) / (len(classes) * max(cnt[i], 1))
                          for i in range(len(classes))], dtype=torch.float32, device=device)
    else:
        w = torch.tensor([math.sqrt(len(train) / (len(classes) * max(cnt[i], 1)))
                          for i in range(len(classes))], dtype=torch.float32, device=device)
    crit = nn.CrossEntropyLoss(weight=w, label_smoothing=float(args.label_smoothing))
    print(json.dumps({"loss": {"class_weight": args.class_weight,
                               "label_smoothing": float(args.label_smoothing),
                               "randaug": bool(args.randaug),
                               "tta_hflip": bool(args.tta_hflip)}}, ensure_ascii=False),
          flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.wd)
    steps = max(1, (len(feeder) if feeder is not None else len(tr))) * args.epochs
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")

    if args.bench and not args.out:
        # 基准测试绝不许落到生产目录：早期一次 bench 曾把 coffee_clf 的正式模型覆盖成半成品
        args.out = str(ROOT / "models_v9" / "_bench" / f"{args.crop or 'all'}")
        print(f"[bench] 输出改到 {args.out}，不碰生产模型", flush=True)
    out = Path(args.out) if args.out else ROOT / "models_v9" / f"{args.crop or 'all'}_clf"
    out.mkdir(parents=True, exist_ok=True)
    best_f1, best_ep, bad, step = -1.0, 0, 0, 0
    t0 = time.time()
    if args.resume and (out / "model.pt").exists():
        ck0 = torch.load(out / "model.pt", map_location=device, weights_only=False)
        model.load_state_dict(ck0["state_dict"])
        best_ep = int(ck0.get("epoch", 0))
        best_f1 = float(ck0.get("val_macro_f1", -1.0))
        print(f"[resume] from epoch {best_ep} val_macro_f1 {best_f1:.4f}", flush=True)
    if args.eval_only and (out / "model.pt").exists():
        ck = torch.load(out / "model.pt", map_location=device, weights_only=False)
        model.load_state_dict(ck["state_dict"])
        best_ep = int(ck.get("epoch", 0))
        best_f1 = float(ck.get("val_macro_f1", 0.0))
        print(f"[eval-only] epoch {best_ep} val_macro_f1 {best_f1:.4f}", flush=True)

    for ep in range(1, (0 if args.eval_only else args.epochs) + 1):
        model.train()
        run, seen, corr = 0.0, 0, 0
        for x, y in (feeder.epoch(ep) if feeder is not None else tr):
            x, y = x.to(device, non_blocking=True), y.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                o = model(x)
                loss = crit(o, y)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            if step < steps:
                sched.step()
            step += 1
            run += float(loss.item()) * y.size(0)
            seen += y.size(0)
            corr += int((o.argmax(1) == y).sum())
            if args.bench and step >= args.bench:
                print(json.dumps({"steps": step, "sec": round(time.time() - t0, 1),
                                  "img_s": round(seen / (time.time() - t0), 1),
                                  "loss": round(run / seen, 4)}), flush=True)
                return 0
            if step % 100 == 0:
                print(f"[ep{ep}] {step}/{steps} loss {run/seen:.3f} acc {corr/seen:.3f} "
                      f"{seen/(time.time()-t0):.0f} img/s", flush=True)
        logits, ys, _ = infer(model, va, device)
        p = logits.argmax(1).numpy()
        f1, *_ = macro_f1(ys.numpy(), p, len(classes))
        acc = float((p == ys.numpy()).mean())
        print(json.dumps({"epoch": ep, "train_loss": round(run / seen, 4),
                          "train_acc": round(corr / seen, 4), "val_acc": round(acc, 4),
                          "val_macro_f1": round(f1, 4),
                          "sec": round(time.time() - t0, 1)}), flush=True)
        if f1 > best_f1:
            best_f1, best_ep, bad = f1, ep, 0
            torch.save({"state_dict": model.state_dict(), "arch": args.arch,
                        "classes": classes, "epoch": ep, "val_macro_f1": f1},
                       out / "model.pt")
        else:
            bad += 1
            if bad >= args.patience:
                print(f"early stop ep{ep}", flush=True)
                break

    ck = torch.load(out / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    logits, ys, feats = infer(model, te, device, want_feat=True)
    vlog, vys, _ = infer(model, va, device)

    # 先验 logit 调整：只改决策边界，不改类别集合与指标定义；tau 在 val 上按 macro-F1 选
    adj_tau, adj_vec, prior_map = 0.0, torch.zeros(len(classes)), None
    if args.logit_adjust:
        prior = train["class"].value_counts(normalize=True)
        pv = torch.tensor([float(prior.get(c, 1e-6)) for c in classes], dtype=torch.float32)
        logp = torch.log(pv + 1e-12)
        best = (-1.0, 0.0)
        for tau in (0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5):
            pv_pred = (vlog + tau * logp).argmax(1).numpy()
            f1_tau, *_ = macro_f1(vys.numpy(), pv_pred, len(classes))
            if f1_tau > best[0]:
                best = (f1_tau, tau)
        adj_tau, adj_vec = best[1], best[1] * logp
        prior_map = {c: round(float(prior.get(c, 0.0)), 6) for c in classes}
        print(json.dumps({"logit_adjust_tau": adj_tau,
                          "val_macro_f1_after": round(best[0], 4)}, ensure_ascii=False))

    probs = torch.softmax(logits + adj_vec, 1).numpy()
    y = ys.numpy()
    p = probs.argmax(1)
    acc = float((p == y).mean())
    f1, f1s, recs, precs, sup = macro_f1(y, p, len(classes))
    ece_raw = ece(probs, y)

    best_T, best_nll = 1.0, 1e9
    for T in np.arange(0.5, 3.01, 0.05):
        lp = torch.log_softmax(vlog / float(T), 1)
        nll = float(-lp[torch.arange(len(vys)), vys].mean())
        if nll < best_nll:
            best_nll, best_T = nll, float(T)
    probs_c = torch.softmax(logits / best_T, 1).numpy()
    ece_cal = ece(probs_c, y)

    # per-class table (sorted by support) and the worst confusions
    order = np.argsort(sup)[::-1]
    per_class = [{"class": classes[i], "n": int(sup[i]), "recall": round(float(recs[i]), 4),
                  "precision": round(float(precs[i]), 4), "f1": round(float(f1s[i]), 4)}
                 for i in order]
    cm = np.zeros((len(classes), len(classes)), dtype=np.int64)
    for t, q in zip(y, p):
        cm[t, q] += 1
    pairs = []
    for i in range(len(classes)):
        for j in range(len(classes)):
            if i != j and cm[i, j] > 0:
                pairs.append((int(cm[i, j]), classes[i], classes[j]))
    pairs.sort(reverse=True)

    # per source / crop
    te_df = test.reset_index(drop=True).copy()
    te_df["pred"] = [classes[k] for k in p]
    te_df["ok"] = (te_df["pred"] == te_df["class"]).astype(int)
    per_source = {s: {"n": int(g.shape[0]), "acc": round(float(g["ok"].mean()), 4)}
                  for s, g in te_df.groupby("source")}
    per_crop = {c: {"n": int(g.shape[0]), "acc": round(float(g["ok"].mean()), 4)}
                for c, g in te_df.groupby("crop")}

    # Mahalanobis OOD on penultimate features
    tr_sub = train.sample(min(15000, len(train)), random_state=7)
    tl = DataLoader(DS(tr_sub, paths, classes, False, args.size), batch_size=256,
                    shuffle=False, num_workers=max(2, args.workers // 2))
    _, tys, tfeat = infer(model, tl, device, want_feat=True)
    mu = np.zeros((len(classes), tfeat.shape[1]), dtype=np.float32)
    for c in range(len(classes)):
        m = tys.numpy() == c
        if m.sum():
            mu[c] = tfeat[m].mean(0).numpy()
    resid = tfeat.numpy() - mu[tys.numpy()]
    cov = np.cov(resid, rowvar=False) + np.eye(resid.shape[1]) * 1e-3
    inv = np.linalg.inv(cov)
    _, vys2, vfeat = infer(model, va, device, want_feat=True)
    vres = vfeat.numpy() - mu[vys2.numpy()]
    vdist = np.einsum("ij,jk,ik->i", vres, inv, vres)
    tau = float(np.quantile(vdist, 0.95))
    tres = feats.numpy() - mu[y]
    tdist = np.einsum("ij,jk,ik->i", tres, inv, tres)
    flags = []
    for i in range(len(y)):
        conf = float(probs_c[i].max())
        if conf >= 0.80 and tdist[i] <= tau:
            flags.append("auto")
        elif conf >= 0.50:
            flags.append("review")
        else:
            flags.append("reject")

    # cross-domain (xd_) block, scored with the same model as OOD
    ood_acc = None
    ood_auroc = None
    if len(ood):
        opaths = build_cache(ood, 256, args.workers)
        odl = DataLoader(DS(ood, opaths, classes, False, args.size), batch_size=256,
                         shuffle=False, num_workers=max(2, args.workers // 2))
        olog, oys, ofeat = infer(model, odl, device, want_feat=True)
        oprobs = torch.softmax(olog / best_T, 1).numpy()
        ores = ofeat.numpy() - mu[oprobs.argmax(1)]
        odist = np.einsum("ij,jk,ik->i", ores, inv, ores)
        ood_acc = {"n": int(len(ood)),
                   "ood_rate_mahal": round(float((odist > tau).mean()), 4),
                   "mean_max_prob": round(float(oprobs.max(1).mean()), 4),
                   "true_class_in_top3": round(float(np.mean(
                       [1.0 if l2i.get(c, -1) in np.argsort(-oprobs[i])[:3] else 0.0
                        for i, c in enumerate(ood["class"])])), 4)}
        ood_auroc = round(float(roc_auc_score(
            np.r_[np.zeros(len(tdist)), np.ones(len(odist))],
            np.r_[tdist, odist])), 4)

    auto_mask = np.array([f == "auto" for f in flags])
    triage = {
        "n": int(len(flags)),
        "auto": int(auto_mask.sum()),
        "review": int(sum(f == "review" for f in flags)),
        "reject": int(sum(f == "reject" for f in flags)),
        "auto_coverage": round(float(auto_mask.mean()), 4),
        "auto_accuracy": round(float((p[auto_mask] == y[auto_mask]).mean()), 4) if auto_mask.any() else None,
    }
    metrics = {
        "crop": args.crop or "all", "arch": args.arch, "size": args.size,
        "classes": len(classes), "n_train": len(train), "n_val": len(val),
        "n_test": len(test), "best_epoch": best_ep,
        "test_acc": round(acc, 4), "test_macro_f1": round(f1, 4),
        "ece_raw": round(ece_raw, 4), "ece_calibrated": round(ece_cal, 4),
        "temperature": round(best_T, 3), "logit_adjust_tau": adj_tau,
        "ood_tau": round(tau, 3),
        "ood_auroc": ood_auroc, "cross_domain": ood_acc,
        "triage": triage, "per_class": per_class,
        "per_source": per_source, "per_crop": per_crop,
    }
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1),
                                      encoding="utf-8")

    (out / "classes.json").write_text(json.dumps(
        {"class_order": classes, "class_to_idx": l2i,
         "n_classes": len(classes),
         "ood_prefix": OOD_PREFIX,
         "note": "xd_durian_* are cross-domain test-only and not in the softmax"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "calibration.json").write_text(json.dumps(
        {"temperature": round(best_T, 3), "ece_raw": round(ece_raw, 4),
         "ece_calibrated": round(ece_cal, 4), "ood_tau": round(tau, 3),
         "logit_adjust_tau": adj_tau, "class_prior": prior_map or {},
         "ood_method": "mahalanobis_penultimate"}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    model.eval()
    example = torch.randn(1, 3, args.size, args.size, device=device)
    torch.jit.trace(model, example).save(str(out / "model.ts"))

    print("=" * 70)
    print(json.dumps({
        "arch": args.arch, "size": args.size, "classes": len(classes),
        "n_train": len(train), "n_val": len(val), "n_test": len(test),
        "best_epoch": best_ep, "test_acc": round(acc, 4),
        "test_macro_f1": round(f1, 4),
        "ece_raw": round(ece_raw, 4), "ece_cal": round(ece_cal, 4),
        "temperature": round(best_T, 3), "ood_tau": round(tau, 3),
        "triage": {k: flags.count(k) for k in ("auto", "review", "reject")},
        "cross_domain": ood_acc,
        "minutes": round((time.time() - t0) / 60, 1),
    }, ensure_ascii=False, indent=1))
    print("per_class (n, recall, precision, f1):")
    for r in per_class:
        print(f"  {r['class']:38s} n={r['n']:6d} rec={r['recall']:.3f} "
              f"prec={r['precision']:.3f} f1={r['f1']:.3f}")
    print("top confusions (n, true -> pred):")
    for n, a, b in pairs[:15]:
        print(f"  {n:5d}  {a:36s} -> {b}")
    print("per_source:", json.dumps(per_source, ensure_ascii=False))
    print("per_crop:", json.dumps(per_crop, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
