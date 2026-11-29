# -*- coding: utf-8 -*-
"""Генерирует site/data.js из db.py."""
import io
import json
import os

import db

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "site")
os.makedirs(SITE, exist_ok=True)


def _presets():
    """Готовые сборки под бюджет (считаются presets.py)."""
    path = os.path.join(HERE, "presets.json")
    if not os.path.exists(path):
        return []
    with io.open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for p in data:
        b = p.get("build")
        if not b:
            continue
        out.append({
            "budget": p["budget"],
            "platform": b["platform"], "cpu": b["cpu"], "mb": b["mb"], "ram": b["ram"],
            "sticks": b["sticks"], "gpu": b["gpu"], "count": b["count"],
            "psu": b["psu"], "case": b["case"], "ssd": b["ssd"],
            "cooler": b["cooler"], "fan": b["fan"],
            "price": b["price"], "vram": b["vram"], "ramGb": b["ram_gb"],
            "decode": round(b["target_decode"], 1), "target": b["target"],
            "over": bool(b.get("over_budget")),
        })
    return out


def gpu(g):
    av = db.avito_price(g[0], g[8])
    st = db.avito_stats(g[0]) or {}
    return {
        "name": g[0], "vram": g[1], "bw": g[2], "tdp": g[3], "len": g[4], "slots": g[5],
        "comp": g[6], "shop": g[7], "avito": av, "note": g[9], "vendor": g[10],
        "arch": db.gpu_arch(g[0]), "kStrata": db.strata_factor(g[0]),
        "price": av if av else g[7],
        "avitoN": st.get("ads_clean") or 0,
        "avitoMin": st.get("min"), "avitoMax": st.get("max"),
        "avitoUrl": db.avito_url(g[0]),
    }


def pstat(name):
    st = db.avito_stats(name) or {}
    return st.get("ads_clean") or 0


def amin(name):
    """Самое дешёвое живое объявление (или None)."""
    st = db.avito_stats(name) or {}
    return st.get("min")


data = {
    "gpus": [gpu(g) for g in db.GPU_ROWS],
    "platforms": [
        {
            "name": p["name"],
            "title": p["title"],
            "basaltK": db.basalt_cpu_factor(p["name"]),
            "channels": db.platform_meta(p["name"]).get("channels", 0),
            "ddr": db.platform_meta(p["name"]).get("ddr", "?"),
            "pcieGen": db.platform_meta(p["name"]).get("pcieGen", "?"),
            "pcieLanes": db.platform_meta(p["name"]).get("pcieLanes", 0),
            "basaltFast": db.platform_meta(p["name"]).get("basaltFast", False),
            "cpus": [
                {"name": c[0], "cores": c[1], "ch": c[2], "bw": c[3], "tdp": c[4], "price": db.avito_price(c[0], c[5]), "src": c[6], "platform": p["name"], "avitoUrl": db.avito_url(c[0]), "avitoN": pstat(c[0]), "min": amin(c[0])}
                for c in p["cpus"]
            ],
            "mbs": [
                {"name": m[0], "ram": m[1], "ramSlots": m[2], "slots": m[3], "price": db.avito_price(m[0], m[4]), "src": m[5], "platform": p["name"], "avitoUrl": db.avito_url(m[0]), "avitoN": pstat(m[0]), "min": amin(m[0])}
                for m in p["mbs"]
            ],
            "rams": [
                {"name": r[0], "type": r[1], "mods": r[2], "gb": r[3], "price": db.avito_price(r[0], r[4]), "src": r[5], "platform": p["name"], "avitoUrl": db.avito_url(r[0]), "avitoN": pstat(r[0]), "min": amin(r[0])}
                for r in p["rams"]
            ],
        }
        for p in db.PLATFORMS
    ],
    "psus": [{"name": p[0], "w": p[1], "price": db.avito_price(p[0], p[2]), "src": p[3], "avitoUrl": db.avito_url(p[0]), "avitoN": pstat(p[0]), "min": amin(p[0])} for p in db.PSUS],
    "ssds": [{"name": s[0], "gb": s[1], "gbs": s[2], "price": s[3], "src": s[4], "avitoUrl": db.avito_url(s[0]), "avitoN": pstat(s[0]), "min": amin(s[0])} for s in db.SSDS],
    "ssdDefault": db.SSD_DEFAULT,
    "coolers": [{"name": c[0], "kind": c[1], "sockets": [x.strip() for x in (c[2] or "").split(",") if x.strip()],
                 "tdp": c[3], "height": c[4], "price": db.avito_price(c[0], c[5]), "src": c[6],
                 "avitoUrl": db.avito_url(c[0]), "avitoN": pstat(c[0]), "min": amin(c[0])} for c in db.COOLERS],
    "coolerDefault": db.COOLER_DEFAULT,
    "fanDefault": db.FAN_DEFAULT,
    "presets": _presets(),
    "cases": [{"name": c[0], "len": c[1], "slots": c[2], "price": db.avito_price(c[0], c[3]), "src": c[4], "avitoUrl": db.avito_url(c[0]), "avitoN": pstat(c[0]), "min": amin(c[0]), "dims": list(db.CASE_DIMS.get(c[0]) or [])} for c in db.CASES],
    "ctxOptions": [{"tokens": t, "label": l} for t, l in db.CONTEXTS],
    "ctxDefault": db.CTX_DEFAULT,
    "models": [
        {
            "name": m[0], "engine": m[1], "size": m[2], "active": m[3], "bpt": m[4], "dense": m[5],
            "aVram": m[6], "aBw": m[7], "aRam": m[8], "aComp": m[9], "aDec": m[10], "aPP": m[11],
            "exp": m[12], "src": m[13], "kvRate": db.kv_rate(m[0]),
        }
        for m in db.MODELS
    ],
}

