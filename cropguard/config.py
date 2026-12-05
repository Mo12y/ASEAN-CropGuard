# -*- coding: utf-8 -*-
"""集中配置：路径、区域坐标、目标规模。

只放"会变的事实"，不放算法阈值（阈值留在各自模块顶部，便于单文件读懂）。
"""
from __future__ import annotations

import os
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent                      # ASEAN-CropGuard/
DATA = Path(os.environ.get("CG_DATA", ROOT / "data_v2"))
MODELS = Path(os.environ.get("CG_MODELS", ROOT / "models_v2"))
REPORTS = Path(os.environ.get("CG_REPORTS", ROOT / "reports_v2"))

# 目标图像规模（Prompt：补到 5 万）
TARGET_IMAGES = 50_000

# 预警区域：东盟主产区（真实坐标，省级/府级）
REGIONS = {
    # 默认地点（2026-12-03）：用户不选地点时按河内出气象与预测，页面只标一次“河内（默认）”
    "ha_noi_vn":      {"name": "越南·河内",     "name_en": "Ha Noi, Viet Nam",         "lat": 21.03, "lng": 105.85, "country": "VN", "crops": ["rice"]},
    "long_an_vn":     {"name": "越南·隆安",     "name_en": "Long An, Viet Nam",        "lat": 10.53, "lng": 106.41, "country": "VN", "crops": ["rice", "durian"]},
    "can_tho_vn":     {"name": "越南·芹苴",     "name_en": "Can Tho, Viet Nam",        "lat": 10.03, "lng": 105.78, "country": "VN", "crops": ["rice", "durian"]},
    "thai_binh_vn":   {"name": "越南·太平",     "name_en": "Thai Binh, Viet Nam",      "lat": 20.45, "lng": 106.33, "country": "VN", "crops": ["rice"]},
    "suphan_buri_th": {"name": "泰国·素攀武里", "name_en": "Suphan Buri, Thailand",    "lat": 14.47, "lng": 100.12, "country": "TH", "crops": ["rice"]},
    "chanthaburi_th": {"name": "泰国·尖竹汶",   "name_en": "Chanthaburi, Thailand",    "lat": 12.61, "lng": 102.10, "country": "TH", "crops": ["durian"]},
    "nakhon_si_thammarat_th": {"name": "泰国·那空是贪玛叻", "name_en": "Nakhon Si Thammarat, Thailand", "lat": 8.43, "lng": 99.96, "country": "TH", "crops": ["rice"]},
    "nueva_ecija_ph": {"name": "菲律宾·新怡诗夏", "name_en": "Nueva Ecija, Philippines", "lat": 15.58, "lng": 120.97, "country": "PH", "crops": ["rice"]},
    "davao_ph":       {"name": "菲律宾·达沃",   "name_en": "Davao, Philippines",       "lat": 7.19,  "lng": 125.46, "country": "PH", "crops": ["durian"]},
    "kedah_my":       {"name": "马来西亚·吉打", "name_en": "Kedah, Malaysia",          "lat": 6.12,  "lng": 100.37, "country": "MY", "crops": ["rice", "durian"]},
    "sabah_my":       {"name": "马来西亚·沙巴", "name_en": "Sabah, Malaysia",          "lat": 5.98,  "lng": 116.07, "country": "MY", "crops": ["durian"]},
    "west_java_id":   {"name": "印度尼西亚·西爪哇", "name_en": "West Java, Indonesia", "lat": -6.90, "lng": 107.60, "country": "ID", "crops": ["rice"]},
    "battambang_kh":  {"name": "柬埔寨·马德望", "name_en": "Battambang, Cambodia",     "lat": 13.10, "lng": 103.20, "country": "KH", "crops": ["rice", "cassava"]},
    # --- 2026-11-26 补：咖啡与香蕉主产区（13.1，按 FAO 主产国排序） ---
    "dak_lak_vn":     {"name": "越南·得农",     "name_en": "Dak Lak, Viet Nam",        "lat": 12.67, "lng": 108.05, "country": "VN", "crops": ["coffee"]},
    "lam_dong_vn":    {"name": "越南·林同",     "name_en": "Lam Dong, Viet Nam",       "lat": 11.94, "lng": 108.44, "country": "VN", "crops": ["coffee"]},
    "dong_nai_vn":    {"name": "越南·同奈",     "name_en": "Dong Nai, Viet Nam",       "lat": 10.95, "lng": 106.82, "country": "VN", "crops": ["banana"]},
    "lampung_id":     {"name": "印度尼西亚·楠榜", "name_en": "Lampung, Indonesia",     "lat": -5.45, "lng": 105.27, "country": "ID", "crops": ["coffee", "banana"]},
    "benguet_ph":     {"name": "菲律宾·本格特", "name_en": "Benguet, Philippines",     "lat": 16.40, "lng": 120.60, "country": "PH", "crops": ["coffee"]},
    "johor_my":       {"name": "马来西亚·柔佛", "name_en": "Johor, Malaysia",          "lat": 1.49,  "lng": 103.76, "country": "MY", "crops": ["banana"]},
}

