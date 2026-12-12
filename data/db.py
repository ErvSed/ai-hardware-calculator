# -*- coding: utf-8 -*-
"""Единая база данных железа для калькулятора (Excel + сайт)."""
import json
import os
import urllib.parse

AVITO_CITY = "rossiya"
HERE = os.path.dirname(os.path.abspath(__file__))

# запросы, где Авито смешивает комплекты разной ёмкости — доверять нельзя
AVITO_BLOCK = {
    "2×48 ГБ DDR5-6000": "неоднозначный запрос: в заголовках разная ёмкость комплектов",
    "2×32 ГБ DDR5-6000": "неоднозначный запрос: в заголовках разная ёмкость комплектов",
    "Gigabyte MZ31-AR0": "поиск находит не плату, а другие товары",
    "Интегрированная плата mini-PC": "в составе устройства: поиск отдаёт аксессуары и корпуса",
    "Встроенный БП мини-ПК (400 Вт)": "в составе устройства — цена входит в мини-ПК",
    "Корпус мини-ПК (в составе)": "в составе устройства — цена входит в мини-ПК",
    "Без накопителя (свой)": "это не товар, а вариант «без SSD»",
    "Supermicro X12SPI-TF": "поиск отдаёт похожие платы; проверено вручную — 134 300 ₽ (единственное объявление)",
    "Supermicro X12SPL-F": "медиана смешивает новые и OEM; проверено вручную — от 63 000 ₽",
    "Intel Xeon Silver 4310": "медиана смешивает новые и б/у; проверено — от 32 761 ₽",
    "Intel Xeon Gold 6338": "поиск отдаёт серверы целиком; проверено — б/у 80 000 ₽",
    "32 ГБ DDR4-3200 ECC RDIMM (модуль)": "поиск смешивает модули, комплекты и серверы; проверено 10–12 тыс. ₽",
    "16 ГБ DDR4-3200 ECC RDIMM (модуль)": "поиск смешивает модули и комплекты; проверено ~5,5 тыс. ₽",
}

# реальные цены, собранные avito_harvest.js (Opera + CDP)
def _load_prices(name):
    path = os.path.join(HERE, name)
    out = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                for k, v in json.load(f).items():
                    if isinstance(v, dict) and v.get("median"):
                        out[k] = v
        except Exception:
            pass
    return out


_AVITO = _load_prices("avito_prices.json")
# прошлый срез: если в новом проходе мало объявлений — берём цену оттуда
_AVITO_PREV = _load_prices("avito_prices_prev.json")


# Basalt считает экспертов на CPU. Быстрый путь — AVX-512 c VBMI2 или AVX-VNNI
# (Ice Lake+, Sapphire Rapids+, Zen4+, Intel 12-е поколение и новее). Без них
# движок падает на AVX2 и упирается в CPU, а не в память: замер на Xeon Gold 6252
# (AVX2, 2,1 ГГц, PCIe 3.0) + RTX 5070 Ti дал 73 tok/s прозы и 148 структурой
# против 1960/58 у Strata (lcz.me/topic/2892). Отсюда поправка по платформам.
BASALT_CPU_FACTOR = {
    "SP3": 0.50,      # Zen2/Zen3: AVX2 без VNNI, 2,0-3,0 ГГц
    "AM4": 0.62,      # Zen3: AVX2 без VNNI, но 4,5-4,9 ГГц
    "LGA3647": 0.38,  # Skylake-SP: AVX-512 без VBMI2 и без VNNI, 2,1-2,5 ГГц
    "LGA2066": 0.45,  # Skylake-X / Cascade Lake-X: AVX-512, у W-22xx есть VNNI, но нет VBMI2
    "LGA2011-3": 0.40,  # Haswell/Broadwell-EP: только AVX2
    "LGA1200": 1.0,   # Rocket Lake: AVX-512 VBMI2 — быстрый путь
    "LGA4189": 1.0,   # Ice Lake-SP: AVX-512 VBMI2 — быстрый путь
    "LGA1700": 1.0,   # Alder/Raptor Lake: AVX-VNNI — быстрый путь
}


def basalt_cpu_factor(platform_name):
    """Поправка на CPU-ядро Basalt (1.0 — быстрый путь AVX-512/VNNI)."""
    return BASALT_CPU_FACTOR.get(platform_name, 1.0)


# допустимый коридор «медиана / прежняя оценка» по типам желез��
AVITO_BANDS = {
    "gpu": (0.4, 2.5),
    "psu": (0.4, 2.5),
    "case": (0.4, 2.5),
    "cooler": (0.3, 3.0),
    "ssd": (0.5, 2.0),
}
AVITO_BAND_DEFAULT = (0.1, 4.0)


def avito_band(kind):
    return AVITO_BANDS.get(kind, AVITO_BAND_DEFAULT)


def _plausible(name, v):
    """Проходит ли срез по количеству объявлений и коридору цены."""
    if not v or not v.get("median"):
        return False
    if (v.get("ads_clean") or 0) < 5:
        return False
    est = v.get("estimate") or 0
    if est:
        lo, hi = avito_band(v.get("kind"))
        r = float(v["median"]) / est
        if r < lo or r > hi:
            return False
    return True


def avito_stats(name):
    """Данные Авито, если им можно доверять (иначе None).

    Порядок: свежий срез → прошлый срез (если свежий пуст/подозрителен) → None.
    Отсекаем: меньше 5 живых объявлений и медиану, которая расходится
    с прежней оценкой сильнее допустимого. Комплекты памяти («×» в названии)
    не берём: поиск отдаёт отдельные модули вместо наборов.
    """
    if name in AVITO_BLOCK or "×" in name and "ГБ" in name:
        return None
    v = _AVITO.get(name)
    if _plausible(name, v):
        return v
    p = _AVITO_PREV.get(name)
    if _plausible(name, p):
        p = dict(p)
        p["_prev"] = True
        return p
    return None


def avito_prev_note(name):
    st = avito_stats(name) or {}
    return " (прошлый срез)" if st.get("_prev") else ""


def avito_reject_reason(name):
    """Почему данные Авито не использованы (для листа «Авито»)."""
    if name in AVITO_BLOCK:
        return AVITO_BLOCK[name]
    if "×" in name and "ГБ" in name:
        return "поиск отдаёт отдельные модули, а не комплект — берём цену магазина"
    v = _AVITO.get(name)
    if not v or not v.get("median"):
        return "нет данных"
    n = v.get("ads_clean") or 0
    if n < 5:
        return "мало объявлений (%d)" % n
    est = v.get("estimate") or 0
    if est:
        r = float(v["median"]) / est
        lo, hi = avito_band(v.get("kind"))
        if r < lo or r > hi:
            return "выброс (%.2f× от оценки)" % r
    return ""