payload = json.dumps(data, ensure_ascii=False, indent=1)
with io.open(os.path.join(SITE, "data.js"), "w", encoding="utf-8") as f:
    f.write("/* Сгенерировано build_site.py из db.py — не править вручную */\n")
    f.write("const DB = " + payload + ";\n")
    f.write("if (typeof window !== 'undefined') { window.DB = DB; }\n")
    f.write("if (typeof module !== 'undefined') { module.exports = DB; }\n")

# версия в ссылке на data.js: новый index.html всегда тянет свежие данные, а не старый кэш
import hashlib  # noqa: E402
import re  # noqa: E402

ver = hashlib.md5(payload.encode("utf-8")).hexdigest()[:8]
export_path = os.path.join(SITE, "export.js")
export_ver = hashlib.md5(io.open(export_path, encoding="utf-8").read().encode("utf-8")).hexdigest()[:8] if os.path.exists(export_path) else ver
calc_path = os.path.join(SITE, "calc.js")
calc_ver = hashlib.md5(io.open(calc_path, encoding="utf-8").read().encode("utf-8")).hexdigest()[:8] if os.path.exists(calc_path) else ver
css_path = os.path.join(SITE, "styles.css")
css_ver = hashlib.md5(io.open(css_path, encoding="utf-8").read().encode("utf-8")).hexdigest()[:8] if os.path.exists(css_path) else ver
index_path = os.path.join(SITE, "index.html")
html = io.open(index_path, encoding="utf-8").read()
html = re.sub(r'data\.js(\?v=[0-9a-f]+)?', "data.js?v=" + ver, html)
html = re.sub(r'export\.js(\?v=[0-9a-f]+)?', "export.js?v=" + export_ver, html)
html = re.sub(r'calc\.js(\?v=[0-9a-f]+)?', "calc.js?v=" + calc_ver, html)
html = re.sub(r'styles\.css(\?v=[0-9a-f]+)?', "styles.css?v=" + css_ver, html)
io.open(index_path, "w", encoding="utf-8").write(html)

print("data.js written:", len(payload), "bytes; версия", ver, ";",
      len(data["gpus"]), "GPU,", len(data["platforms"]), "platforms")
