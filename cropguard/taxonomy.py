# -*- coding: utf-8 -*-
"""统一标签体系。

榴莲：把原来的两套（VN4437 实验室 5 类 / Vinh Long 田间 10 类）合并成 **一套标签、一个模型**。
合并规则（可逐条追溯，不做静默改名）：
  - colletotrichum / Leaf_Colletotrichum / anthracnose_disease → anthracnose（同属炭疽菌）
  - pink_disease（lab 10 张 + 田间 546 张）→ pink_disease
  - 田间标签去掉 "_disease" 后缀后取统一名；"stem_cracking_ gummosis" 里的空格是源数据笔误，归一到下划线
  - OOD（芒果/木薯/PlantDoc）不进入识别标签，只作拒识参考
水稻：沿用既有 12 类（含 2 个虫害），不再细分。
"""
from __future__ import annotations

import json
from typing import Dict

from . import config

# ------------------------------------------------------------------ 榴莲
# key -> (中文名, 类型, 器官提示)
DURIAN_CLASSES: Dict[str, Dict[str, str]] = {
    "healthy":                 {"zh": "健康",         "type": "healthy", "organ": "leaf"},
    "algal":                   {"zh": "藻斑病",       "type": "disease", "organ": "leaf"},
    "blight":                  {"zh": "叶枯病",       "type": "disease", "organ": "leaf"},
    "phomopsis":               {"zh": "拟茎点霉病",   "type": "disease", "organ": "leaf"},
    "allocaridara":            {"zh": "木虱",         "type": "pest",    "organ": "leaf"},
    "anthracnose":             {"zh": "炭疽病",       "type": "disease", "organ": "leaf/fruit"},
    "rhizoctonia":             {"zh": "立枯病",       "type": "disease", "organ": "leaf"},
    "leaf_rot":                {"zh": "叶腐病",       "type": "disease", "organ": "leaf"},
    "root_disease":            {"zh": "根腐病",       "type": "disease", "organ": "root"},
    "pink_disease":            {"zh": "粉红病",       "type": "disease", "organ": "branch"},
    "canker_disease":          {"zh": "溃疡病",       "type": "disease", "organ": "branch"},
    "fruit_rot":               {"zh": "果腐病",       "type": "disease", "organ": "fruit"},
    "mealybug_infestation":    {"zh": "粉蚧",         "type": "pest",    "organ": "leaf/fruit"},
    "sooty_mold":              {"zh": "煤烟病",       "type": "disease", "organ": "leaf/fruit"},
    "stem_blight":             {"zh": "茎枯病",       "type": "disease", "organ": "stem"},
    "stem_cracking_gummosis":  {"zh": "茎裂流胶病",   "type": "disease", "organ": "stem"},
    "thrips_disease":          {"zh": "蓟马",         "type": "pest",    "organ": "leaf/fruit"},
    "yellow_leaf":             {"zh": "黄叶病",       "type": "disease", "organ": "leaf"},
}

# 历史来源标签 → 统一标签（显式白名单；未命中直接报错，避免静默丢类）
DURIAN_LABEL_MAP = {
    # 冻结集（VN4437 / VN2592 / MY560）
    "algal": "algal",
    "allocaridara": "allocaridara",
    "blight": "blight",
    "healthy": "healthy",
    "phomopsis": "phomopsis",
    "colletotrichum": "anthracnose",
    "rhizoctonia": "rhizoctonia",
    "leaf_rot": "leaf_rot",
    "root_disease": "root_disease",
    "pink_disease": "pink_disease",
    # Vinh Long 田间 10 类
    "anthracnose_disease": "anthracnose",
    "canker_disease": "canker_disease",
    "fruit_rot": "fruit_rot",
    "mealybug_infestation": "mealybug_infestation",
    "sooty_mold": "sooty_mold",
    "stem_blight": "stem_blight",
    "stem_cracking_ gummosis": "stem_cracking_gummosis",
    "thrips_disease": "thrips_disease",
    "yellow_leaf": "yellow_leaf",
    # A_Durian_leaf_disease（Kaggle 风格，6 类）
    "Leaf_Healthy": "healthy",
    "Leaf_Algal": "algal",
    "Leaf_Blight": "blight",
    "Leaf_Phomopsis": "phomopsis",
    "Leaf_Rhizoctonia": "rhizoctonia",
    "Leaf_Colletotrichum": "anthracnose",
    # 其他写法
    "early_blight": "blight",
    "Algal_leave": "algal",
    "Phomopsis": "phomopsis",
    "Anthracnose": "anthracnose",
    "Pink_Disease": "pink_disease",
    "Leaf_rot": "leaf_rot",
    "root_disease ": "root_disease",
}

DURIAN_ORDER = list(DURIAN_CLASSES)


# ------------------------------------------------------------------ 水稻
def load_rice_classes() -> Dict[str, Dict[str, str]]:
    p = config.LEGACY["rice_classes"]
    if p.exists():
        raw = json.load(open(p, encoding="utf-8"))
        out = {}
        for k in raw["class_order"]:
            meta = raw["classes"][k]
            out[k] = {
                "zh": meta["zh"].split("(")[0].replace(" TODO待核", "").strip(),
                "type": "healthy" if k == "healthy" else ("pest" if meta.get("is_pest") else "disease"),
                "organ": meta.get("required_organ", "leaf"),
            }
        return out
    # 兜底（不依赖外部文件也能跑通）
    names = ["bacterial_leaf_blight", "bacterial_leaf_streak", "bacterial_panicle_blight",
             "blast", "brown_spot", "healthy", "leaf_tip_blight", "narrow_brown_spot",
             "rice_hispa", "sheath_blight", "stem_borer", "tungro"]
    return {k: {"zh": k, "type": "healthy" if k == "healthy" else "disease", "organ": "leaf"}
            for k in names}