def avito_price(name, estimate):
    """Медиана реальных объявлений Авито, иначе — прежняя оценка."""
    v = avito_stats(name)
    return v["median"] if v else estimate


def avito_note(name):
    v = avito_stats(name)
    if not v:
        return ""
    return "Авито: %d объявл., медиана %s ₽ (%s–%s)" % (
        v.get("ads_clean") or 0, "{:,}".format(v["median"]).replace(",", " "),
        "{:,}".format(v["min"]).replace(",", " ") if v.get("min") else "?",
        "{:,}".format(v["max"]).replace(",", " ") if v.get("max") else "?")


def avito_query(name):
    """Поисковый запрос по конкретной модели (без города)."""
    return (name.replace(" (мод)", "").replace(" ГБ", "GB")
            .replace("×", "x").replace("ё", "е").strip())


def avito_url(name):
    """Ссылка на поиск Авито (СПб) по конкретной модели."""
    return "https://www.avito.ru/%s?q=%s" % (AVITO_CITY, urllib.parse.quote(avito_query(name)))


# архитектура GPU: нужна для Basalt (только Blackwell, sm_120)
GPU_ARCH = {
    "RTX 2080 Ti 22 ГБ (мод)": "Turing", "RTX 3060 12 ГБ": "Ampere", "RTX 3070 8 ГБ": "Ampere",
    "RTX 3080 10 ГБ": "Ampere", "RTX 3080 Ti 12 ГБ": "Ampere", "RTX 3090 24 ГБ": "Ampere",
    "RTX 3090 Ti 24 ГБ": "Ampere", "RTX 4060 Ti 16 ГБ": "Ada", "RTX 4070 12 ГБ": "Ada",
    "RTX 4070 Ti Super 16 ГБ": "Ada", "RTX 4080 Super 16 ГБ": "Ada", "RTX 4090 24 ГБ": "Ada",
    "RTX 5070 Ti 16 ГБ": "Blackwell", "RTX 5060 Ti 16 ГБ": "Blackwell",
    "RTX 5080 16 ГБ": "Blackwell", "RTX 5090 32 ГБ": "Blackwell",
    "RTX A4000 16 ГБ": "Ampere", "RTX A4500 20 ГБ": "Ampere", "RTX A5000 24 ГБ": "Ampere",
    "RTX A6000 48 ГБ": "Ampere", "RTX 6000 Ada 48 ГБ": "Ada", "RTX 5880 Ada 45 ГБ": "Ada",
    "RTX PRO 6000 Blackwell 96 ГБ": "Blackwell", "Radeon AI PRO R9700 32 ГБ": "RDNA4",
    "Radeon RX 7900 XTX 24 ГБ": "RDNA3", "Radeon RX 7900 XT 20 ГБ": "RDNA3",
    "Radeon Instinct MI50 32 ГБ": "Vega", "Radeon Instinct MI50 16 ГБ": "Vega",
    "Radeon 8060S (Strix Halo, 96 ГБ)": "RDNA3.5", "Radeon 8065S (Gorgon Halo, 160 ГБ)": "RDNA3.5",
    "Radeon RX 9070 XT 16 ГБ": "RDNA4", "Arc A770 16 ГБ": "Alchemist", "Arc B580 12 ГБ": "Battlemage",
    "Tesla V100 32 ГБ": "Volta", "Tesla P100 16 ГБ": "Pascal", "Tesla P40 24 ГБ": "Pascal",
    "Tesla T4 16 ГБ": "Turing",
}


def gpu_arch(name):
    return GPU_ARCH.get(name, "?")


# поправка на архитектуру для Strata: ядра движка по-разному упираются в полосу
# (Turing без FP8/FP4 и медленнее на байт; Blackwell наоборот). Калибровка:
# R9700 → 5090 даёт 109,7 ток/с (PR #1617), 2×2080 Ti ≈ 55 (PR #2665).
STRATA_FACTOR = {
    "Turing": 0.58, "Ampere": 0.88, "Ada": 1.0, "Blackwell": 1.15,
    "RDNA4": 1.0, "RDNA3.5": 0.9, "RDNA3": 0.95, "Vega": 0.45, "Pascal": 0.35, "Volta": 0.6,
    "Alchemist": 0.5, "Battlemage": 0.6,
}


def strata_factor(name):
    return STRATA_FACTOR.get(gpu_arch(name), 1.0)


# шина PCIe по платформам: поколение и число линий (ориентир по спецификациям чипсета/CPU)
PLATFORM_PCIE = {
    "SP3": ("4.0", 128),
    "AM5": ("5.0", 24),
    "LGA1851": ("5.0", 20),
    "LGA1700": ("5.0", 20),
    "LGA4677": ("5.0", 80),
    "SP5": ("5.0", 128),
    "LGA4710": ("5.0", 80),
    "SP6": ("5.0", 96),
    "HALO": ("5.0", 16),
    "LGA4189": ("4.0", 64),
    "LGA3647": ("3.0", 48),
    "TR5": ("5.0", 80),
    "AM4": ("4.0", 24),
    "LGA1200": ("4.0", 20),
    "LGA2066": ("3.0", 48),
    "LGA2011-3": ("3.0", 40),
}


def platform_meta(name):
    """Каналы памяти, тип DDR и PCIe платформы — для подписи в интерфейсе."""
    p = next((x for x in PLATFORMS if x["name"] == name), None)
    if not p:
        return {}
    channels = max((c[2] for c in p["cpus"]), default=0)
    ddr = "/".join(sorted({m[1] for m in p["mbs"]})) if p["mbs"] else "?"
    gen, lanes = PLATFORM_PCIE.get(name, ("?", 0))
    return {"channels": channels, "ddr": ddr, "pcieGen": gen, "pcieLanes": lanes,
            "basaltFast": basalt_cpu_factor(name) >= 1.0}