# 行政区划第二层：省/州 → 县/乡镇。农户默认看自己县/乡镇的地块与本地预警。
# 坐标取县级行政中心近似值，只用于地图定位，不用于任何模型输入。
COUNTIES = {
    "long_an_vn": [
        {"key": "tan_an", "name": "新安县", "name_en": "Tan An", "lat": 10.53, "lng": 106.41},
        {"key": "ben_luc", "name": "边沥县", "name_en": "Ben Luc", "lat": 10.63, "lng": 106.43},
        {"key": "thu_thua", "name": "守承县", "name_en": "Thu Thua", "lat": 10.47, "lng": 106.31},
    ],
    "can_tho_vn": [
        {"key": "vinh_long", "name": "永隆县", "name_en": "Vinh Long", "lat": 10.25, "lng": 105.97},
        {"key": "co_do", "name": "丐𡋾县", "name_en": "Co Do", "lat": 10.10, "lng": 105.60},
        {"key": "thot_not", "name": "丰田县", "name_en": "Thot Not", "lat": 10.10, "lng": 105.62},
    ],
    "thai_binh_vn": [
        {"key": "quynh_phu", "name": "琼附县", "name_en": "Quynh Phu", "lat": 20.55, "lng": 106.35},
        {"key": "tien_hai", "name": "前海县", "name_en": "Tien Hai", "lat": 20.36, "lng": 106.55},
        {"key": "kien_xuong", "name": "建昌县", "name_en": "Kien Xuong", "lat": 20.42, "lng": 106.45},
    ],
    "suphan_buri_th": [
        {"key": "muang_suphan", "name": "素攀府治县", "name_en": "Muang Suphan Buri", "lat": 14.47, "lng": 100.12},
        {"key": "si_prachan", "name": "西巴占县", "name_en": "Si Prachan", "lat": 14.62, "lng": 100.10},
        {"key": "doem_bang", "name": "能邦县", "name_en": "Doem Bang", "lat": 14.85, "lng": 100.05},
    ],
    "chanthaburi_th": [
        {"key": "muang_chan", "name": "尖竹汶府治县", "name_en": "Muang Chanthaburi", "lat": 12.61, "lng": 102.10},
        {"key": "tha_mai", "name": "他迈县", "name_en": "Tha Mai", "lat": 12.62, "lng": 102.02},
        {"key": "khlung", "name": "卡隆县", "name_en": "Khlung", "lat": 12.45, "lng": 102.22},
    ],
    "nakhon_si_thammarat_th": [
        {"key": "muang_nst", "name": "洛坤府治县", "name_en": "Muang Nakhon Si Thammarat", "lat": 8.43, "lng": 99.96},
        {"key": "thung_song", "name": "童宋县", "name_en": "Thung Song", "lat": 8.16, "lng": 99.68},
        {"key": "hua_sai", "name": "华赛县", "name_en": "Hua Sai", "lat": 8.03, "lng": 100.27},
    ],
    "nueva_ecija_ph": [
        {"key": "cabanatuan", "name": "卡巴那端市", "name_en": "Cabanatuan", "lat": 15.49, "lng": 120.97},
        {"key": "munoz", "name": "穆尼奥斯", "name_en": "Munoz", "lat": 15.71, "lng": 120.90},
        {"key": "san_jose", "name": "圣何塞", "name_en": "San Jose", "lat": 15.79, "lng": 120.99},
    ],
    "davao_ph": [
        {"key": "calinan", "name": "卡利南", "name_en": "Calinan", "lat": 7.19, "lng": 125.46},
        {"key": "toril", "name": "托里尔", "name_en": "Toril", "lat": 7.02, "lng": 125.50},
        {"key": "marilog", "name": "马里洛格", "name_en": "Marilog", "lat": 7.42, "lng": 125.34},
    ],
    "kedah_my": [
        {"key": "alor_setar", "name": "亚罗士打", "name_en": "Alor Setar", "lat": 6.12, "lng": 100.37},
        {"key": "kubang_pasu", "name": "古邦巴素", "name_en": "Kubang Pasu", "lat": 6.27, "lng": 100.42},
        {"key": "pendang", "name": "本同", "name_en": "Pendang", "lat": 5.99, "lng": 100.48},
    ],
    "sabah_my": [
        {"key": "kota_kinabalu", "name": "亚庇", "name_en": "Kota Kinabalu", "lat": 5.98, "lng": 116.07},
        {"key": "ranau", "name": "兰瑙", "name_en": "Ranau", "lat": 5.95, "lng": 116.66},
        {"key": "tenom", "name": "丹南", "name_en": "Tenom", "lat": 5.13, "lng": 115.95},
    ],
    "west_java_id": [
        {"key": "subang", "name": "苏邦", "name_en": "Subang", "lat": -6.57, "lng": 107.75},
        {"key": "karawang", "name": "加拉横", "name_en": "Karawang", "lat": -6.30, "lng": 107.30},
        {"key": "cianjur", "name": "展玉", "name_en": "Cianjur", "lat": -6.82, "lng": 107.14},
    ],
    "battambang_kh": [
        {"key": "muang_battambang", "name": "马德望市", "name_en": "Battambang", "lat": 13.10, "lng": 103.20},
        {"key": "mongkol_borei", "name": "孟哥波里", "name_en": "Mongkol Borei", "lat": 13.54, "lng": 102.99},
        {"key": "sampeou_loun", "name": "三坡龙", "name_en": "Sampeou Loun", "lat": 13.35, "lng": 103.02},
    ],
}

