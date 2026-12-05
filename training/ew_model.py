# -*- coding: utf-8 -*-
"""EW：统一 ResNet18 双头模型。"""
from __future__ import annotations

import torch
import torch.nn as nn
from torchvision.models import ResNet18_Weights, resnet18


class CropGuardNet(nn.Module):
    """ResNet18 backbone + 作物/病害分类头 + 严重度 4 级头。"""

    def __init__(self, n_class: int, pretrained: bool = True):
        super().__init__()
        weights = ResNet18_Weights.IMAGENET1K_V1 if pretrained else None
        self.backbone = resnet18(weights=weights)
        self.backbone.fc = nn.Identity()
        self.classifier = nn.Linear(512, n_class)
        self.severity_head = nn.Linear(512, 4)

    def forward(self, x: torch.Tensor):
        feat = self.backbone(x)
        return self.classifier(feat), self.severity_head(feat)


def load_model(path: str, n_class: int, device: str = "cpu") -> CropGuardNet:
    ck = torch.load(path, map_location="cpu", weights_only=False)
    model = CropGuardNet(n_class, pretrained=False)
    model.load_state_dict(ck["state_dict"])
    model.to(device).eval()
    return model