RICE_CLASSES = load_rice_classes()
RICE_ORDER = list(RICE_CLASSES)

# ------------------------------------------------------------------ 53 类统一模型中文名
# 统一模型（models_v9/unified_v2）的完整输出空间：页面病名只从这里取，
# 不再出现 coffee rust / banana cordana 这类英文名。
CLASS_ZH: Dict[str, str] = {
    "banana_anthracnose": "香蕉炭疽病",
    "banana_chewing_damage": "香蕉咀嚼式虫害",
    "banana_cordana": "香蕉科氏叶斑病",
    "banana_fruit_scarab": "香蕉果实甲虫",
    "banana_healthy_fruit": "香蕉健康果实",
    "banana_healthy_leaf": "香蕉健康叶片",
    "banana_panama": "香蕉巴拿马病",
    "banana_pestalotiopsis": "香蕉拟盘多毛孢叶斑病",
    "banana_sigatoka": "香蕉尾孢叶斑病",
    "banana_skipper": "香蕉弄蝶",
    "banana_split_peel": "香蕉裂果",
    "coffee_cercospora": "咖啡尾孢叶斑病",
    "coffee_healthy": "咖啡健康",
    "coffee_leaf_miner": "咖啡潜叶蛾",
    "coffee_mixed_stress": "咖啡混合胁迫",
    "coffee_phoma": "咖啡茎点霉病",
    "coffee_red_spider_mite": "咖啡红蜘蛛",
    "coffee_rust": "咖啡锈病",
    "coffee_weevil": "咖啡象甲",
    "durian_algal": "榴莲藻斑病",
    "durian_allocaridara_mite": "榴莲木虱",
    "durian_blight": "榴莲疫病",
    "durian_colletotrichum": "榴莲炭疽病",
    "durian_healthy": "榴莲健康",
    "durian_leaf_hopper_damage": "榴莲叶蝉危害",
    "durian_leaf_rot": "榴莲叶腐病",
    "durian_phomopsis": "榴莲拟茎点霉叶斑病",
    "durian_phomopsis_complex": "榴莲叶腐/拟茎点霉复合症",
    "durian_pink_disease": "榴莲粉红病",
    "durian_psyllid": "榴莲木虱",
    "durian_psyllid_damage": "榴莲木虱危害",
    "durian_rhizoctonia": "榴莲立枯丝核病",
    "durian_root_disease": "榴莲根腐病",
    "rbb_female": "稻黑蝽（雌）",
    "rbb_male": "稻黑蝽（雄）",
    "rice_bacterial_leaf_blight": "水稻白叶枯病",
    "rice_bacterial_leaf_streak": "水稻细菌性条斑病",
    "rice_bacterial_panicle_blight": "水稻细菌性穗枯病",
    "rice_blast": "稻瘟病",
    "rice_bph": "褐飞虱",
    "rice_brown_spot": "水稻褐斑病",
    "rice_green_leafhopper": "绿叶蝉",
    "rice_healthy": "水稻健康",
    "rice_hispa": "稻铁甲虫",
    "rice_leaf_folder": "稻纵卷叶螟",
    "rice_leaf_tip_blight": "水稻叶尖枯病",
    "rice_narrow_brown_spot": "水稻窄褐斑病",
    "rice_rice_bug": "稻蝽",
    "rice_sheath_blight": "水稻纹枯病",
    "rice_stem_borer": "二化螟",
    "rice_tungro": "水稻东格鲁病",
    "rice_whorl_maggot": "稻秆蝇",
    "wsb_female": "白螟（雌）",
    "wsb_male": "白螟（雄）",
}


def classes_for(crop: str) -> Dict[str, Dict[str, str]]:
    return {"durian": DURIAN_CLASSES, "rice": RICE_CLASSES}.get(crop, {})


def order_for(crop: str):
    return {"durian": DURIAN_ORDER, "rice": RICE_ORDER}.get(crop, [])


def map_label(crop: str, raw: str) -> str:
    """来源标签 → 统一标签；榴莲走白名单，水稻本身就是统一标签。"""
    raw = (raw or "").strip()
    if crop == "durian":
        key = DURIAN_LABEL_MAP.get(raw)
        if key is None:
            raise KeyError(f"未登记的榴莲标签: {raw!r}")
        return key
    if raw not in RICE_CLASSES:
        raise KeyError(f"未登记的水稻标签: {raw!r}")
    return raw


def label_zh(crop: str, key: str) -> str:
    """病名中文：先查 53 类统一表（含作物前缀的完整类名），再查作物内部短名，最后原样返回。"""
    k = str(key or "")
    if k in CLASS_ZH:
        return CLASS_ZH[k]
    if crop and f"{crop}_{k}" in CLASS_ZH:
        return CLASS_ZH[f"{crop}_{k}"]
    return classes_for(crop).get(key, {}).get("zh", key)