# имя, VRAM, полоса ГБ/с, TDP, длина мм, слотов, compute, цена магазин, цена Авито, статус, вендор
GPU_ROWS = [
    ("RTX 2080 Ti 22 ГБ (мод)", 22, 616, 260, 267, 2, 0.72, 0, 55000, "Авито 45–65 тыс (ориентир); карта модифицированная", "NVIDIA"),
    ("RTX 3060 12 ГБ", 12, 360, 170, 242, 2, 0.45, 0, 24000, "Авито 20–28 тыс (ориентир)", "NVIDIA"),
    ("RTX 3070 8 ГБ", 8, 448, 220, 242, 2, 0.70, 0, 30000, "Авито 28–35 тыс (ориентир)", "NVIDIA"),
    ("RTX 3080 10 ГБ", 10, 760, 320, 285, 2, 0.95, 0, 40000, "Авито 35–45 тыс (ориентир)", "NVIDIA"),
    ("RTX 3080 Ti 12 ГБ", 12, 912, 350, 300, 2, 1.05, 0, 50000, "Авито 45–55 тыс (ориентир)", "NVIDIA"),
    ("RTX 3090 24 ГБ", 24, 936, 350, 320, 2, 1.00, 146793, 70000, "g-race 146 793 ₽ (нал.); Авито 55–90 тыс", "NVIDIA"),
    ("RTX 3090 Ti 24 ГБ", 24, 1008, 450, 320, 3, 1.15, 0, 90000, "Авито 80–100 тыс (ориентир)", "NVIDIA"),
    ("RTX 4060 Ti 16 ГБ", 16, 288, 165, 245, 2, 0.55, 0, 45000, "Авито 40–50 тыс (ориентир)", "NVIDIA"),
    ("RTX 4070 12 ГБ", 12, 504, 200, 244, 2, 0.95, 0, 65000, "Авито 60–70 тыс (ориентир)", "NVIDIA"),
    ("RTX 4070 Ti Super 16 ГБ", 16, 672, 285, 305, 3, 1.20, 0, 80000, "Авито 75–85 тыс (ориентир)", "NVIDIA"),
    ("RTX 4080 Super 16 ГБ", 16, 736, 320, 310, 3, 1.35, 0, 100000, "Авито 90–110 тыс (ориентир)", "NVIDIA"),
    ("RTX 4090 24 ГБ", 24, 1008, 450, 336, 3, 1.60, 403630, 185000, "g-race 403 630 ₽; Авито 150–220 тыс", "NVIDIA"),
    ("RTX 5070 Ti 16 ГБ", 16, 896, 300, 304, 3, 1.45, 0, 110000, "Авито 100–120 тыс (ориентир)", "NVIDIA"),
    ("RTX 5060 Ti 16 ГБ", 16, 448, 180, 245, 2, 0.42, 0, 55000, "Авито 50–60 тыс (ориентир)", "NVIDIA"),
    ("RTX 5080 16 ГБ", 16, 960, 360, 304, 3, 1.65, 0, 140000, "Авито 130–150 тыс (ориентир)", "NVIDIA"),
    ("RTX 5090 32 ГБ", 32, 1792, 575, 330, 3, 2.20, 935000, 780000, "RoyalPC СПб 935 000 ₽; Авито 700–850 тыс", "NVIDIA"),
    ("RTX A4000 16 ГБ", 16, 448, 140, 241, 1, 0.85, 0, 90000, "Авито 80–100 тыс (ориентир)", "NVIDIA"),
    ("RTX A4500 20 ГБ", 20, 640, 200, 267, 2, 1.10, 0, 120000, "Авито 110–130 тыс (ориентир)", "NVIDIA"),
    ("RTX A5000 24 ГБ", 24, 768, 230, 267, 2, 1.30, 0, 165000, "Авито 150–180 тыс (ориентир)", "NVIDIA"),
    ("RTX A6000 48 ГБ", 48, 768, 300, 267, 2, 1.55, 558408, 400000, "g-race 558 408 ₽ (б/у); Авито 350–450 тыс", "NVIDIA"),
    ("RTX 6000 Ada 48 ГБ", 48, 960, 300, 267, 2, 1.90, 0, 600000, "Авито 550–650 тыс (ориентир)", "NVIDIA"),
    ("RTX 5880 Ada 45 ГБ", 45, 960, 285, 304, 2, 1.85, 0, 450000, "Авито 400–500 тыс (ориентир)", "NVIDIA"),
    ("RTX PRO 6000 Blackwell 96 ГБ", 96, 1792, 600, 304, 2, 3.00, 2575000, 0, "gpumall от 2 575 000 ₽", "NVIDIA"),
    ("Radeon AI PRO R9700 32 ГБ", 32, 640, 300, 267, 2, 1.25, 313480, 0, "PriceTool от 313 480 ₽; в СПб polus.ru", "AMD"),
    ("Radeon RX 7900 XTX 24 ГБ", 24, 960, 355, 320, 3, 1.35, 0, 90000, "Авито 85–95 тыс (ориентир)", "AMD"),
    ("Radeon Instinct MI50 32 ГБ", 32, 1024, 300, 267, 2, 0.38, 0, 37000, "Vega 20, 32 ГБ HBM2, ROCm; б/у, без майнинга", "AMD"),
    ("Radeon Instinct MI50 16 ГБ", 16, 1024, 300, 267, 2, 0.38, 0, 22000, "Vega 20, 16 ГБ HBM2, ROCm; б/у", "AMD"),
    ("Radeon 8060S (Strix Halo, 96 ГБ)", 96, 256, 120, 0, 1, 0.50, 0, 330000, "APU Ryzen AI Max+ 395, LPDDR5X-8000; цена — мини-ПК целиком", "AMD"),
    ("Radeon 8065S (Gorgon Halo, 160 ГБ)", 160, 273, 140, 0, 1, 0.55, 0, 620000, "APU Ryzen AI Max+ Pro 495, LPDDR5X-8533; цена — мини-ПК целиком", "AMD"),
    ("Radeon RX 7900 XT 20 ГБ", 20, 800, 315, 300, 3, 1.15, 0, 70000, "Авито 65–75 тыс (ориентир)", "AMD"),
    ("Radeon RX 9070 XT 16 ГБ", 16, 645, 304, 305, 3, 1.30, 0, 85000, "Авито 80–90 тыс (ориентир)", "AMD"),
    ("Arc A770 16 ГБ", 16, 560, 225, 280, 2, 0.50, 0, 30000, "Авито 28–35 тыс (ориентир)", "Intel"),
    ("Arc B580 12 ГБ", 12, 456, 190, 272, 2, 0.55, 0, 35000, "Авито 32–38 тыс (ориентир)", "Intel"),
    ("Tesla V100 32 ГБ", 32, 900, 250, 267, 2, 0.60, 64593, 48000, "g-race 64 593 ₽; Авито 40–55 тыс", "NVIDIA"),
    ("Tesla P100 16 ГБ", 16, 732, 250, 267, 2, 0.40, 0, 25000, "Авито 20–30 тыс (ориентир)", "NVIDIA"),
    ("Tesla P40 24 ГБ", 24, 346, 250, 267, 2, 0.30, 0, 30000, "Авито 25–35 тыс (ориентир)", "NVIDIA"),
    ("Tesla T4 16 ГБ", 16, 320, 70, 168, 1, 0.25, 0, 40000, "Авито 35–45 тыс (ориентир)", "NVIDIA"),
]

