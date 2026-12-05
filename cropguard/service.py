# -*- coding: utf-8 -*-
"""第 4 步：在线识图 + 预警服务（单页 + JSON API）。

链路：上传图片 → CNN 识别（本地 GPU）→ 取该区域该病害的最新历史 + 气象
      → 随机森林给出下周风险等级 → 高风险生成告警。

启动：
  ..\\.venv_gpu\\Scripts\\python.exe -m uvicorn cropguard.service:app --host 127.0.0.1 --port 8010
"""
from __future__ import annotations

import io
import json
import time
import uuid
from pathlib import Path

import torch
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image
from torchvision import transforms

from . import config
from .risk_runtime import LEVEL_ZH, RiskModel
from .taxonomy import classes_for, order_for

app = FastAPI(title="东盟热带作物病虫害识别预警 v2")

STATE: dict = {}
ALERT_LOG = config.DATA / "alerts.jsonl"
UPLOAD_DIR = config.DATA / "uploads"


def _device():
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


class Vision:
    def __init__(self):
        self.device = _device()
        self.tf = transforms.Compose([
            transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
        ])
        self.models, self.classes, self.zh = {}, {}, {}

    def load(self, crop: str):
        if crop in self.models:
            return
        d = config.MODELS / crop
        m = torch.jit.load(str(d / "model_ts.pt"), map_location=self.device).eval()
        meta = json.loads((d / "classes.json").read_text(encoding="utf-8"))
        self.models[crop] = m
        self.classes[crop] = meta["class_order"]
        self.zh[crop] = {c: v["zh"] for c, v in meta["classes"].items()}

    @torch.no_grad()
    def predict(self, crop: str, img: Image.Image) -> dict:
        self.load(crop)
        x = self.tf(img.convert("RGB")).unsqueeze(0).to(self.device)
        prob = self.models[crop](x).softmax(1)[0].cpu()
        top = torch.topk(prob, k=min(3, prob.numel()))
        return {
            "crop": crop,
            "label": self.classes[crop][int(top.indices[0])],
            "label_zh": self.zh[crop][self.classes[crop][int(top.indices[0])]],
            "conf": round(float(top.values[0]), 4),
            "top3": [{"label": self.classes[crop][int(i)], "zh": self.zh[crop][self.classes[crop][int(i)]],
                      "p": round(float(v), 4)} for v, i in zip(top.values, top.indices)],
        }


@app.on_event("startup")
def _startup():
    STATE["vision"] = Vision()
    STATE["risk"] = RiskModel()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[service] device={STATE['vision'].device}  risk trees={len(STATE['risk'].rf['trees'])}")


@app.get("/")
def index():
    return FileResponse(str(Path(__file__).parent / "static" / "index.html"))


@app.get("/api/meta")
def meta():
    risk: RiskModel = STATE["risk"]
    return {
        "crops": [{"key": "durian", "name": "榴莲", "classes": len(order_for("durian"))},
                  {"key": "rice", "name": "水稻", "classes": len(order_for("rice"))}],
        "regions": [{"key": k, "name": v["name"]} for k, v in config.REGIONS.items()],
        "risk_diseases": {c: risk.diseases_of(c) for c in ("durian", "rice")},
        "levels": LEVEL_ZH,
    }


@app.post("/api/predict")
async def predict(image: UploadFile = File(...), crop: str = Form("durian"),
                  region: str = Form("long_an_vn"), disease: str = Form("")):
    t0 = time.time()
    raw = await image.read()
    img = Image.open(io.BytesIO(raw))
    vis: Vision = STATE["vision"]
    rec = vis.predict(crop, img)

    risk_model: RiskModel = STATE["risk"]
    target = disease or (rec["label"] if rec["label"] in risk_model.diseases else risk_model.top_disease(region))
    risk = risk_model.predict(region, target, det_conf=rec["conf"],
                              suppress_alert=rec["label"] == "healthy")

    uid = uuid.uuid4().hex[:12]
    (UPLOAD_DIR / f"{uid}.jpg").write_bytes(raw)
    out = {"id": uid, "recognition": rec, "risk": risk, "elapsed_ms": int((time.time() - t0) * 1000)}
    if risk["alert"]:
        ALERT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ALERT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **out}, ensure_ascii=False) + "\n")
    return JSONResponse(out)


@app.get("/api/warnings")
def warnings(limit: int = 20):
    if not ALERT_LOG.exists():
        return {"items": []}
    lines = ALERT_LOG.read_text(encoding="utf-8").strip().splitlines()[-limit:]
    return {"items": [json.loads(x) for x in reversed(lines)]}


@app.get("/api/health")
def health():
    return {"ok": True, "device": str(STATE["vision"].device) if "vision" in STATE else "n/a"}
