# -*- coding: utf-8 -*-
"""EW：统一多任务数据集（分类 + 严重度）。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from PIL import Image, ImageOps
from torch.utils.data import Dataset

MEAN = [0.485, 0.456, 0.406]
STD = [0.229, 0.224, 0.225]
SEVERITY_NAMES = ["健康", "轻度", "中度", "重度"]


def build_transforms(img_size: int = 224, train: bool = False):
    from torchvision import transforms

    if train:
        return transforms.Compose([
            transforms.Resize(int(img_size * 256 / 224)),
            transforms.RandomCrop(img_size),
            transforms.RandomHorizontalFlip(),
            transforms.RandomRotation(15),
            transforms.ColorJitter(0.2, 0.2, 0.15),
            transforms.ToTensor(),
            transforms.Normalize(MEAN, STD),
        ])
    return transforms.Compose([
        transforms.Resize(int(img_size * 256 / 224)),
        transforms.CenterCrop(img_size),
        transforms.ToTensor(),
        transforms.Normalize(MEAN, STD),
    ])


class CropGuardDataset(Dataset):
    """读取 Parquet 行；缺图/坏图抛出明确异常（不静默跳过）。"""

    def __init__(self, parquet: str | Path, class_to_idx: dict, tf, with_severity: bool = True):
        self.df = pd.read_parquet(parquet)
        self.paths = self.df["image_path"].tolist()
        self.labels = [class_to_idx[y] for y in self.df["unified_label"]]
        sv = self.df["severity_label"].tolist() if with_severity else [None] * len(self.df)
        self.sev = [(-1 if (v is None or (isinstance(v, float) and np.isnan(v))) else int(v)) for v in sv]
        self.tf = tf
        self.image_ids = self.df["image_id"].tolist()

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i: int) -> dict:
        p = self.paths[i]
        try:
            with Image.open(p) as im:
                im.draft("RGB", (320, 320))
                img = ImageOps.exif_transpose(im).convert("RGB")
            x = self.tf(img)
        except Exception as exc:
            raise RuntimeError(f"图像读取失败 {p}: {type(exc).__name__}: {exc}") from exc
        s = self.sev[i]
        return {
            "image": x,
            "label": torch.tensor(self.labels[i], dtype=torch.long),
            "severity": torch.tensor(max(s, 0), dtype=torch.long),
            "severity_mask": torch.tensor(1.0 if s >= 0 else 0.0, dtype=torch.float),
        }