# 观测流（现成的历史发生记录：6 区域 × ~120 天，含真实气象时段）
OBSERVATIONS_CSV = ROOT / "data" / "warning" / "observations.csv"

# 旧系统里已有的榴莲/水稻清单（v2 只读，不改写）
LEGACY = {
    "frozen_manifest": ROOT / "data" / "p4" / "HDFS_MANIFEST.csv",
    "field_manifest": ROOT / "data" / "field" / "manifest.csv",
    "field_images": ROOT / "data" / "field" / "images",
    "rice_manifest": ROOT / "data" / "rice" / "rice_multisource_manifest.csv",
    "aleaf_dir": (ROOT.parent / "thesis_materials" / "research" / "data_probes" /
                  "data_expansion" / "candidates" / "durian_aleaf_vn" / "A_Durian_leaf_disease"),
    "dragonfruit_dir": ROOT / "data" / "external" / "samples" / "dragonfruit",
    "rice_classes": ROOT / "data" / "rice" / "rice_classes.json",
}

# 旧路径前缀（重组前）→ 现路径，用于修正历史清单里的绝对路径
PATH_REBASE = [
    ("D:\\DSH\\thesis\\agri_system", str(ROOT)),
    ("D:/DSH/thesis/agri_system", str(ROOT)),
]