PLATFORMS = [
    {
        "name": "SP3",
        "title": "SP3 — EPYC 7002/7003: 8 каналов DDR4, 128 линий PCIe 4.0, до 7 GPU",
        "cpus": [
            ("AMD EPYC 7402", 24, 8, 139, 180, 30000, "sale-server, б/у"),
            ("AMD EPYC 7452", 32, 8, 139, 155, 19000, "Авито (ориентир), опора Maya #165"),
            ("AMD EPYC 7443", 24, 8, 139, 200, 98937, "srv-trade"),
            ("AMD EPYC 7502P", 32, 8, 139, 180, 46238, "srv-trade"),
            ("AMD EPYC 7543", 32, 8, 139, 225, 86853, "srv-trade"),
            ("AMD EPYC 7702P", 64, 8, 139, 200, 45000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("Supermicro H12SSL-I-B", "DDR4", 8, 7, 108100, "chipdip; 5×x16 + 2×x8"),
            ("Supermicro H12SSL-NT", "DDR4", 8, 7, 135188, "srv-trade; 2×10GbE"),
            ("Gigabyte MZ31-AR0", "DDR4", 8, 7, 51273, "srv-trade"),
        ],
        "rams": [
            ("8×32 ГБ DDR4-3200 ECC RDIMM", "DDR4", 8, 32, 184616, "srv-trade, 23 077 ₽/шт"),
            ("8×32 ГБ DDR4-2666 ECC RDIMM", "DDR4", 8, 32, 255200, "sale-server, 31 900 ₽/шт"),
            ("8×16 ГБ DDR4-3200 ECC RDIMM", "DDR4", 8, 16, 95000, "Авито (ориентир)"),
        ],
    },
    {
        "name": "AM5",
        "title": "AM5 — Ryzen 7000/9000: 2 канала DDR5, 24 линии PCIe 5.0, максимум 2 GPU",
        "cpus": [
            ("AMD Ryzen 9 9950X3D", 16, 2, 90, 170, 78860, "chipdip"),
            ("AMD Ryzen 9 9950X", 16, 2, 90, 170, 65070, "chipdip"),
            ("AMD Ryzen 9 7950X", 16, 2, 88, 170, 42000, "Авито (ориентир)"),
            ("AMD Ryzen 9 7900X", 12, 2, 88, 170, 32000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS ProArt X870E-Creator", "DDR5", 4, 3, 65390, "chipdip; 2 GPU в x8/x8"),
            ("Gigabyte X870E Aorus Master", "DDR5", 4, 2, 62140, "chipdip"),
            ("ASUS TUF B650-PLUS", "DDR5", 4, 2, 20000, "Авито (ориентир)"),
        ],
        "rams": [
            ("2×48 ГБ DDR5-6000", "DDR5", 2, 48, 255100, "chipdip, комплект"),
            ("2×32 ГБ DDR5-6000", "DDR5", 2, 32, 156900, "chipdip, комплект"),
        ],
    },
    {
        "name": "LGA1851",
        "title": "LGA1851 — Intel Core Ultra 200S (Arrow Lake): 2 канала DDR5, 24 линии PCIe 5.0",
        "cpus": [
            ("Intel Core Ultra 9 285K", 24, 2, 90, 250, 70000, "Авито (ориентир)"),
            ("Intel Core Ultra 7 265K", 20, 2, 90, 250, 45000, "Авито (ориентир)"),
            ("Intel Core Ultra 5 245K", 14, 2, 90, 160, 30000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS ProArt Z890-Creator", "DDR5", 4, 3, 60000, "Авито (ориентир)"),
            ("Gigabyte Z890 Aorus Master", "DDR5", 4, 3, 55000, "Авито (ориентир)"),
            ("ASUS TUF Z890-PLUS", "DDR5", 4, 3, 30000, "Авито (ориентир)"),
        ],
        "rams": [
            ("2×48 ГБ DDR5-6000", "DDR5", 2, 48, 255100, "chipdip, комплект"),
            ("2×32 ГБ DDR5-6000", "DDR5", 2, 32, 156900, "chipdip, комплект"),
        ],
    },
    {
        "name": "LGA1700",
        "title": "LGA1700 — Intel 12/13/14-е поколение: 2 канала DDR4/DDR5, 20 линий PCIe",
        "cpus": [
            ("Intel Core i9-14900K", 24, 2, 85, 253, 45000, "Авито (ориентир)"),
            ("Intel Core i7-14700K", 20, 2, 85, 253, 32000, "Авито (ориентир)"),
            ("Intel Core i5-14600K", 14, 2, 80, 181, 22000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS ProArt Z790-Creator", "DDR5", 4, 3, 40000, "Авито (ориентир)"),
            ("MSI MAG Z790 Tomahawk DDR4", "DDR4", 4, 3, 25000, "Авито (ориентир)"),
        ],
        "rams": [
            ("2×48 ГБ DDR5-6000", "DDR5", 2, 48, 255100, "chipdip, комплект"),
            ("4×32 ГБ DDR4-3200", "DDR4", 4, 32, 140000, "Авито (ориентир)"),
        ],
    },
    {
        "name": "LGA4677",
        "title": "LGA4677 — Xeon Sapphire/Emerald Rapids: 8 каналов DDR5, до 240 ГБ/с",
        "cpus": [
            ("Intel Xeon Gold 6430", 32, 8, 240, 270, 180000, "Авито (ориентир)"),
            ("Intel Xeon Gold 5418Y", 24, 8, 240, 185, 140000, "Авито (ориентир)"),
            ("Intel Xeon Silver 4510", 12, 8, 240, 150, 90000, "Авито (ориентир)"),
            ("Intel Xeon Gold 6438N", 32, 8, 358, 205, 220000, "оценка: 8 каналов DDR5-5600"),
        ],
        "mbs": [
            ("Supermicro X13SEI-F", "DDR5", 8, 6, 120000, "Авито (ориентир)"),
            ("Supermicro X13SRA-TF", "DDR5", 8, 6, 140000, "Авито (ориентир)"),
        ],
        "rams": [
            ("8×32 ГБ DDR5-4800 ECC RDIMM", "DDR5", 8, 32, 420000, "Авито (ориентир)"),
            ("8×16 ГБ DDR5-4800 ECC RDIMM", "DDR5", 8, 16, 220000, "Авито (ориентир)"),
            ("8×32 ГБ DDR5-5600 ECC RDIMM", "DDR5", 8, 32, 260000, "оценка: модуль × 8"),
            ("8×64 ГБ DDR5-5600 ECC RDIMM", "DDR5", 8, 64, 520000, "оценка: модуль × 8"),
        ],
    },
    {
        "name": "SP5",
        "title": "SP5 — EPYC 9004/9005: 12 каналов DDR5, до 576 ГБ/с, 128 линий PCIe 5.0",
        "cpus": [
            ("AMD EPYC 9354", 32, 12, 460, 280, 120000, "оценка: 12 каналов DDR5-4800"),
            ("AMD EPYC 9554", 64, 12, 460, 360, 250000, "оценка: 12 каналов DDR5-4800"),
            ("AMD EPYC 9654", 96, 12, 460, 360, 330000, "оценка: 12 каналов DDR5-4800"),
            ("AMD EPYC 9965", 192, 12, 576, 500, 1100000, "оценка: 12 каналов DDR5-6000"),
        ],
        "mbs": [
            ("Supermicro H13SSL-N", "DDR5", 12, 5, 90000, "оценка, 1 сокет"),
            ("ASUS K14PA-U12", "DDR5", 12, 5, 85000, "оценка, 1 сокет"),
        ],
        "rams": [
            ("12×32 ГБ DDR5-4800 ECC RDIMM", "DDR5", 12, 32, 276000, "оценка: модуль × 12"),
            ("12×64 ГБ DDR5-4800 ECC RDIMM", "DDR5", 12, 64, 552000, "оценка: модуль × 12"),
            ("12×32 ГБ DDR5-5600 ECC RDIMM", "DDR5", 12, 32, 300000, "оценка: модуль × 12"),
        ],
    },
    {
        "name": "LGA4710",
        "title": "LGA4710 — Xeon 6 6700P: 8 каналов DDR5-6400 (410 ГБ/с), PCIe 5.0, плата µATX",
        "cpus": [
            ("Intel Xeon 6730P", 32, 8, 410, 250, 180000, "оценка: 8 каналов DDR5-6400"),
            ("Intel Xeon 6767P", 64, 8, 410, 350, 450000, "оценка: 8 каналов DDR5-6400"),
        ],
        "mbs": [
            ("Supermicro X14SBM-TP4F (LGA4710)", "DDR5", 8, 5, 85000, "оценка, µATX, 2×PCIe 5.0 x16"),
        ],
        "rams": [
            ("8×32 ГБ DDR5-6400 ECC RDIMM", "DDR5", 8, 32, 300000, "оценка: модуль × 8"),
            ("8×64 ГБ DDR5-6400 ECC RDIMM", "DDR5", 8, 64, 600000, "оценка: модуль × 8"),
            ("8×32 ГБ DDR5-5600 ECC RDIMM", "DDR5", 8, 32, 260000, "оценка: модуль × 8"),
        ],
    },
    {
        "name": "SP6",
        "title": "SP6 — EPYC 8004 Siena: 6 каналов DDR5-4800 (230 ГБ/с), PCIe 5.0, до 64 ядер, 225 Вт",
        "cpus": [
            ("AMD EPYC 8124P", 16, 6, 230, 125, 85000, "оценка: 6 каналов DDR5-4800"),
            ("AMD EPYC 8224P", 24, 6, 230, 160, 120000, "оценка: 6 каналов DDR5-4800"),
            ("AMD EPYC 8324P", 32, 6, 230, 180, 170000, "оценка: 6 каналов DDR5-4800"),
        ],
        "mbs": [
            ("Supermicro H13SVW-N (SP6, WIO)", "DDR5", 6, 4, 75000, "оценка, WIO — нужен корпус Supermicro"),
        ],
        "rams": [
            ("6×32 ГБ DDR5-4800 ECC RDIMM", "DDR5", 6, 32, 180000, "оценка: модуль × 6"),
            ("6×64 ГБ DDR5-4800 ECC RDIMM", "DDR5", 6, 64, 360000, "оценка: модуль × 6"),
        ],
    },
    {
        "name": "HALO",
        "title": "HALO — Ryzen AI Max+ (Strix/Gorgon): унифицированная LPDDR5X 128–192 ГБ, PCIe 5.0, mini-PC",
        "cpus": [
            ("Ryzen AI Max+ 395 (Strix Halo)", 16, 1, 256, 0, 0, "в составе мини-ПК, LPDDR5X-8000"),
            ("Ryzen AI Max+ Pro 495 (Gorgon Halo)", 16, 1, 273, 0, 0, "в составе мини-ПК, LPDDR5X-8533"),
        ],
        "mbs": [
            ("Интегрированная плата mini-PC", "LPDDR5X", 1, 1, 0, "распаяна, 1 слот PCIe"),
        ],
        "rams": [
            ("LPDDR5X-8000 128 ГБ (в составе)", "LPDDR5X", 1, 128, 0, "распаяна в мини-ПК"),
            ("LPDDR5X-8533 192 ГБ (в составе)", "LPDDR5X", 1, 192, 0, "распаяна в мини-ПК"),
        ],
    },
    {
        "name": "LGA4189",
        "title": "LGA4189 — Xeon Ice Lake: 8 каналов DDR4-2666 (до 171 ГБ/с), 6 ТБ, ECC",
        "cpus": [
            ("Intel Xeon Gold 6338", 32, 8, 150, 205, 80000, "б/у 80 000, новый 116 000 — проверено вручную"),
            ("Intel Xeon Silver 4314", 16, 8, 150, 135, 45000, "Авито (ориентир)"),
            ("Intel Xeon Silver 4310", 12, 8, 171, 120, 33000, "от 32 761 ₽ — проверено вручную"),
            ("Intel Xeon Silver 4316", 20, 8, 150, 150, 80500, "Авито, 6 объявлений"),
            ("Intel Xeon Gold 5320", 26, 8, 150, 185, 111150, "Авито, 12 объявлений"),
        ],
        "mbs": [
            ("Supermicro X12SPI-TF", "DDR4", 8, 6, 134300, "проверено вручную, 1 объявление"),
            ("Supermicro X12SPL-F", "DDR4", 8, 4, 63000, "проверено вручную, от 63 000 ₽"),
        ],
        "rams": [
            ("8×32 ГБ DDR4-3200 ECC RDIMM", "DDR4", 8, 32, 184616, "srv-trade"),
            ("8×16 ГБ DDR4-3200 ECC RDIMM", "DDR4", 8, 16, 95000, "Авито (ориентир)"),
            ("32 ГБ DDR4-3200 ECC RDIMM (модуль)", "DDR4", 1, 32, 11000, "Авито, 10-12 тыс. за модуль"),
            ("16 ГБ DDR4-3200 ECC RDIMM (модуль)", "DDR4", 1, 16, 5500, "Авито, ~5,5 тыс. за модуль"),
        ],
    },
    {
        "name": "LGA3647",
        "title": "LGA3647 — Xeon Scalable 1/2-го поколения: 6 каналов DDR4 на сокет, AVX-512",
        "cpus": [
            ("Intel Xeon Gold 6252", 24, 6, 110, 150, 26900, "sale-server"),
            ("Intel Xeon Platinum 8163", 24, 6, 110, 165, 20000, "Авито (ориентир)"),
            ("Intel Xeon Gold 6230", 20, 6, 110, 125, 12500, "sale-server"),
        ],
        "mbs": [
            ("Supermicro X11SPI-TF", "DDR4", 6, 4, 45000, "Авито (ориентир), 1 сокет"),
            ("Supermicro X11DPi-NT", "DDR4", 12, 6, 55000, "Авито (ориентир), 2 сокета"),
        ],
        "rams": [
            ("6×32 ГБ DDR4-2666 ECC RDIMM", "DDR4", 6, 32, 150000, "Авито (ориентир)"),
            ("6×16 ГБ DDR4-2666 ECC RDIMM", "DDR4", 6, 16, 78000, "Авито (ориентир)"),
            ("12×32 ГБ DDR4-2666 ECC RDIMM", "DDR4", 12, 32, 300000, "Авито (ориентир), 2 сокета"),
        ],
    },
    {
        "name": "LGA1200",
        "title": "LGA1200 — Intel Rocket Lake (11-е поколение): 2 канала DDR4, PCIe 4.0, AVX-512 с VBMI2 — быстрый путь Basalt",
        "cpus": [
            ("Intel Core i9-11900K", 8, 2, 50, 125, 22000, "Авито (ориентир)"),
            ("Intel Core i7-11700", 8, 2, 50, 65, 14000, "Авито (ориентир)"),
            ("Intel Core i5-11400", 6, 2, 50, 65, 9000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS TUF B560-PLUS", "DDR4", 4, 3, 12000, "Авито (ориентир)"),
            ("MSI MAG B560 Tomahawk", "DDR4", 4, 3, 14000, "Авито (ориентир)"),
        ],
        "rams": [
            ("2×32 ГБ DDR4-3200", "DDR4", 2, 32, 44000, "Авито, 24 объявления (64 ГБ комплект)"),
            ("2×16 ГБ DDR4-3200", "DDR4", 2, 16, 19000, "Авито, 39 объявлений (32 ГБ комплект)"),
        ],
    },
    {
        "name": "LGA2066",
        "title": "LGA2066 — Core X / Xeon W (Skylake-X, Cascade Lake-X): 4 канала DDR4, 48 линий PCIe 3.0",
        "cpus": [
            ("Intel Core i9-10980XE", 18, 4, 94, 165, 55000, "Авито (ориентир)"),
            ("Intel Xeon W-2255", 10, 4, 94, 165, 25000, "Авито (ориентир), Cascade Lake: AVX512-VNNI"),
            ("Intel Core i7-9800X", 8, 4, 85, 165, 18000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS Prime X299-A", "DDR4", 8, 4, 20000, "Авито (ориентир)"),
            ("Gigabyte X299 UD4", "DDR4", 8, 4, 15000, "Авито (ориентир)"),
        ],
        "rams": [
            ("4×32 ГБ DDR4-3200", "DDR4", 4, 32, 40000, "Авито (ориентир), комплект"),
            ("4×16 ГБ DDR4-3200", "DDR4", 4, 16, 20000, "Авито (ориентир), комплект"),
        ],
    },
    {
        "name": "LGA2011-3",
        "title": "LGA2011-3 — Xeon E5 v3/v4: 4 канала DDR4, 40 линий PCIe 3.0, самый дешёвый 4-канальный",
        "cpus": [
            ("Intel Xeon E5-2680 v4", 14, 4, 76, 120, 6000, "Авито (ориентир)"),
            ("Intel Xeon E5-2690 v3", 12, 4, 68, 135, 5000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("Huananzhi X99-F8D", "DDR4", 8, 3, 12000, "Авито (ориентир)"),
            ("ASUS X99-A", "DDR4", 8, 4, 15000, "Авито (ориентир)"),
        ],
        "rams": [
            ("4×32 ГБ DDR4-2666", "DDR4", 4, 32, 38000, "Авито (ориентир), комплект"),
            ("4×16 ГБ DDR4-2666", "DDR4", 4, 16, 18000, "Авито (ориентир), комплект"),
        ],
    },
    {
        "name": "TR5",
        "title": "sTR5 — Threadripper 7000: 4 канала DDR5, 48–80 линий PCIe 5.0",
        "cpus": [
            ("AMD Threadripper 7960X", 24, 4, 170, 350, 150000, "Авито (ориентир)"),
            ("AMD Threadripper 7970X", 32, 4, 170, 350, 220000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("ASUS Pro WS TRX50-SAGE", "DDR5", 4, 4, 110000, "Авито (ориентир)"),
            ("Gigabyte TRX50 AERO D", "DDR5", 4, 4, 95000, "Авито (ориентир)"),
        ],
        "rams": [
            ("4×32 ГБ DDR5-5600 ECC RDIMM", "DDR5", 4, 32, 180000, "Авито (ориентир)"),
            ("4×64 ГБ DDR5-5600 ECC RDIMM", "DDR5", 4, 64, 360000, "Авито (ориентир)"),
        ],
    },
    {
        "name": "AM4",
        "title": "AM4 — Ryzen 5000: 2 канала DDR4, 20 линий PCIe 4.0, самый дешёвый вход",
        "cpus": [
            ("AMD Ryzen 9 5950X", 16, 2, 51, 105, 22000, "Авито (ориентир)"),
            ("AMD Ryzen 9 5900X", 12, 2, 51, 105, 15000, "Авито (ориентир)"),
        ],
        "mbs": [
            ("Gigabyte B550 Aorus Pro", "DDR4", 4, 3, 12000, "Авито (ориентир)"),
            ("Gigabyte X570 Aorus Elite", "DDR4", 4, 3, 15000, "Авито (ориентир)"),
        ],
        "rams": [
            ("2×32 ГБ DDR4-3200", "DDR4", 2, 32, 70000, "Авито (ориентир)"),
            ("2×16 ГБ DDR4-3200", "DDR4", 2, 16, 35000, "Авито (ориентир)"),
        ],
    },
]

PSUS = [
    ("Seasonic PRIME TX-1600 (ATX 3.1)", 1600, 57550, "chipdip"),
    ("БП 2000 Вт (серверный, в корпусе YCC)", 2000, 52407, "NIX, корпус 4U с БП 2000 Вт"),
    ("БП 1200 Вт (SuperFlower)", 1200, 25000, "Авито (ориентир)"),
    ("БП 1000 Вт (Corsair RM1000x)", 1000, 18000, "Авито (ориентир)"),
    ("БП 850 Вт (be quiet! Straight Power)", 850, 12000, "Авито (ориентир)"),
    ("Corsair HX1500i (1500 Вт, ATX 3.0)", 1500, 62000, "ориентир, магазин"),
    ("Seasonic PRIME PX-1300 (1300 Вт)", 1300, 42000, "ориентир, магазин"),
    ("DeepCool PX1200G (1200 Вт, ATX 3.0)", 1200, 26000, "ориентир, магазин"),
    ("Chieftec Polaris 1250W (1250 Вт)", 1250, 21000, "ориентир, магазин"),
    ("MSI MPG A1000G (1000 Вт)", 1000, 16000, "ориентир, магазин"),
    ("Cougar GEX X2 1000 (1000 Вт)", 1000, 14000, "ориентир, магазин"),
    ("Серверный БП 1600 Вт + плата-развязка", 1600, 14000, "Авито, серверный HP/Dell"),
    ("Aerocool VX-800 (800 Вт, бюджет)", 800, 4500, "ориентир, магазин"),
    ("Встроенный БП мини-ПК (400 Вт)", 400, 0, "в составе устройства"),
    ("be quiet! System Power 10 750 Вт", 750, 7000, "ориентир, магазин"),
    ("DeepCool PF750 (750 Вт)", 750, 5000, "ориентир, магазин"),
]

# охлаждение: имя, тип (cpu|case), сокеты, TDP Вт, высота мм, цена, источник
COOLERS = [
    ("Noctua NH-U14S TR4-SP3", "cpu", "SP3", 280, 165, 14500, "ориентир, магазин"),
    ("Arctic Freezer 4U-SP5", "cpu", "SP5", 400, 148, 12500, "ориентир, магазин"),
    ("Dynatron J12 (SP5, 4U)", "cpu", "SP5", 400, 150, 21000, "ориентир, магазин"),
    ("Noctua NH-U14S TR5-SP6", "cpu", "SP6,TR5", 280, 165, 16500, "ориентир, магазин"),
    ("Noctua NH-D9 TR5-SP6 4U", "cpu", "SP6,TR5", 250, 134, 17500, "ориентир, магазин"),
    ("Dynatron A54 (SP6, 4U)", "cpu", "SP6", 225, 120, 12000, "ориентир, магазин"),
    ("Noctua NH-U14S DX-4677", "cpu", "LGA4677", 300, 165, 17000, "ориентир, магазин"),
    ("Noctua NH-U14S DX-4189", "cpu", "LGA4189", 250, 165, 15000, "ориентир, магазин"),
    ("Dynatron B12 (LGA4189, 4U)", "cpu", "LGA4189", 250, 150, 13000, "ориентир, магазин"),
    ("Noctua NH-D9 DX-4677 4U", "cpu", "LGA4677", 300, 134, 18500, "ориентир, магазин"),
    ("Arctic Freezer 4U-M (LGA4677)", "cpu", "LGA4677", 350, 145, 11500, "ориентир, магазин"),
    ("Noctua NH-U14S DX-4710", "cpu", "LGA4710", 350, 165, 18000, "ориентир, магазин"),
    ("Thermalright Peerless Assassin 120 SE", "cpu", "AM4,AM5,LGA1700,LGA1851,LGA1200,LGA2066,LGA2011-3", 245, 155, 4500, "ориентир, магазин"),
    ("DeepCool AK620", "cpu", "AM4,AM5,LGA1700,LGA1851,LGA1200,LGA2066,LGA2011-3", 260, 160, 7500, "ориентир, магазин"),
    ("Arctic P14 PWM PST (140 мм)", "case", "", 0, 27, 1200, "ориентир, магазин"),
    ("Arctic P12 PWM PST (120 мм)", "case", "", 0, 25, 900, "ориентир, магазин"),
    ("Noctua NF-A12x25 PWM (120 мм)", "case", "", 0, 25, 3900, "ориентир, магазин"),
    ("be quiet! Silent Wings 4 140 мм", "case", "", 0, 25, 3100, "ориентир, магазин"),
    ("Thermalright TL-C12C (120 мм)", "case", "", 0, 25, 700, "ориентир, магазин"),
    ("Без кулера (боксовый/свой)", "cpu", "", 0, 0, 0, "—"),
]
COOLER_DEFAULT = "Noctua NH-U14S TR4-SP3"
FAN_DEFAULT = "Arctic P14 PWM PST (140 мм)"


def coolers_by_kind(kind):
    return [c for c in COOLERS if c[1] == kind]


def cooler_by_name(name):
    for c in COOLERS:
        if c[0] == name:
            return c
    return None


def cooler_fits(cooler, platform_name, case_name):
    """Совместимость: сокет и высота относительно корпуса."""
    if not cooler:
        return False, "нет кулера"
    sockets = [s.strip() for s in (cooler[2] or "").split(",") if s.strip()]
    if sockets and platform_name not in sockets:
        return False, "не подходит под сокет %s" % platform_name
    dims = CASE_DIMS.get(case_name)
    if dims and cooler[1] == "cpu" and cooler[4] and cooler[4] > dims[1] - 15:
        return False, "высокий: %d мм при корпусе %d мм" % (cooler[4], dims[1])
    return True, "ок"

CASES = [
    ("NegoRack NR-M48 (4U, 650 мм)", 350, 8, 29623, "srv-trade"),
    ("Корпус 4U PROCASE (430 мм)", 300, 4, 22238, "srv-trade"),
    ("Открытый стенд", 400, 6, 8000, "Авито (ориентир)"),
    ("Fractal Define 7 XL", 460, 3, 33000, "снят с продажи, ориентир"),
    ("Lian Li PC-O11 Dynamic", 420, 2, 18000, "Авито (ориентир)"),
    ("Корпус ATX с 3 слотами (ориентир)", 340, 3, 6000, "Авито (ориентир)"),
    ("Корпус мини-ПК (в составе)", 0, 1, 0, "в составе устройства"),
]

# контекст: токены и метка. KV-кэш считается по модели (int8 K/V).
CONTEXTS = [
    (8192, "8K"),
    (32768, "32K"),
    (65536, "64K"),
    (131072, "128K"),
    (262144, "256K"),
    (524288, "512K"),
    (1048576, "1M"),
]
CTX_DEFAULT = 32768

# ГБ KV-кэша на 1000 токенов (int8). Оценка по архитектуре: ~48 слоёв, GQA 8 голов × 128.
KV_RATE = {
    "GLM-5.3-Flash Maya-L": 0.10,
    "GLM-5.3-Flash Maya-M": 0.10,
    "Qwen3.8-Flash UD-Q4_K_XL": 0.098,
    "Qwen3.8-Flash UD-IQ4_XS": 0.098,
    "DeepSeek-V4.1-Flash Maya-S": 0.12,
    "Qwen3.8-Flash Basalt NVFP4-DQ6_K": 0.098,
    "Qwen3.8-Flash Basalt UD-IQ3_XXS": 0.098,
}


def kv_rate(name):
    return KV_RATE.get(name, 0.10)


def kv_gb(name, tokens):
    return kv_rate(name) * tokens / 1000.0


# имя, объём ГБ, чтение ГБ/с, цена, источник
SSDS = [
    ("Без накопителя (свой)", 0, 0, 0, "—"),
    ("NVMe 2 ТБ Gen4 WD Black SN850X", 2000, 7.3, 43500, "Авито (ориентир)"),
    ("NVMe 2 ТБ Gen4 Kingston KC3000", 2000, 7.0, 22000, "Авито (ориентир)"),
    ("NVMe 2 ТБ Gen4 Samsung 990 Pro", 2000, 7.4, 28000, "Авито (ориентир)"),
    ("NVMe 4 ТБ Gen5 Crucial T705", 4000, 13.6, 85370, "chipdip"),
    ("NVMe 4 ТБ Gen4 WD Black SN850X", 4000, 7.3, 88360, "chipdip"),
    ("NVMe 4 ТБ Gen4 Kingston KC3000", 4000, 7.0, 89520, "chipdip"),
    ("NVMe 8 ТБ Gen4 WD Black SN850X", 8000, 7.3, 168000, "Авито (ориентир)"),
]
SSD_DEFAULT = "NVMe 4 ТБ Gen4 WD Black SN850X"

# габариты корпусов: ширина × высота × глубина, мм; вес, кг (ориентир)
CASE_DIMS = {
    "NegoRack NR-M48 (4U, 650 мм)": (430, 176, 650, 14.0),
    "Корпус 4U PROCASE (430 мм)": (430, 176, 430, 9.0),
    "Открытый стенд": (400, 350, 420, 4.0),
    "Fractal Define 7 XL": (240, 604, 566, 16.0),
    "Lian Li PC-O11 Dynamic": (285, 465, 459, 13.0),
    "Корпус ATX с 3 слотами (ориентир)": (210, 470, 420, 8.0),
    "Корпус мини-ПК (в составе)": (150, 80, 150, 1.2),
}

# имя, движок, размер, активных, байт/токен, dense, anchor VRAM, anchor BW VRAM, anchor BW RAM,
# anchor compute, anchor decode, anchor prefill, степень, источник
MODELS = [
    ("GLM-5.3-Flash Maya-L", "Maya", 156.3, 18, 8.8, 6.9, 48, 1872, 139, 2.0, 30.2, 801, 0.30, "2×3090 + EPYC 7452, Maya #165"),
    ("GLM-5.3-Flash Maya-M", "Maya", 116.0, 18, 6.5, 6.9, 24, 936, 139, 1.0, 27.0, 1069, 0.30, "1×3090 + EPYC 7702P, Maya #157"),
    ("Qwen3.8-Flash UD-Q4_K_XL", "Strata", 111.3, 6, 3.77, 4.8, 32, 644, 106, 1.25, 63.5, 1200, 0.50, "1×R9700 + EPYC 7452, QUANTS.md: 63–64 tok/s, pp 1110–1320"),
    ("Qwen3.8-Flash UD-IQ4_XS", "Strata", 93.7, 6, 3.12, 4.8, 32, 644, 106, 1.25, 68.0, 1400, 0.50, "оценка по таблице QUANTS: между IQ3_S (75) и Q4 (63,5)"),
    ("DeepSeek-V4.1-Flash Maya-S", "Maya-ds4", 340.0, 40, 3.0, 20.0, 32, 1792, 90, 2.2, 24.9, 1842, 0.30, "1×RTX 5090 + 128 ГБ, dev.to 10.2026"),
    ("Qwen3.8-Flash Basalt NVFP4-DQ6_K", "Basalt", 131.7, 6, 4.39, 4.8, 48, 2240, 139, 2.56, 307, 5850, 0.26, "HF-карточка 0.3.0: 5090+5060 Ti, 307 tok/s прозы, 601 структурой"),
    ("Qwen3.8-Flash Basalt UD-IQ3_XXS", "Basalt", 87.6, 6, 2.92, 4.8, 48, 2240, 139, 2.56, 342, 6000, 0.26, "HF-карточка 0.3.0: 342 tok/s прозы, 658 структурой"),
]
