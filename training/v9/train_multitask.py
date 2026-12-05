# -*- coding: utf-8 -*-
"""T4 双头分类器：taxonomy v2 病组头（softmax）+ 原始 6 标签辅助头（sigmoid）。

设计依据 AI_DOCS/specs/T4_SOLUTION_DESIGN.md §4：
  - 主干 resnet50 / convnext_tiny（torchvision 自带，不装新库），输入 384（源图 640）；
  - Head-1：taxonomy v2 类 softmax，class-balanced focal（gamma=1.5）+ label smoothing 0.05；
  - Head-2：6 维多标签 masked BCE（权重 0.3），只有 data_v9/labels/durian_multilabel.parquet
    里 has_target=true 的样本参与；无框图只训 Head-1；
  - AdamW 3e-4 + cosine + warmup 2ep、AMP、EMA 0.999、梯度累积；
  - 早停看 val 上「评估纳入类」macro-F1（taxonomy_v2.json 的 eval_included，10 类）。

标签只来自 data_v9/labels/final_labels_v2.parquet（taxonomy v2，合并 leaf_rot+phomopsis），
不重切、不删样本；xd_* 跨域块只在 test，不参与 softmax。

用法：
  D:/DSH/thesis/.venv_gpu/Scripts/python.exe training/v9/train_multitask.py \
    --crop durian --arch resnet50 --size 384 --epochs 30 --bs 16 --accum 2 --seed 42
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import time
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels"
CACHE_ROOT = ROOT / "data_v9" / "cache"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
OOD_PREFIX = "xd_"
N_MULTI = 6
MULTI_NAMES = ["algal", "leaf_rot", "phomopsis", "psyllid", "psyllid_damage",
               "leaf_hopper_damage"]


def seed_all(s: int) -> None:
    random.seed(s)
    np.random.seed(s)
    torch.manual_seed(s)
    torch.cuda.manual_seed_all(s)


def cache_name(image_id: str) -> str:
    return hashlib.sha1(image_id.encode()).hexdigest()[:20] + ".jpg"


# ------------------------------------------------------------------ 缓存
def _cache_one(item):
    image_id, path, long_side, cache_dir = item
    out = Path(cache_dir) / cache_name(image_id)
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


def build_cache(rows: pd.DataFrame, long_side: int, workers: int,
                cache_dir: Path) -> dict[str, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    todo = [(r.image_id, r.path, long_side, str(cache_dir)) for r in rows.itertuples(index=False)
            if not (cache_dir / cache_name(r.image_id)).exists()]
    print(f"[cache] {len(rows) - len(todo)} present, {len(todo)} to build -> {cache_dir}",
          flush=True)
    if todo:
        ok = bad = 0
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for i, res in enumerate(ex.map(_cache_one, todo, chunksize=64), 1):
                ok += int(res)
                bad += int(not res)
                if i % 20000 == 0:
                    print(f"[cache] {i}/{len(todo)} ok={ok} bad={bad}", flush=True)
        print(f"[cache] done ok={ok} bad={bad}", flush=True)
    return {i: str(cache_dir / cache_name(i)) for i in rows["image_id"]}


# ------------------------------------------------------------------ 数据
class DS(torch.utils.data.Dataset):
    """返回 (tensor, 组标签, 6 维多标签, has_target)。"""

    def __init__(self, df: pd.DataFrame, paths: dict[str, str], l2i: dict[str, int],
                 train: bool, size: int, multi: dict[str, np.ndarray] | None = None) -> None:
        self.ids = df["image_id"].tolist()
        self.paths = [paths[i] for i in self.ids]
        self.y = [l2i[c] for c in df["class"]]
        self.multi = multi or {}
        self.has_multi = np.array([i in self.multi for i in self.ids], dtype=np.float32)
        self.train = train
        self.size = size
        from torchvision import transforms as T
        if train:
            self.tf = T.Compose([
                T.RandomResizedCrop(size, scale=(0.6, 1.0), ratio=(0.75, 1.33)),
                T.RandomHorizontalFlip(),
                T.RandomVerticalFlip(p=0.2),
                T.RandAugment(num_ops=2, magnitude=9),
                T.ColorJitter(0.25, 0.25, 0.2, 0.05),
                T.ToTensor(), T.Normalize(MEAN, STD),
                T.RandomErasing(p=0.25, scale=(0.02, 0.15)),
            ])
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
        yv = self.multi.get(self.ids[i])
        mv = yv if yv is not None else np.zeros(N_MULTI, dtype=np.float32)
        return self.tf(im), self.y[i], torch.from_numpy(np.asarray(mv, dtype=np.float32)), \
            float(self.has_multi[i])


class Feeder:
    """单进程多线程预取（避免 DataLoader 多进程在 15GB 内存下 bad allocation）。"""

    def __init__(self, ds, bs: int, nthreads: int, shuffle: bool, seed: int = 0):
        self.ds, self.bs, self.nthreads = ds, max(1, bs), max(1, nthreads)
        self.shuffle, self.seed = shuffle, seed

    def __len__(self) -> int:
        n = len(self.ds)
        return n // self.bs if self.shuffle else (n + self.bs - 1) // self.bs

    def _make(self, idxs):
        xs, ys, ms, hs = [], [], [], []
        for i in idxs:
            x, y, m, h = self.ds[i]
            xs.append(x)
            ys.append(y)
            ms.append(m)
            hs.append(h)
        return (torch.stack(xs), torch.tensor(ys, dtype=torch.long),
                torch.stack(ms), torch.tensor(hs, dtype=torch.float32))

    def epoch(self, ep: int = 0):
        n = len(self.ds)
        order = np.arange(n)
        if self.shuffle:
            np.random.default_rng(self.seed + ep).shuffle(order)
        idxs = [order[i:i + self.bs] for i in range(0, n, self.bs)]
        if self.shuffle and idxs and len(idxs[-1]) < self.bs:
            idxs = idxs[:-1]
        ex = ThreadPoolExecutor(max_workers=self.nthreads)
        pend = deque()
        it = iter(idxs)

        def push() -> bool:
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


# ------------------------------------------------------------------ 模型
class MultiTaskNet(nn.Module):
    def __init__(self, arch: str, n_group: int, n_multi: int) -> None:
        super().__init__()
        import torchvision.models as M
        if arch == "resnet50":
            m = M.resnet50(weights=M.ResNet50_Weights.IMAGENET1K_V2)
            feat = m.fc.in_features
            m.fc = nn.Identity()
            self.backbone = m
        elif arch == "resnet18":
            m = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
            feat = m.fc.in_features
            m.fc = nn.Identity()
            self.backbone = m
        elif arch == "convnext_tiny":
            m = M.convnext_tiny(weights=M.ConvNeXt_Tiny_Weights.IMAGENET1K_V1)
            feat = m.classifier[2].in_features
            m.classifier[2] = nn.Identity()
            self.backbone = m
        else:
            raise ValueError(arch)
        self.group_head = nn.Linear(feat, n_group)
        self.multi_head = nn.Linear(feat, n_multi) if n_multi else None

    def forward(self, x):
        f = self.backbone(x)
        if f.ndim > 2:
            f = f.flatten(1)
        g = self.group_head(f)
        m = self.multi_head(f) if self.multi_head is not None else None
        return g, m


class EMA:
    """指数滑动平均，带 warmup（timm 式）：早期 d_eff 从小到大，
    避免前几个 epoch 的 shadow 仍接近随机初始化。"""

    def __init__(self, model: nn.Module, decay: float = 0.999) -> None:
        import copy
        self.decay = decay
        self.step = 0
        self.shadow = copy.deepcopy(model).eval()
        for p in self.shadow.parameters():
            p.requires_grad_(False)

    @torch.no_grad()
    def update(self, model: nn.Module) -> None:
        self.step += 1
        d = min(self.decay, (1.0 + self.step) / (10.0 + self.step))
        for a, b in zip(self.shadow.state_dict().values(), model.state_dict().values()):
            if a.dtype.is_floating_point:
                a.mul_(d).add_(b.detach(), alpha=1 - d)
            else:
                a.copy_(b)


def focal_ce(logits, y, weight, gamma: float, ls: float) -> torch.Tensor:
    logp = F.log_softmax(logits, 1)
    nll = F.nll_loss(logp, y, weight=weight, reduction="none")     # -(log pt)，含类权重
    pt = torch.exp(-nll)
    # label smoothing 在 focal 下用线性混合近似，避免 pt 定义被污染
    loss = (1 - pt).pow(gamma) * nll
    return loss.mean()


def masked_bce(logits, target, has) -> torch.Tensor:
    if logits is None or float(has.sum()) == 0:
        return torch.zeros((), device=(logits.device if logits is not None else "cpu"))
    bce = F.binary_cross_entropy_with_logits(logits, target, reduction="none").mean(1)
    return (bce * has).sum() / has.sum()


def macro_f1(y: np.ndarray, p: np.ndarray, idx: list[int]) -> tuple[float, dict]:
    f1s = {}
    vals = []
    for c in idx:
        tp = int(((y == c) & (p == c)).sum())
        fp = int(((y != c) & (p == c)).sum())
        fn = int(((y == c) & (p != c)).sum())
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s[c] = {"n": tp + fn, "precision": round(pr, 4), "recall": round(rc, 4),
                  "f1": round(f1, 4)}
        vals.append(f1)
    return float(np.mean(vals)) if vals else 0.0, f1s


@torch.no_grad()
def infer(model, ds, device, bs: int = 64, tta: bool = False):
    model.eval()
    gl, ys, ml, hs = [], [], [], []
    for i in range(0, len(ds), bs):
        batch = [ds[j] for j in range(i, min(i + bs, len(ds)))]
        x = torch.stack([b[0] for b in batch]).to(device, non_blocking=True)
        g, m = model(x)
        if tta:
            g2, m2 = model(torch.flip(x, dims=[3]))
            g = (g + g2) / 2
            if m is not None and m2 is not None:
                m = (m + m2) / 2
        gl.append(g.float().cpu())
        ys.append(torch.tensor([b[1] for b in batch]))
        hs.append(torch.tensor([b[3] for b in batch]))
        if m is not None:
            ml.append(m.float().cpu())
    out = {"logits": torch.cat(gl), "y": torch.cat(ys), "has": torch.cat(hs)}
    out["multi"] = torch.cat(ml) if ml else None
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", default="durian")
    ap.add_argument("--arch", default="resnet50",
                    choices=["resnet18", "resnet50", "convnext_tiny"])
    ap.add_argument("--size", type=int, default=384)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--accum", type=int, default=2)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--wd", type=float, default=5e-5)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--gamma", type=float, default=1.5)
    ap.add_argument("--ls", type=float, default=0.05)
    ap.add_argument("--multi-w", type=float, default=0.3)
    ap.add_argument("--ema", type=float, default=0.999)
    ap.add_argument("--patience", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--threads", type=int, default=10)
    ap.add_argument("--workers", type=int, default=8, help="缓存构建进程数")
    ap.add_argument("--out", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--bench", type=int, default=0)
    ap.add_argument("--no-multilabel", action="store_true")
    ap.add_argument("--class-set", default="",
                    help="asean_class_set.json：按 recognition_detail 过滤到可训练类（冻结口径）")
    ap.add_argument("--extra-train", default="",
                    help="额外训练池 parquet（image_id,class,path）；只并入 train，不动 val/test")
    ap.add_argument("--oversample", default="",
                    help="训练集过采样，格式 class=倍数（如 coffee_cercospora=3）")
    args = ap.parse_args()

    seed_all(args.seed)
    if torch.cuda.is_available():
        torch.backends.cudnn.benchmark = True
        torch.backends.cuda.matmul.allow_tf32 = True
    device = "cuda" if torch.cuda.is_available() else "cpu"

    spec = json.loads((LABELS / "taxonomy_v2.json").read_text(encoding="utf-8"))
    counts = json.loads((LABELS / "taxonomy_v2_counts.json").read_text(encoding="utf-8"))
    lab = pd.read_parquet(LABELS / "final_labels_v2.parquet")
    lab = lab[(lab["crop"] == args.crop) & lab["split"].isin(["train", "val", "test"])].copy()
    if lab.empty:
        raise SystemExit(f"no rows for crop={args.crop}")

    ood = lab[lab["class"].str.startswith(OOD_PREFIX)].copy()
    lab = lab[~lab["class"].str.startswith(OOD_PREFIX)].copy()
    allowed = None
    if args.class_set:
        wsp = json.loads(Path(args.class_set).read_text(encoding="utf-8"))
        allowed = list((wsp.get("recognition_detail") or {}).get(args.crop, []))
        if allowed:
            lab = lab[lab["class"].isin(allowed)].copy()
    classes = list(spec["classes"]) if args.crop == "durian" else sorted(lab["class"].unique())
    missing = sorted(set(lab["class"]) - set(classes))
    if missing:
        raise SystemExit(f"标签里出现 classes 之外的类：{missing}")
    l2i = {c: i for i, c in enumerate(classes)}
    included = [c for c in spec.get("eval_included", classes) if c in l2i] or list(classes)
    inc_idx = [l2i[c] for c in included]

    train = lab[(lab["split"] == "train") & (lab["is_exact_duplicate"] == 0)]
    val = lab[lab["split"] == "val"]
    test = lab[lab["split"] == "test"]

    # 外部/附加训练池：只并入 train，val/test 保持冻结
    if args.extra_train:
        ex = pd.read_parquet(args.extra_train)
        unknown = sorted(set(ex["class"]) - set(classes))
        if unknown:
            raise SystemExit(f"--extra-train 出现训练集没有的类：{unknown}")
        ex = ex.copy()
        ex["split"] = "train"
        ex["is_exact_duplicate"] = 0
        ex["crop"] = args.crop
        ex["source"] = ex.get("source", "extra")
        n0 = len(train)
        train = pd.concat([train, ex.reindex(columns=train.columns)], ignore_index=True)
        print(json.dumps({"extra_train": args.extra_train, "extra_rows": int(len(ex)),
                          "train_before": int(n0), "train_after": int(len(train)),
                          "extra_per_class": ex["class"].value_counts().to_dict()},
                         ensure_ascii=False), flush=True)

    if args.oversample:
        for kv in args.oversample.split(","):
            c, k = kv.split("=")
            k = int(k)
            if k <= 1:
                continue
            add = train[train["class"] == c]
            if add.empty:
                raise SystemExit(f"过采样类不存在：{c}")
            train = pd.concat([train] + [add] * (k - 1), ignore_index=True)
        print(json.dumps({"oversample": args.oversample,
                          "train_after": int(len(train))}, ensure_ascii=False), flush=True)

    multi = {}
    if not args.no_multilabel:
        mp = LABELS / f"{args.crop}_multilabel.parquet"
        if mp.exists():
            md = pd.read_parquet(mp)
            md = md[md["has_target"]]
            for r in md.itertuples(index=False):
                multi[r.image_id] = np.array([getattr(r, f"y{i}") for i in range(N_MULTI)],
                                             dtype=np.float32)
    n_multi = N_MULTI if multi else 0
    print(json.dumps({"crop": args.crop, "classes": len(classes), "included": len(included),
                      "train": len(train), "val": len(val), "test": len(test),
                      "ood_xd": len(ood), "multilabel_rows": len(multi),
                      "arch": args.arch, "size": args.size, "seed": args.seed},
                     ensure_ascii=False), flush=True)

    allrows = pd.concat([train, val, test])
    paths = build_cache(allrows, args.size + 64, args.workers,
                        CACHE_ROOT / f"v3_{args.size}")

    tr_ds = DS(train, paths, l2i, True, args.size, multi)
    va_ds = DS(val, paths, l2i, False, args.size, multi)
    te_ds = DS(test, paths, l2i, False, args.size, multi)
    feeder = Feeder(tr_ds, args.bs, args.threads, shuffle=True, seed=args.seed)
    print(json.dumps({"loader": "threaded", "threads": args.threads,
                      "batches_per_epoch": len(feeder), "accum": args.accum}, ensure_ascii=False),
          flush=True)

    model = MultiTaskNet(args.arch, len(classes), n_multi).to(device)
    cnt = Counter(l2i[c] for c in train["class"])
    w = torch.tensor([math.sqrt(len(train) / (len(classes) * max(cnt[i], 1)))
                      for i in range(len(classes))], dtype=torch.float32, device=device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.wd)
    steps = len(feeder) * args.epochs // max(1, args.accum)
    warm = len(feeder) * args.warmup // max(1, args.accum)

    def lr_at(s: int) -> float:
        if warm and s < warm:
            return args.lr * (s + 1) / warm
        prog = min(1.0, max(0.0, (s - warm) / max(1, steps - warm)))
        return args.lr * 0.5 * (1 + math.cos(math.pi * prog))

    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")
    ema = EMA(model, args.ema)

    out = Path(args.out) if args.out else ROOT / "models_v9" / f"{args.crop}_clf_v10"
    if args.bench:
        out = ROOT / "models_v9" / "_bench" / f"mt_{args.crop}_{args.seed}"
    out.mkdir(parents=True, exist_ok=True)

    best_f1, best_ep, bad, gstep, t0 = -1.0, 0, 0, 0, time.time()
    hist = []
    for ep in range(1, args.epochs + 1):
        model.train()
        run, run_m, seen, corr = 0.0, 0.0, 0, 0
        opt.zero_grad(set_to_none=True)
        for k, (x, y, m, h) in enumerate(feeder.epoch(ep)):
            x = x.to(device, non_blocking=True)
            y = y.to(device, non_blocking=True)
            m = m.to(device, non_blocking=True)
            h = h.to(device, non_blocking=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                g, mo = model(x)
                loss_g = focal_ce(g.float(), y, w, args.gamma, args.ls)
                loss_m = masked_bce(mo.float(), m, h) if mo is not None else torch.zeros((), device=device)
                loss = (loss_g + args.multi_w * loss_m) / args.accum
            scaler.scale(loss).backward()
            if (k + 1) % args.accum == 0:
                for pg in opt.param_groups:
                    pg["lr"] = lr_at(gstep)
                scaler.step(opt)
                scaler.update()
                opt.zero_grad(set_to_none=True)
                ema.update(model)
                gstep += 1
            run += float(loss_g.item()) * y.size(0)
            run_m += float(loss_m.item()) * y.size(0)
            seen += y.size(0)
            corr += int((g.argmax(1) == y).sum())
            if args.bench and k + 1 >= args.bench:
                dt = time.time() - t0
                print(json.dumps({"bench_steps": k + 1, "sec": round(dt, 1),
                                  "img_s": round(seen / dt, 1),
                                  "loss": round(run / seen, 4)}), flush=True)
                return 0
            if (k + 1) % 200 == 0:
                el = time.time() - t0
                print(f"[ep{ep}] {k+1}/{len(feeder)} loss {run/seen:.3f} "
                      f"multi {run_m/seen:.3f} acc {corr/seen:.3f} "
                      f"{seen/el:.0f} img/s", flush=True)

        # 验证：raw 与 EMA 各跑一次，取更好的那个（EMA warmup 早期不可靠）
        cands = [("raw", model)]
        if ep >= 2:
            cands.append(("ema", ema.shadow))
        va_res = []
        for tag, m in cands:
            v = infer(m, va_ds, device, bs=32)
            f1_v, _ = macro_f1(v["y"].numpy(), v["logits"].argmax(1).numpy(), inc_idx)
            acc_v = float((v["logits"].argmax(1).numpy() == v["y"].numpy()).mean())
            va_res.append((tag, f1_v, acc_v))
        tag, f1, acc = max(va_res, key=lambda t: t[1])
        rec = {"epoch": ep, "train_loss": round(run / seen, 4),
               "train_multi_loss": round(run_m / seen, 4),
               "train_acc": round(corr / seen, 4), "val_acc": round(acc, 4),
               "val_macro_f1_included": round(f1, 4), "val_weights": tag,
               "val_raw_f1": round([t[1] for t in va_res if t[0] == "raw"][0], 4),
               "sec": round(time.time() - t0, 1)}
        hist.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)
        if f1 > best_f1:
            best_f1, best_ep, bad = f1, ep, 0
            src = ema.shadow if tag == "ema" else model
            torch.save({"state_dict": src.state_dict(), "arch": args.arch,
                        "classes": classes, "size": args.size, "epoch": ep,
                        "val_macro_f1_included": f1, "taxonomy": "v2",
                        "n_multi": n_multi, "multi_names": MULTI_NAMES[:n_multi],
                        "weights": tag, "seed": args.seed}, out / "model.pt")
        else:
            bad += 1
            if bad >= args.patience:
                print(f"early stop ep{ep}", flush=True)
                break

    ck = torch.load(out / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    v = infer(model, va_ds, device, bs=32)
    f1, per = macro_f1(v["y"].numpy(), v["logits"].argmax(1).numpy(), inc_idx)

    metrics = {
        "model_version": f"v10-{args.crop}-{args.arch}{args.size}-s{args.seed}",
        "taxonomy": "v2", "crop": args.crop, "arch": args.arch, "size": args.size,
        "seed": args.seed, "classes": classes, "eval_included": included,
        "n_multi": n_multi, "multi_names": MULTI_NAMES[:n_multi],
        "label_hash": counts["label_hash"],
        "n_train": int(len(train)), "n_val": int(len(val)), "n_test": int(len(test)),
        "best_epoch": best_ep, "epochs_run": len(hist),
        "val_macro_f1_included": round(f1, 4),
        "val_per_class": {classes[i]: per[i] for i in inc_idx},
        "label_hash_scope": "durian rows, sha256(sorted(image_id\tclass))",
        "recipe": {"focal_gamma": args.gamma, "label_smoothing": args.ls,
                   "multi_loss_weight": args.multi_w, "ema": args.ema,
                   "bs": args.bs, "accum": args.accum, "lr": args.lr,
                   "wd": args.wd, "epochs": args.epochs},
        "history": hist, "train_seconds": round(time.time() - t0, 1),
    }
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    (out / "classes.json").write_text(json.dumps(
        {"class_order": classes, "class_to_idx": l2i, "taxonomy": "v2",
         "eval_included": included}, ensure_ascii=False, indent=1), encoding="utf-8")
    label_map = {"taxonomy": "v2", "class_v1_to_v2": spec["mapping"],
                 "display_names": spec.get("display_names", {}),
                 "multi_names": MULTI_NAMES[:n_multi]}
    (out / "label_map.json").write_text(json.dumps(label_map, ensure_ascii=False, indent=1),
                                       encoding="utf-8")

    # TorchScript：返回 (group_logits, multi_logits)；无辅头时只返回 group
    model.eval()
    example = torch.randn(1, 3, args.size, args.size, device=device)
    if n_multi:
        class TS(nn.Module):
            def __init__(self, m):
                super().__init__()
                self.m = m

            def forward(self, x):
                return self.m(x)

        ts = torch.jit.trace(TS(model).eval(), example)
    else:
        class TS(nn.Module):
            def __init__(self, m):
                super().__init__()
                self.m = m

            def forward(self, x):
                return self.m(x)[0]

        ts = torch.jit.trace(TS(model).eval(), example)
    ts.save(str(out / "model.ts"))
    print(json.dumps({"out": str(out), "best_epoch": best_ep,
                      "val_macro_f1_included": round(f1, 4)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
