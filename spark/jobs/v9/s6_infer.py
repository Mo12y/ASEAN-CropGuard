# -*- coding: utf-8 -*-
"""S6 批量推理：Spark mapInPandas + 广播 TorchScript，与在线共用同一预处理。

关键约束：Spark 驱动用 Python313（有 pyspark），执行器必须用 GPU venv（有 torch）。
所以运行时把 `PYSPARK_PYTHON` 指到 `.venv_gpu`，驱动仍是 Python313。

产出：
  data_v9/spark/dwd_inference/     image_id, pred, conf, prob_max, logits(18)
  data_v9/spark/ads_inference_summary/
  reports/v9/s6_infer_meta.json   含与在线的 200 张对拍（≤1e-5）

用法：
  PYSPARK_PYTHON=<venv_gpu>/python.exe python spark/jobs/v9/s6_infer.py --limit 200
  PYSPARK_PYTHON=<venv_gpu>/python.exe python spark/jobs/v9/s6_infer.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, SPARK_OUT, build_spark, write_meta  # noqa: E402

MODEL_DIR = ROOT / "models_v9" / "unified"
SCHEMA = ("image_id string, pred int, conf float, prob_max float, "
          "logits array<float>")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=2)
    ap.add_argument("--out", default=str(SPARK_OUT), help="产出目录（本地或 hdfs:// URI）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--split", default="test")
    ap.add_argument("--bs", type=int, default=64)
    args = ap.parse_args()
    out = args.out.rstrip("/")

    from pyspark.sql import functions as F

    t0 = time.time()
    spark = build_spark("cropguard-v9-s6-infer", partitions=args.partitions)
    df = spark.read.parquet(f"{out}/{args.split}.parquet").select("image_id", "path")
    if args.limit:
        df = df.limit(args.limit)
    n_in = df.count()
    df = df.repartition(args.partitions)

    model_path = str(MODEL_DIR / "model.ts")
    classes = json.loads((MODEL_DIR / "classes.json").read_text(encoding="utf-8"))["class_order"]
    bc_model = spark.sparkContext.broadcast(model_path)
    bc_cls = spark.sparkContext.broadcast(classes)

    def infer(itr):
        import numpy as np
        import pandas as pd
        import torch
        from PIL import Image
        from torchvision import transforms as T

        dev = "cuda" if torch.cuda.is_available() else "cpu"
        model = torch.jit.load(bc_model.value, map_location=dev).eval()
        tf = T.Compose([T.Resize(256), T.CenterCrop(224), T.ToTensor(),
                        T.Normalize((0.485, 0.456, 0.406), (0.229, 0.224, 0.225))])
        for pdf in itr:
            ids, xs = [], []
            for r in pdf.to_dict("records"):
                try:
                    xs.append(tf(Image.open(r["path"]).convert("RGB")))
                    ids.append(r["image_id"])
                except Exception:
                    continue
            if not xs:
                continue
            with torch.no_grad():
                out = model(torch.stack(xs).to(dev))
                logits = out[0] if isinstance(out, (tuple, list)) else out
                prob = torch.softmax(logits.float(), 1).cpu().numpy()
                lg = logits.float().cpu().numpy()
            yield pd.DataFrame({
                "image_id": ids,
                "pred": prob.argmax(1).astype("int32"),
                "conf": prob.max(1).astype("float32"),
                "prob_max": prob.max(1).astype("float32"),
                "logits": [list(map(float, row)) for row in lg],
            })

    out = df.mapInPandas(infer, schema=SCHEMA)
    out.write.mode("overwrite").parquet(f"{out}/dwd_inference")
    n_out = spark.read.parquet(f"{out}/dwd_inference").count()

    ads = (spark.read.parquet(f"{out}/dwd_inference")
           .groupBy("pred").count().withColumnRenamed("count", "n"))
    ads.write.mode("overwrite").parquet(f"{out}/ads_inference_summary")

    # 与在线 Predictor 对拍（同样 200 张，CPU 版在线路径）
    parity = {"n": 0, "max_abs_diff": None}
    try:
        import numpy as np
        sys.path.insert(0, str(ROOT))
        from cropguard.early2.inference import Predictor
        from PIL import Image
        p = Predictor()
        sample = spark.read.parquet(f"{out}/dwd_inference") \
            .join(df, on="image_id").limit(200).collect()
        diffs = []
        for r in sample:
            pr = p.predict(Image.open(r["path"]).convert("RGB"))
            diffs.append(abs(pr["calibrated_conf"] - float(r["conf"])))
        parity = {"n": len(diffs),
                  "max_abs_diff": float(max(diffs)) if diffs else None}
    except Exception as e:
        parity = {"n": 0, "error": f"{type(e).__name__}: {e}"}

    meta = {
        "split": args.split, "input_rows": n_in, "output_rows": n_out,
        "partitions": args.partitions, "batch_size": args.bs,
        "elapsed_s": round(time.time() - t0, 1),
        "throughput_img_s": round(n_out / max(time.time() - t0, 1e-9), 1),
        "parity_vs_online": parity,
        "device_note": "执行器用 PYSPARK_PYTHON=venv_gpu（有 torch），驱动用 Python313（有 pyspark）",
        "outputs": [f"{out}/dwd_inference", f"{out}/ads_inference_summary"],
        "classes": bc_cls.value,
        "apply_distinct": ads.count(),
    }
    write_meta("s6_infer", meta)
    print(json.dumps({k: meta[k] for k in ("input_rows", "output_rows", "elapsed_s",
                                           "throughput_img_s", "parity_vs_online")},
                     ensure_ascii=False))
    spark.stop()
    ok = parity.get("max_abs_diff") is not None and parity["max_abs_diff"] <= 1e-5
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main())
