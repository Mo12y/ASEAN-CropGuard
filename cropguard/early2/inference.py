# -*- coding: utf-8 -*-
"""V9 early2 推理：TorchScript 18 类 + 温度缩放 + Mahalanobis OOD + 分诊 + 严重度策略。

LAD 与训练特征同定义（HSV 绿/褐/黄掩膜 + 最大绿色连通域 + 病斑连通域）。
优先用 cv2（与 scripts/v9/lad.py 完全一致）；无 cv2 时退回 numpy 版（掩膜同阈值，
连通域用 BFS），并在返回里标注 backend，便于排查特征漂移。
"""
from __future__ import annotations

import json
import os
from collections import deque
from pathlib import Path

import numpy as np
import torch
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "models_v9" / "unified"
SEV_DIR = ROOT / "models_v9" / "severity"
POLICY = ROOT / "data_v9" / "severity" / "publish_policy.json"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
SIZE = 224

try:  # 与特征脚本保持同一实现
    import cv2  # type: ignore
    _HAS_CV2 = True
except Exception:
    cv2 = None
    _HAS_CV2 = False


# ---------------------------------------------------------------- LAD
def _masks(img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    """返回 (leaf, lesion) 布尔掩膜；img 已限制到 ≤512。"""
    if _HAS_CV2:
        bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        H, S, V = [hsv[..., i] for i in range(3)]
        green = ((H >= 30) & (H <= 90) & (S >= 40) & (V >= 40)).astype(np.uint8)
        brown = (((H < 25) | (H > 160)) & (S >= 60) & (V >= 30) & (V <= 210)).astype(np.uint8)
        yellow = ((H >= 20) & (H < 35) & (S >= 60) & (V >= 110)).astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(green, 8)
        if n <= 1:
            return np.zeros_like(green, bool), np.zeros_like(green, bool)
        i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
        leaf = (lab == i).astype(np.uint8)
        leaf = cv2.morphologyEx(leaf, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        leaf = cv2.dilate(leaf, np.ones((7, 7), np.uint8))
        lesion = cv2.morphologyEx(((brown | yellow) & leaf).astype(np.uint8),
                                  cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        return leaf.astype(bool), lesion.astype(bool)

    hsv = np.array(img.convert("HSV"))
    H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
    # PIL HSV: H 0-255 对应 0-360°；下面阈值按度数换算
    green = ((H * 360 // 255 >= 30) & (H * 360 // 255 <= 90) & (S >= 40) & (V >= 40))
    brown = (((H * 360 // 255 < 25) | (H * 360 // 255 > 160)) & (S >= 60) & (V >= 30) & (V <= 210))
    yellow = ((H * 360 // 255 >= 20) & (H * 360 // 255 < 35) & (S >= 60) & (V >= 110))
    leaf = _largest_component(green)
    lesion = (brown | yellow) & leaf
    return leaf, lesion


def _largest_component(mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    best = None
    best_n = 0
    for y0 in range(0, h, 4):
        for x0 in range(0, w, 4):
            if not mask[y0, x0] or seen[y0, x0]:
                continue
            q = deque([(y0, x0)])
            seen[y0, x0] = True
            cells = []
            while q:
                y, x = q.popleft()
                cells.append((y, x))
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        q.append((ny, nx))
            if len(cells) > best_n:
                best_n, best = len(cells), cells
    out = np.zeros_like(mask, dtype=bool)
    if best:
        ys, xs = zip(*best)
        out[list(ys), list(xs)] = True
    return out


def _count_lesions(mask: np.ndarray) -> tuple[int, float]:
    """病斑连通域数量与平均面积（相对叶片面积的比例由调用方算）。"""
    if _HAS_CV2:
        m = mask.astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
        areas = [float(a) for a in st[1:, cv2.CC_STAT_AREA]] if n > 1 else []
    else:
        h, w = mask.shape
        seen = np.zeros_like(mask, dtype=bool)
        areas = []
        for y in range(h):
            for x in range(w):
                if mask[y, x] and not seen[y, x]:
                    q = deque([(y, x)])
                    seen[y, x] = True
                    n = 0
                    while q:
                        cy, cx = q.popleft()
                        n += 1
                        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                                seen[ny, nx] = True
                                q.append((ny, nx))
                    areas.append(float(n))
    keep = [a for a in areas if a >= 4]
    return len(keep), (float(np.mean(keep)) if keep else 0.0)


def lad_features(img: Image.Image) -> dict:
    im = img.convert("RGB")
    w, h = im.size
    scale = 512.0 / max(h, w)
    if scale < 1:
        im = im.resize((int(w * scale), int(h * scale)), Image.BILINEAR)
    leaf, lesion = _masks(im)
    leaf_px = float(leaf.sum())
    les_px = float(lesion.sum())
    lad = (les_px / leaf_px) if leaf_px > 0 else 0.0
    n, mean_area = _count_lesions(lesion)
    arr = np.asarray(im, dtype=np.float32)
    if les_px >= 1 and (leaf & ~lesion).sum() >= 1:
        m_les = arr[lesion].mean(axis=0)
        m_leaf = arr[leaf & ~lesion].mean(axis=0)
        contrast = float(np.linalg.norm(m_les - m_leaf))
    else:
        contrast = 0.0
    prog = float(np.clip(0.5 + 0.5 * np.tanh(
        1.2 * (lad - 0.05) * 8 + 0.4 * np.log1p(n) / 3 + 0.3 * contrast / 80), 0, 1))
    return {"lad": float(lad), "lesion_count": int(n),
            "mean_lesion_area": float(mean_area / leaf_px) if leaf_px else 0.0,
            "color_contrast": contrast, "progression_score": prog,
            "backend": "cv2" if _HAS_CV2 else "numpy"}


# ---------------------------------------------------------------- 识别
# 现行推理链（2026-11-25 接入 12.9 产物）：
#   作物判别器 models_v9/crop_clf → 分作物病种模型 models_v9/<crop>_clf
# 旧的 models_v9/unified（18 类）不再作为主路径。
#
# 2026-11-28 T4：新增 CG_MODEL_SET=v10 模型组（taxonomy v2，durian 12 类合并 phomopsis+leaf_rot，
# 384 输入双头模型）。默认仍是 v1，环境变量可秒级回滚。
MODEL_ROOT = ROOT / "models_v9"
CROP_DIR = MODEL_ROOT / "crop_clf"
# 53 类统一模型：网页识别的"能表达的最大类空间"，per-crop 只在稻/榴做窄类集加分
UNIFIED_DIR = MODEL_ROOT / "unified_v2"
CROPS = ("rice", "durian", "coffee", "banana")
MODEL_SET = (os.environ.get("CG_MODEL_SET") or "v10").strip()
MODEL_SETS = {
    "v1": {},
    "v10": {"durian": "durian_clf_v10", "coffee": "coffee_clf_v10"},
}
# 统一模型的 Mahalanobis 分诊：置信够高且距离在域内 → auto；只够中置信 → review
UNIFIED_AUTO_CONF = 0.80
UNIFIED_REVIEW_CONF = 0.50
HEALTHY_SUFFIXES = ("_healthy", "_healthy_leaf", "_healthy_fruit")
_SEV_FALLBACK = {"durian": "durian_clf", "coffee": "coffee_clf"}


def crop_of_class(cls: str) -> str | None:
    """类名 → 作物；rbb_/wsb_ 是水稻虫害，不带作物前缀。"""
    name = str(cls or "")
    for c in CROPS:
        if name.startswith(f"{c}_"):
            return c
    if name.startswith(("rbb_", "wsb_")):
        return "rice"
    return None


def model_dir(crop: str, model_set: str | None = None) -> Path:
    """当前模型组下该作物的模型目录（回滚只需改环境变量）。"""
    s = (model_set or MODEL_SET).strip()
    return MODEL_ROOT / MODEL_SETS.get(s, {}).get(crop, f"{crop}_clf")


def _triage_of(d: Path, keys: tuple[str, ...] = ("crop_conf_reject", "crop_conf_route",
                                                "auto", "review")) -> dict:
    """分诊阈值从模型包读取（WP0：不再写死在代码里）。缺失即报错。"""
    p = d / "triage.json"
    if not p.exists():
        raise RuntimeError(f"分诊配置缺失：{p}")
    j = json.loads(p.read_text(encoding="utf-8"))
    for k in keys:
        if k not in j:
            raise RuntimeError(f"分诊配置缺键 {k}：{p}")
    return j


def _make_tf(size: int):
    from torchvision import transforms as T
    return T.Compose([T.Resize(int(size * 256 / 224)), T.CenterCrop(size),
                      T.ToTensor(), T.Normalize(MEAN, STD)])


class _Clf:
    """单个分类模型：state_dict + 类序 + 温度/先验校正。

    v2（T4, taxonomy v2）模型走 TorchScript（model.ts，双头），避免在推理侧复述训练代码；
    v1 模型仍用 resnet18 + state_dict。
    """

    def __init__(self, d: Path, size: int | None = None) -> None:
        import torch.nn as nn
        import torchvision.models as M
        meta = json.loads((d / "metrics.json").read_text(encoding="utf-8"))
        # crop_clf 的 metrics.json 不写 size，必须显式传入，否则会按 224 预处理而模型是 160 训练的
        self.size = int(size or meta.get("size") or SIZE)
        ck = torch.load(d / "model.pt", map_location="cpu", weights_only=False)
        self.classes = list(ck["classes"])
        self.taxonomy = str(ck.get("taxonomy") or "v1")
        self.v2 = self.taxonomy == "v2"
        self.multi_names = list(ck.get("multi_names") or [])
        self.label_map = {}
        if self.v2:
            self.ts = torch.jit.load(str(d / "model.ts"), map_location="cpu").eval()
            lm = d / "label_map.json"
            if lm.exists():
                self.label_map = json.loads(lm.read_text(encoding="utf-8"))
            self.tta = bool(meta.get("deploy_tta", False))
            self.model = None
        else:
            m = M.resnet18(weights=None)
            m.fc = nn.Linear(m.fc.in_features, len(self.classes))
            m.load_state_dict(ck["state_dict"])
            self.model = m.eval()
            self.ts = None
            self.tta = False
        self.ck = ck
        self.version = str(meta.get("model_version") or d.name)
        # 统一模型带 Mahalanobis OOD：mu/inv/tau；没有就返回 None，不伪造距离
        self.ood = np.load(d / "ood.npz") if (d / "ood.npz").exists() else None
        cal = json.loads((d / "calibration.json").read_text(encoding="utf-8"))
        self.T = float(cal.get("temperature", 1.0) or 1.0)
        self.ood_tau = None
        if self.ood is not None and "tau" in self.ood.files:
            self.ood_tau = float(self.ood["tau"])
        elif cal.get("ood_tau") is not None:
            self.ood_tau = float(cal["ood_tau"])
        tau = float(cal.get("logit_adjust_tau", 0.0) or 0.0)
        prior = cal.get("class_prior") or {}
        self.adj = (np.array([tau * np.log(max(float(prior.get(c, 1.0)), 1e-12))
                              for c in self.classes], dtype=np.float32) if tau else None)
        self.tf = _make_tf(self.size)

    @torch.no_grad()
    def _logits(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor | None]:
        if self.v2:
            out = self.ts(x)
            if isinstance(out, (tuple, list)):
                return out[0], out[1]
            return out, None
        return self.model(x), None

    def _cache_resize(self, img: Image.Image) -> Image.Image:
        """与训练/评估缓存一致：长边先压到 size+64，再走 tf 的 resize+crop。"""
        w, h = img.size
        cap = self.size + 64
        if max(w, h) > cap:
            sc = cap / max(w, h)
            img = img.resize((max(1, int(w * sc)), max(1, int(h * sc))), Image.BICUBIC)
            # 与评估缓存一致：JPEG q92 重编码（训练/评估缓存就是这样落盘的）
            from io import BytesIO
            buf = BytesIO(); img.save(buf, "JPEG", quality=92); buf.seek(0)
            img = Image.open(buf).convert("RGB")
        return img

    @torch.no_grad()
    def forward(self, img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
        """返回 (softmax 概率, 温度缩放后的 logits)；OOD 能量分数需要 logits。"""
        x = self.tf(self._cache_resize(img)).unsqueeze(0)
        g, m = self._logits(x)
        if self.tta:
            g2, m2 = self._logits(torch.flip(x, dims=[3]))
            g = (g + g2) / 2
            if m is not None and m2 is not None:
                m = (m + m2) / 2
        z = g.float() / self.T
        if self.adj is not None:
            z = z + torch.from_numpy(self.adj)
        z = z[0]
        if m is not None:
            self.last_multi = {n: float(v) for n, v in
                               zip(self.multi_names, torch.sigmoid(m.float())[0].tolist())}
        return torch.softmax(z, 0).numpy(), z.numpy()

    @torch.no_grad()
    def probs(self, img: Image.Image) -> np.ndarray:
        return self.forward(img)[0]

    def display_name(self, cls: str) -> str:
        return (self.label_map.get("display_names") or {}).get(cls, cls)

    @torch.no_grad()
    def features(self, img: Image.Image) -> np.ndarray | None:
        """penultimate 特征（512 维，layer4 → avgpool）：只对 v1 state_dict 模型有效。

        统一模型的 ood.npz 就是在这一层拟合的，推理侧必须用同一层，否则距离没有意义。
        """
        if self.model is None:
            return None
        x = self.tf(self._cache_resize(img)).unsqueeze(0)
        m = self.model
        f = m.maxpool(m.relu(m.bn1(m.conv1(x))))
        f = m.layer4(m.layer3(m.layer2(m.layer1(f))))
        return m.avgpool(f).flatten(1).numpy()[0]

    def ood_distance(self, feats: np.ndarray | None,
                     probs: np.ndarray | None) -> float | None:
        """按 top 类取 mu 的马氏距离 sqrt(r @ inv @ r)；没有 ood.npz 返回 None。"""
        if self.ood is None or feats is None or probs is None:
            return None
        try:
            idx = int(np.argmax(probs))
            mu = self.ood["mu"]
            inv = self.ood["inv"]
            if idx >= mu.shape[0]:
                return None
            r = np.asarray(feats, dtype=np.float64) - np.asarray(mu[idx], dtype=np.float64)
            return float(np.sqrt(max(float(r @ inv @ r), 0.0)))
        except Exception:          # noqa: BLE001  OOD 失败不影响识别
            return None


class _SevHead:
    """分作物严重度头：ResNet18 主干 + 3 个 LAD 标量 → sigmoid 连续 s0。

    结构与训练脚本 train_severity_per_crop.py 的 Head 完全一致；
    标量定义必须同训练：clip(lad,0,1)、clip(lesion_count/200,0,1)、clip(color_contrast/160,0,1)。
    """

    def __init__(self, d: Path) -> None:
        import torch.nn as nn
        import torchvision.models as M
        sv = json.loads((d / "severity.json").read_text(encoding="utf-8"))
        self.size = int(sv.get("size") or SIZE)
        ck = torch.load(d / "severity_head.pt", map_location="cpu", weights_only=False)
        sd = ck["state_dict"]
        m = M.resnet18(weights=None)
        self.backbone = nn.Sequential(*list(m.children())[:-1])
        self.backbone.load_state_dict(
            {k[len("backbone."):]: v for k, v in sd.items() if k.startswith("backbone.")})
        self.backbone.eval()
        # 推理侧必须关掉 dropout：Dropout 的 training 标志默认为 True，
        # 不显式 eval() 会让同一张图每次得到不同的 s0（实测 0.04~0.16 的抖动）。
        self.drop = nn.Dropout(0.2)
        self.drop.eval()
        self.sev = nn.Linear(512 + 3, 1)
        self.sev.load_state_dict(
            {k[len("sev."):]: v for k, v in sd.items() if k.startswith("sev.")})
        self.sev.eval()
        self.tf = _make_tf(self.size)

    @torch.no_grad()
    def s0(self, img: Image.Image, feats: dict) -> float:
        x = self.tf(img).unsqueeze(0)
        f = self.backbone(x).flatten(1)
        s = torch.tensor([[
            float(np.clip(feats.get("lad", 0.0), 0, 1)),
            float(np.clip(feats.get("lesion_count", 0.0) / 200.0, 0, 1)),
            float(np.clip(feats.get("color_contrast", 0.0) / 160.0, 0, 1)),
        ]], dtype=torch.float32)
        z = self.drop(torch.cat([f, s], 1))
        return float(torch.sigmoid(self.sev(z)).squeeze(1)[0])


def _unified_triage(conf: float, dist: float | None, tau: float | None) -> str:
    """统一模型分诊：高置信且马氏距离在域内 → auto；中置信 → review；否则 reject。"""
    if conf >= UNIFIED_AUTO_CONF and (dist is None or tau is None or dist <= tau):
        return "auto"
    if conf >= UNIFIED_REVIEW_CONF:
        return "review"
    return "reject"


def _json_triage(tr: dict | None, conf: float, crop_conf: float) -> str:
    """per-crop 分诊：阈值来自该模型包的 triage.json，不在代码里写死。"""
    if not tr:
        return "review"
    if conf >= tr["auto"]["conf"] and crop_conf >= tr["auto"]["crop_conf"]:
        return "auto"
    if conf >= tr["review"]["conf"] and crop_conf >= tr["review"]["crop_conf"]:
        return "review"
    return "reject"


class Predictor:
    """识别仲裁：作物判别 → unified_v2(53) + per-crop → 一致性/拒识。"""

    def __init__(self) -> None:
        self.crop_clf = _Clf(CROP_DIR, size=160)
        self.unified = (_Clf(UNIFIED_DIR, size=192)
                        if (UNIFIED_DIR / "model.pt").exists() else None)
        self.model_set = MODEL_SET
        self.disease = {}
        for c in CROPS:
            d = model_dir(c)
            if (d / "model.pt").exists():
                self.disease[c] = _Clf(d)
        if not self.disease and self.unified is None:
            raise RuntimeError("没有任何识别模型，先跑 12.9")
        self.sev_heads = {}
        # 严重度头来源必须可追溯：v10 目录缺头时回退 v1 头，但要写明用了回退
        self.sev_source = {}
        for c in CROPS:
            d = model_dir(c)
            hp = d / "severity_head.pt"
            src = f"{d.name}/severity_head.pt"
            if not hp.exists() and c in _SEV_FALLBACK:
                hp = MODEL_ROOT / _SEV_FALLBACK[c] / "severity_head.pt"
                src = f"{_SEV_FALLBACK[c]}/severity_head.pt (fallback)"
            if hp.exists():
                try:
                    self.sev_heads[c] = _SevHead(hp.parent)
                    self.sev_source[c] = src
                except Exception:      # noqa: BLE001
                    pass
        self.sev = None
        sp = MODEL_ROOT / "severity"
        if (sp / "model.ts").exists():
            self.sev = torch.jit.load(str(sp / "model.ts"), map_location="cpu").eval()
        self.policy = json.loads(POLICY.read_text(encoding="utf-8")) if POLICY.exists() else {}
        # 分诊阈值：作物判别器一份（早拒/路由），各作物模型各一份（最终分诊）
        self.crop_triage = _triage_of(CROP_DIR, ("crop_conf_reject", "crop_conf_route"))
        self.triage = {c: _triage_of(model_dir(c)) for c in self.disease}

    @torch.no_grad()
    def predict(self, img: Image.Image) -> dict:
        """一张图走完仲裁；unified 缺失时才退回纯 per-crop 旧链。"""
        if self.unified is None:
            return self._predict_per_crop(img)

        cp = self.crop_clf.probs(img)
        ci = int(cp.argmax())
        crop_name = self.crop_clf.classes[ci]
        crop_conf = float(cp[ci])
        top_crop = [{"class": self.crop_clf.classes[i], "confidence": float(cp[i])}
                    for i in np.argsort(-cp)[:3]]

        if crop_name == "unknown" or crop_conf < self.crop_triage["crop_conf_reject"]:
            return {"class": "unknown", "crop": "unknown", "confidence": crop_conf,
                    "raw_conf": crop_conf, "calibrated_conf": crop_conf,
                    "ood_score": None, "triage": "reject", "top3": top_crop,
                    "crop_confidence": crop_conf, "recognition_mode": "crop_reject",
                    "decision": "作物未能判定"}

        u = self.unified
        up, uz = u.forward(img)
        uk = int(np.argmax(up))
        u_cls, u_conf = u.classes[uk], float(up[uk])
        u_dist = u.ood_distance(u.features(img), up)
        u_triage = _unified_triage(u_conf, u_dist, getattr(u, "ood_tau", None))
        u_energy = float(-np.logaddexp.reduce(np.asarray(uz, dtype=np.float64)))

        # 咖啡/香蕉：per-crop 只有 4 类（无 healthy/anthracnose/panama），绝不使用
        agree = crop_of_class(u_cls) == crop_name
        if crop_name in ("coffee", "banana"):
            idx = [i for i, c in enumerate(u.classes) if c.startswith(f"{crop_name}_")]
            sub = up[idx] if idx else None
            if sub is None or float(sub.sum()) <= 0:
                return self._predict_per_crop(img)
            k = int(np.argmax(sub))
            final_cls = u.classes[idx[k]]
            final_conf = float(sub[k] / float(sub.sum()))
            mode, triage, tsrc = "unified_masked", _unified_triage(
                final_conf, u_dist, getattr(u, "ood_tau", None)), "unified_mahalanobis"
            probs_used, classes_used = up, u.classes
            energy, model_version = u_energy, u.version
            per_cls, per_conf = None, 0.0
        else:
            per_cls, per_conf, per_p, per_z = None, 0.0, None, None
            m_per = self.disease.get(crop_name)
            if m_per is not None:
                per_p, per_z = m_per.forward(img)
                k = int(np.argmax(per_p))
                per_cls, per_conf = m_per.classes[k], float(per_p[k])
            # per-crop 的输出空间比 53 类小（durian v10 把 leaf_rot+phomopsis 合成复合类，
            # rice v1 缺 4 个虫害/叶蝉类）。统一模型能给、per-crop 表达不了的类以统一模型为准，
            # 否则这些类永远只能被硬塞进最近的已知类。
            u_only = m_per is not None and u_cls not in m_per.classes
            prefer_unified = u_only and u_conf >= 0.50
            if m_per is not None and per_conf >= 0.50 and agree and not prefer_unified:
                final_cls, final_conf = per_cls, per_conf
                mode = "per_crop"
                triage = _json_triage(self.triage.get(crop_name), per_conf, crop_conf)
                tsrc = "triage_json"
                probs_used, classes_used = per_p, m_per.classes
                energy = float(-np.logaddexp.reduce(np.asarray(per_z, dtype=np.float64)))
                model_version = m_per.version
            elif u_triage != "reject" and agree:
                final_cls, final_conf = u_cls, u_conf
                mode, triage, tsrc = "unified", u_triage, "unified_mahalanobis"
                probs_used, classes_used = up, u.classes
                energy, model_version = u_energy, u.version
            else:
                # 作物判别与 53 类模型不一致，或统一模型不敢认：说 low_conf，不硬塞
                final_cls, final_conf = u_cls, u_conf
                mode = "low_conf"
                triage = "reject" if u_triage == "reject" else "review"
                tsrc = "unified_mahalanobis"
                probs_used, classes_used = up, u.classes
                energy, model_version = u_energy, u.version

        top3 = [{"class": classes_used[i], "confidence": float(probs_used[i])}
                for i in np.argsort(-probs_used)[:3]]
        crop_final = crop_of_class(final_cls) or crop_name
        out = {"class": final_cls, "crop": crop_final, "confidence": final_conf,
               "raw_conf": final_conf, "calibrated_conf": final_conf,
               "ood_score": energy, "od_score": energy, "ood_method": "energy_logsumexp",
               "triage": triage, "top3": top3,
               "crop_confidence": crop_conf, "crop_guess": crop_name,
               "joint_confidence": final_conf * crop_conf,
               "model_version": model_version, "model_set": self.model_set,
               "decision": f"{crop_final} → {final_cls}"}
        out.update({
            "disease_class": final_cls, "class_prob": final_conf,
            "recognition_mode": mode, "triage_source": tsrc,
            "unified_class": u_cls, "unified_conf": round(u_conf, 6),
            "unified_triage": u_triage,
            "ood_distance": (None if u_dist is None else round(u_dist, 3)),
            "ood_tau": getattr(u, "ood_tau", None),
            "per_crop_class": per_cls,
            "per_crop_conf": (None if per_cls is None else round(per_conf, 6)),
            "agreement": bool(agree),
        })
        m2 = self.disease.get(crop_final)
        if mode == "per_crop" and m2 is not None and m2.v2:
            ml = dict(getattr(m2, "last_multi", {}) or {})
            out["multilabel"] = ml
            out["disease_name"] = m2.display_name(final_cls)
            out["taxonomy"] = m2.taxonomy
            if final_cls.endswith("_phomopsis_complex"):
                # 复合类在风险侧映射到 durian_phomopsis；θ/K/参数表不动
                out["risk_subclass"] = "durian_phomopsis"
                out["risk_subclass_uncertain"] = bool(
                    ml.get("phomopsis", 0.0) < 0.65 and ml.get("leaf_rot", 0.0) < 0.65)
        return out

    @torch.no_grad()
    def _predict_per_crop(self, img: Image.Image) -> dict:
        """旧链（作物判别 + 分作物模型联合概率），仅在 unified 缺失时兜底。"""
        cp = self.crop_clf.probs(img)
        ci = int(cp.argmax())
        crop_name = self.crop_clf.classes[ci]
        crop_conf = float(cp[ci])
        top_crop = [{"class": self.crop_clf.classes[i], "confidence": float(cp[i])}
                    for i in np.argsort(-cp)[:3]]

        if crop_name == "unknown" or crop_conf < self.crop_triage["crop_conf_reject"]:
            return {"class": "unknown", "crop": "unknown", "confidence": crop_conf,
                    "raw_conf": crop_conf, "calibrated_conf": crop_conf,
                    "ood_score": None, "triage": "reject", "top3": top_crop,
                    "crop_confidence": crop_conf, "recognition_mode": "crop_reject",
                    "decision": "作物未能判定"}

        # 作物置信不足时，四个作物的病种模型全跑，取联合概率最大的一组。
        # 动机：咖啡与榴莲叶形相近，实测 crop_clf 会把越南田间咖啡判成榴莲；
        # 病种模型是作物专属的，用联合概率兜住路由错误，代价仅多 3 次前向。
        if crop_conf >= self.crop_triage["crop_conf_route"]:
            cand = [int(ci)]
        else:
            cand = [i for i, c in enumerate(self.crop_clf.classes) if c in self.disease]
        best = None
        for ci in cand:
            name = self.crop_clf.classes[int(ci)]
            cconf = float(cp[int(ci)])
            m = self.disease[name]
            p, z = m.forward(img)
            k = int(np.argmax(p))
            j = float(p[k]) * cconf
            if best is None or j > best[0]:
                best = (j, name, cconf, m, p, k, z)
        if best is None:
            return {"class": "unknown", "crop": "unknown", "confidence": crop_conf,
                    "raw_conf": crop_conf, "calibrated_conf": crop_conf,
                    "ood_score": None, "triage": "reject", "top3": top_crop,
                    "crop_confidence": crop_conf, "decision": "作物无可用模型"}
        _, crop_name, crop_conf, m, p, k, z = best
        cls = m.classes[k]
        conf = float(p[k])
        joint = conf * crop_conf
        # OOD 能量分数：E = -logsumexp(z)，越大越像域外；缺失时返回 None，不伪造
        energy = float(-np.logaddexp.reduce(np.asarray(z, dtype=np.float64)))
        tr = self.triage[crop_name]
        if conf >= tr["auto"]["conf"] and crop_conf >= tr["auto"]["crop_conf"]:
            triage = "auto"
        elif conf >= tr["review"]["conf"] and crop_conf >= tr["review"]["crop_conf"]:
            triage = "review"
        else:
            triage = "reject"
        top3 = [{"class": m.classes[i], "confidence": float(p[i])}
                for i in np.argsort(-p)[:3]]
        out = {"class": cls, "crop": crop_name, "confidence": conf,
               "raw_conf": conf, "calibrated_conf": conf,
               "ood_score": energy, "od_score": energy, "ood_method": "energy_logsumexp",
               "triage": triage, "top3": top3,
               "crop_confidence": crop_conf, "joint_confidence": joint,
               "model_version": m.version, "model_set": self.model_set,
               "decision": f"{crop_name} → {cls}"}
        out["disease_class"] = cls
        out["class_prob"] = conf
        if m.v2:
            ml = dict(getattr(m, "last_multi", {}) or {})
            out["multilabel"] = ml
            out["disease_name"] = m.display_name(cls)
            out["taxonomy"] = m.taxonomy
            if cls.endswith("_phomopsis_complex"):
                # leaf_rot 从未进入 24 类风险参数表（disease_params.csv），
                # 复合类在风险侧唯一可映射的子类是 durian_phomopsis；不改 θ/K/参数表。
                out["risk_subclass"] = "durian_phomopsis"
                out["risk_subclass_uncertain"] = bool(
                    ml.get("phomopsis", 0.0) < 0.65 and ml.get("leaf_rot", 0.0) < 0.65)
        return out

    @torch.no_grad()
    def severity_s0(self, img: Image.Image, crop: str, feats: dict):
        """连续严重度 s0（13.2）。没有可用严重度头时返回 None（调用方给 NO_S0）。"""
        head = self.sev_heads.get(crop)
        if head is None:
            return None
        try:
            return head.s0(img, feats)
        except Exception:              # noqa: BLE001
            return None

    def severity_source(self, crop: str) -> str | None:
        """该作物 s0 用的是哪个头（含 fallback 标注），供 version_vector 留痕。"""
        return self.sev_source.get(crop)

    @torch.no_grad()
    def severity_for(self, img: Image.Image, cls: str, lad: float):
        """按 publish_policy：lad / head / not_assessable（沿用既有定义）。"""
        if cls.endswith("_healthy"):
            return 0, "rule_healthy", 1.0
        if cls.endswith(("_hispa", "_stem_borer")):
            return None, "not_assessable", 0.0
        pol = self.policy.get(cls, {})
        if POLICY.exists():
            try:
                self.policy = json.loads(POLICY.read_text(encoding="utf-8"))
                pol = self.policy.get(cls, pol)
            except Exception:
                pass
        method = pol.get("method", "not_assessable")
        if method == "lad" and lad > 0:
            t1 = float(pol.get("threshold", 0.05))
            return (1 if lad < t1 else 3), "lad_calibrated", float(pol.get("ba_test", 0.0))
        if method == "head" and self.sev is not None:
            p = torch.softmax(self.sev(self._tf_legacy(img)).detach().float().cpu(), 1)[0].numpy()
            k = int(p.argmax())
            mapping = {0: 0, 1: 1, 2: 3}
            return mapping[k], "expert_3level", float(p[k])
        return None, "not_assessable", 0.0

    def _tf_legacy(self, img: Image.Image) -> torch.Tensor:
        from torchvision import transforms as T
        tf = T.Compose([T.Resize(int(SIZE * 256 / 224)), T.CenterCrop(SIZE),
                        T.ToTensor(), T.Normalize(MEAN, STD)])
        return tf(img).unsqueeze(0)
