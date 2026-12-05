# -*- coding: utf-8 -*-
"""专业文献检索：OpenAlex 主源 + Crossref 备源。

只做检索与原文链接回传，不把题录自动当成当地结论。网络失败时抛
`LiteratureUnavailable`，由分析编排层降级为“文献未检索”，不伪造证据。
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

OPENALEX = "https://api.openalex.org/works"
CROSSREF = "https://api.crossref.org/works"


class LiteratureUnavailable(RuntimeError):
    pass


def _opener():
    proxy = (os.environ.get("CG_LITERATURE_PROXY") or "").strip()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": "CropGuard/1.0 (mailto:research@example.org)"})
    with _opener().open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _query(crop: str | None, disease: str | None) -> str:
    crop = (crop or "").replace("_", " ").strip()
    disease = (disease or "").strip()
    if crop and disease.startswith(crop + "_"):
        disease = disease[len(crop) + 1:]
    disease = disease.replace("_", " ").strip()
    return " ".join(p for p in (crop, disease) if p) or "crop disease"


def _authors(names: list[str]) -> str:
    names = [n for n in names if n]
    if not names:
        return ""
    return ", ".join(names[:4]) + (" et al." if len(names) > 4 else "")


def _openalex(crop: str | None, disease: str | None, limit: int, timeout: float) -> list[dict]:
    params = urllib.parse.urlencode({
        "search": _query(crop, disease),
        "per-page": max(1, min(int(limit), 10)),
        "select": ("id,doi,title,publication_year,authorships,primary_location,"
                   "cited_by_count,type"),
    })
    data = _get_json(f"{OPENALEX}?{params}", timeout)
    out: list[dict] = []
    for item in data.get("results") or []:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        doi = (item.get("doi") or "").replace("https://doi.org/", "").strip()
        loc = item.get("primary_location") or {}
        journal = ((loc.get("source") or {}).get("display_name") or "").strip()
        names = [((a.get("author") or {}).get("display_name") or "")
                 for a in (item.get("authorships") or [])]
        out.append({
            "title": title,
            "authors": _authors(names),
            "journal": journal,
            "year": item.get("publication_year") or "",
            "doi": doi,
            "url": (f"https://doi.org/{doi}" if doi else (item.get("id") or "")),
            "abstract": "",
            "source": "OpenAlex",
            "cited_by": item.get("cited_by_count"),
            "type": item.get("type") or "",
        })
    return out


def _crossref(crop: str | None, disease: str | None, limit: int, timeout: float) -> list[dict]:
    params = urllib.parse.urlencode({
        "query.bibliographic": _query(crop, disease),
        "rows": max(1, min(int(limit), 10)),
        "select": "title,author,container-title,issued,DOI,URL",
    })
    data = _get_json(f"{CROSSREF}?{params}", timeout)
    out: list[dict] = []
    for item in ((data.get("message") or {}).get("items") or []):
        title = " ".join(item.get("title") or []).strip()
        if not title:
            continue
        names = []
        for a in item.get("author") or []:
            name = " ".join(x for x in (a.get("given"), a.get("family")) if x)
            if name:
                names.append(name)
        doi = (item.get("DOI") or "").strip()
        year = ""
        try:
            year = (item.get("issued") or {}).get("date-parts", [[None]])[0][0] or ""
        except Exception:  # noqa: BLE001
            year = ""
        out.append({
            "title": title,
            "authors": _authors(names),
            "journal": " ".join(item.get("container-title") or []).strip(),
            "year": year,
            "doi": doi,
            "url": item.get("URL") or (f"https://doi.org/{doi}" if doi else ""),
            "abstract": "",
            "source": "Crossref",
            "cited_by": None,
            "type": "",
        })
    return out


def search(crop: str | None, disease: str | None, limit: int = 5,
           timeout: float = 12.0) -> list[dict]:
    errors = []
    for fn in (_openalex, _crossref):
        try:
            rows = fn(crop, disease, limit, timeout)
            if rows:
                return rows
        except Exception as e:  # noqa: BLE001
            errors.append(f"{fn.__name__}:{type(e).__name__}")
    if errors and len(errors) == 2:
        raise LiteratureUnavailable(";".join(errors))
    return []
