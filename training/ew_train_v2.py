# -*- coding: utf-8 -*-
"""30-day early-warning models: GBT vs LSTM vs compact TFT, plus late fusion.

Inputs: data_v9/warning/ew_dataset.parquet + ew_seq.npz (built by
scripts/ew/build_ew_dataset.py).

Reported (never accuracy): PR-AUC, recall at a 10% / 20% alarm budget, median
lead time of the caught events, Brier score and ECE, stratified by
case_type (observed / constructed) and per case.

The TFT here is a compact re-implementation of the TFT blocks that matter for a
tabular+sequence input -- variable selection networks, LSTM encoder,
interpretable multi-head attention and GRN gating.  It is not the
pytorch-forecasting package, and it is not described as such.

Late fusion: logistic stacking of the three calibrated probabilities, weights
fitted on val only.

Outputs (model artifacts):
  models_v9/warning_v2/{gbt.pkl,lstm.pt,tft.pt,fusion.json,feature_spec.json}
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data_v9" / "warning"
OUT = ROOT / "models_v9" / "warning_v2"
NUM = ["sev_now", "sev_slope", "n_obs", "gap_ratio", "horizon_days",
       "w_f_mean", "w_rain_sum", "w_rh_mean", "w_t_mean",
       "seq_sev_mean", "seq_sev_max", "seq_f_mean", "seq_rain_sum"]
CAT = ["crop", "class"]


def encode(df: pd.DataFrame, spec: dict | None = None):
    if spec is None:
        spec = {"crop": sorted(df["crop"].dropna().unique()),
                "class": sorted(df["class"].dropna().unique())}
    parts = [df[NUM].astype(float).fillna(0.0).to_numpy()]
    names = list(NUM)
    for c in CAT:
        for v in spec[c]:
            parts.append((df[c] == v).astype(float).to_numpy()[:, None])
            names.append(f"{c}={v}")
    return np.concatenate(parts, axis=1), names, spec


def seq_tensor(seq: np.ndarray) -> np.ndarray:
    s = seq.copy()
    s[:, :, 3] = np.log1p(np.clip(s[:, :, 3], 0, None)) / 5.0   # rain
    s[:, :, 4] = s[:, :, 4] / 100.0                             # RH
    s[:, :, 5] = s[:, :, 5] / 40.0                              # temperature
    return s.astype(np.float32)


def ece(prob, y, bins=10):
    prob = np.asarray(prob, float)
    y = np.asarray(y, float)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (prob >= edges[i]) & (prob < edges[i + 1] if i < bins - 1 else prob <= 1)
        if m.sum():
            e += m.mean() * abs(y[m].mean() - prob[m].mean())
    return float(e)


def recall_at(prob, y, frac):
    k = max(1, int(round(len(prob) * frac)))
    order = np.argsort(-prob)[:k]
    return float(np.asarray(y)[order].sum() / max(1, np.asarray(y).sum()))


def metrics(prob, y, tte, thr=None) -> dict:
    y = np.asarray(y, int)
    out = {"n": int(len(y)), "events": int(y.sum()), "prevalence": round(float(y.mean()), 4)}
    if y.sum() == 0 or y.sum() == len(y):
        out.update({"pr_auc": None, "brier": None})
        return out
    out["pr_auc"] = round(float(average_precision_score(y, prob)), 4)
    out["brier"] = round(float(brier_score_loss(y, prob)), 4)
    out["ece"] = round(ece(prob, y), 4)
    out["recall_at_10"] = round(recall_at(prob, y, 0.10), 4)
    out["recall_at_20"] = round(recall_at(prob, y, 0.20), 4)
    if thr is not None:
        caught = (np.asarray(prob) >= thr) & (y == 1)
        tt = np.asarray(tte, float)[caught]
        out["median_lead_days"] = (round(float(np.nanmedian(tt)), 1)
                                   if np.isfinite(tt).any() else None)
        out["alarm_rate"] = round(float((np.asarray(prob) >= thr).mean()), 4)
    return out


class GRN(nn.Module):
    def __init__(self, d_in: int, d_hidden: int) -> None:
        super().__init__()
        self.fc1 = nn.Linear(d_in, d_hidden)
        self.fc2 = nn.Linear(d_hidden, d_hidden)
        self.gate = nn.Linear(d_hidden, d_hidden)
        self.skip = nn.Linear(d_in, d_hidden) if d_in != d_hidden else nn.Identity()
        self.norm = nn.LayerNorm(d_hidden)

    def forward(self, x):
        h = torch.nn.functional.elu(self.fc1(x))
        h = self.fc2(h)
        g = torch.sigmoid(self.gate(h))
        return self.norm(self.skip(x) + g * h)


class VSN(nn.Module):
    """Variable selection network over the feature axis."""

    def __init__(self, n_var: int, d_hidden: int) -> None:
        super().__init__()
        self.proj = nn.Linear(n_var, n_var * d_hidden)
        self.n_var, self.d = n_var, d_hidden
        self.sel = GRN(n_var, n_var)
        self.out = GRN(d_hidden, d_hidden)

    def forward(self, x):          # (B, T, n_var)
        b, t, _ = x.shape
        w = torch.softmax(self.sel(x).view(b * t, self.n_var), dim=-1)
        v = self.proj(x).view(b * t, self.n_var, self.d)
        z = (v * w.unsqueeze(-1)).sum(1).view(b, t, self.d)
        return self.out(z)


class CompactTFT(nn.Module):
    def __init__(self, n_seq: int, n_static: int, hidden: int = 64, heads: int = 4):
        super().__init__()
        self.vsn_seq = VSN(n_seq, hidden)
        self.vsn_static = VSN(n_static, hidden)
        self.lstm = nn.LSTM(hidden, hidden, batch_first=True)
        self.attn = nn.MultiheadAttention(hidden, heads, batch_first=True)
        self.gate = GRN(hidden * 2, hidden)
        self.head = nn.Sequential(nn.Linear(hidden, hidden), nn.ReLU(),
                                  nn.Dropout(0.1), nn.Linear(hidden, 1))

    def forward(self, seqs, static, mask):
        z = self.vsn_seq(seqs)
        h, _ = self.lstm(z)
        key_pad = mask <= 0
        a, _ = self.attn(h, h, h, key_padding_mask=key_pad, need_weights=False)
        last = mask.sum(1).clamp(min=1).long() - 1
        pooled = a[torch.arange(a.size(0)), last]
        s = self.vsn_static(static.unsqueeze(1)).squeeze(1)
        return self.head(self.gate(torch.cat([pooled, s], -1))).squeeze(-1)


class LSTMNet(nn.Module):
    def __init__(self, n_seq: int, n_static: int, hidden: int = 64):
        super().__init__()
        self.lstm = nn.LSTM(n_seq, hidden, batch_first=True)
        self.static = nn.Sequential(nn.Linear(n_static, hidden), nn.ReLU())
        self.head = nn.Sequential(nn.Linear(hidden * 2, hidden), nn.ReLU(),
                                  nn.Dropout(0.1), nn.Linear(hidden, 1))

    def forward(self, seqs, static, mask):
        h, _ = self.lstm(seqs)
        last = mask.sum(1).clamp(min=1).long() - 1
        pooled = h[torch.arange(h.size(0)), last]
        return self.head(torch.cat([pooled, self.static(static)], -1)).squeeze(-1)


def train_nn(model, tr, va, device, epochs=8, bs=512, lr=5e-4, pos_weight=2.0):
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    lossf = nn.BCEWithLogitsLoss(pos_weight=torch.tensor(pos_weight, device=device))
    S, X, M, Y = tr
    Vs, VX, VM, VY = va
    n = len(Y)
    best, best_state = -1, None
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(n, device=device)
        tot = 0.0
        for i in range(0, n, bs):
            idx = perm[i:i + bs]
            opt.zero_grad(set_to_none=True)
            out = model(S[idx], X[idx], M[idx])
            loss = lossf(out, Y[idx])
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            tot += float(loss) * len(idx)
        model.eval()
        with torch.no_grad():
            pv = torch.sigmoid(model(Vs, VX, VM)).cpu().numpy()
            pv = np.nan_to_num(pv, nan=0.5, posinf=1.0, neginf=0.0)
        ap = average_precision_score(VY.cpu().numpy(), pv) if 0 < VY.sum() < len(VY) else 0.0
        print(f"  ep{ep+1} loss {tot/n:.4f} val_pr_auc {ap:.4f}", flush=True)
        if ap > best:
            best, best_state = ap, {k: v.detach().clone() for k, v in model.state_dict().items()}
    if best_state:
        model.load_state_dict(best_state)
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=20261122)
    args = ap.parse_args()
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    OUT.mkdir(parents=True, exist_ok=True)

    df = pd.read_parquet(DATA / "ew_dataset.parquet")
    raw_seq = np.load(DATA / "ew_seq.npz")["seq"].astype(np.float32)
    msk = raw_seq[:, :, 1]
    denom = np.maximum(msk.sum(1), 1.0)
    df["seq_sev_mean"] = (raw_seq[:, :, 0] * msk).sum(1) / denom
    df["seq_sev_max"] = np.where(msk > 0, raw_seq[:, :, 0], -1).max(1)
    df["seq_f_mean"] = (np.nan_to_num(raw_seq[:, :, 2]) * msk).sum(1) / denom
    df["seq_rain_sum"] = (np.nan_to_num(raw_seq[:, :, 3]) * msk).sum(1)
    raw_seq = np.nan_to_num(raw_seq, nan=0.0, posinf=0.0, neginf=0.0)
    seq = seq_tensor(raw_seq)
    X, names, spec = encode(df)
    tr = (df["split"] == "train").to_numpy()
    va = (df["split"] == "val").to_numpy()
    te = (df["split"] == "test").to_numpy()

    y = df["event"].astype(float).to_numpy()
    pos_w = float((1 - y[tr].mean()) / max(y[tr].mean(), 1e-6))
    print(json.dumps({"rows": len(df), "features": len(names),
                      "train": int(tr.sum()), "val": int(va.sum()), "test": int(te.sum()),
                      "pos_weight": round(pos_w, 3)}), flush=True)

    # ---------------- GBT ----------------
    gbt = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_leaf_nodes=31, min_samples_leaf=40,
        l2_regularization=1.0, random_state=args.seed)
    gbt.fit(X[tr], y[tr])
    p_gbt_va = gbt.predict_proba(X[va])[:, 1]
    p_gbt_te = gbt.predict_proba(X[te])[:, 1]

    # ---------------- sequence models ----------------
    mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-6
    Xn = np.clip((X - mu) / sd, -8, 8).astype(np.float32)
    S = torch.tensor(seq, device=device)
    Xs = torch.tensor(Xn, device=device)
    M = torch.tensor(seq[:, :, 1], device=device)
    Y = torch.tensor(y, device=device)

    def pack(mask_bool):
        idx = torch.tensor(np.where(mask_bool)[0], device=device)
        return S[idx], Xs[idx], M[idx], Y[idx]

    lstm = LSTMNet(seq.shape[2], X.shape[1]).to(device)
    print("LSTM", flush=True)
    train_nn(lstm, pack(tr), pack(va), device, epochs=args.epochs, pos_weight=pos_w)
    tft = CompactTFT(seq.shape[2], X.shape[1]).to(device)
    print("TFT(compact)", flush=True)
    train_nn(tft, pack(tr), pack(va), device, epochs=args.epochs, pos_weight=pos_w)

    def predict(model, mask_bool):
        model.eval()
        s, x, m, _ = pack(mask_bool)
        with torch.no_grad():
            return torch.sigmoid(model(s, x, m)).cpu().numpy()

    p_lstm_va, p_lstm_te = predict(lstm, va), predict(lstm, te)
    p_tft_va, p_tft_te = predict(tft, va), predict(tft, te)

    # ---------------- late fusion (stacked on val) ----------------
    Zva = np.stack([p_gbt_va, p_lstm_va, p_tft_va], 1)
    Zte = np.stack([p_gbt_te, p_lstm_te, p_tft_te], 1)
    stack = LogisticRegression(C=1.0, max_iter=1000).fit(Zva, y[va])
    p_fuse_te = stack.predict_proba(Zte)[:, 1]
    p_fuse_va = stack.predict_proba(Zva)[:, 1]

    thr = float(np.quantile(p_fuse_va, 0.90))     # 10% alarm budget on val

    te_df = df[te].reset_index(drop=True)
    results = {}
    for name, p in [("gbt", p_gbt_te), ("lstm", p_lstm_te), ("tft", p_tft_te),
                    ("late_fusion", p_fuse_te)]:
        rows = {}
        for stratum, m in [("all", np.ones(len(p), bool)),
                           ("observed", (te_df["case_type"] == "observed").to_numpy()),
                           ("constructed", (te_df["case_type"] == "constructed").to_numpy())]:
            if m.sum() < 20:
                continue
            rows[stratum] = metrics(p[m], te_df.loc[m, "event"].to_numpy(),
                                    te_df.loc[m, "time_to_event"].to_numpy(), thr)
        per_case = {}
        for cid, g in te_df.groupby("case_id"):
            if len(g) < 30:
                continue
            ii = g.index.to_numpy()
            per_case[cid] = metrics(p[ii], g["event"].to_numpy(),
                                    g["time_to_event"].to_numpy(), thr)
        results[name] = {"by_stratum": rows, "per_case": per_case}

    print("=" * 78)
    for name, r in results.items():
        print(f"\n[{name}]")
        for s, m in r["by_stratum"].items():
            print(f"  {s:12s} n={m['n']:6d} prev={m['prevalence']:.3f} "
                  f"PR-AUC={m.get('pr_auc')} R@10={m.get('recall_at_10')} "
                  f"R@20={m.get('recall_at_20')} Brier={m.get('brier')} "
                  f"ECE={m.get('ece')} lead={m.get('median_lead_days')}")
    print("\nper-case PR-AUC (late fusion):")
    for cid, m in results["late_fusion"]["per_case"].items():
        print(f"  {cid:36s} n={m['n']:5d} prev={m['prevalence']:.3f} "
              f"PR-AUC={m.get('pr_auc')} R@20={m.get('recall_at_20')} "
              f"lead={m.get('median_lead_days')}")

    # ---------------- persist ----------------
    import pickle
    with (OUT / "gbt.pkl").open("wb") as f:
        pickle.dump({"model": gbt, "spec": spec, "numeric": NUM, "names": names,
                     "mu": mu, "sd": sd, "thr": thr}, f)
    torch.save({"state_dict": lstm.state_dict(), "n_seq": seq.shape[2],
                "n_static": X.shape[1]}, OUT / "lstm.pt")
    torch.save({"state_dict": tft.state_dict(), "n_seq": seq.shape[2],
                "n_static": X.shape[1]}, OUT / "tft.pt")
    (OUT / "fusion.json").write_text(json.dumps({
        "coef": stack.coef_[0].tolist(), "intercept": float(stack.intercept_[0]),
        "members": ["gbt", "lstm", "tft"], "fit_on": "val",
        "alarm_threshold_p90_val": round(thr, 6),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "feature_spec.json").write_text(json.dumps(
        {"numeric": NUM, "categorical": spec, "seq_channels":
         ["sev_norm", "mask", "favorability", "log1p_rain", "rh", "temp"]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    np.savez_compressed(OUT / "test_scores.npz",
                        p_gbt=p_gbt_te, p_lstm=p_lstm_te, p_tft=p_tft_te,
                        p_fuse=p_fuse_te, y=te_df["event"].to_numpy(),
                        tte=te_df["time_to_event"].to_numpy(),
                        case_type=te_df["case_type"].to_numpy(),
                        case_id=te_df["case_id"].to_numpy())
    print(f"\nsaved to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
