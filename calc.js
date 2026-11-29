/* Модель расчёта: декод и префилл по опорным точкам (см. лист «Модели» в Excel).
   Работает и в браузере, и в Node (для тестов). */
(function (root) {
  "use strict";

  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }

  // доля весов экспертов, поместившаяся в VRAM (минус плотные веса и KV-кэш контекста)
  function sShare(vram, dense, kv, size) {
    return clamp((vram - dense - kv) / (size - dense), 0, 1);
  }

  function denom(s, bwVram, bwRam) { return s * bwVram + (1 - s) * bwRam; }

  // опорная точка замерена при своём контексте (~2 ГБ KV) — её доля фиксирована
  function anchorDenom(m) { return denom(sShare(m.aVram, m.dense, 2, m.size), m.aBw, m.aRam); }

  function decode(m, vram, bwVram, bwRam, kv) {
    var s = sShare(vram, m.dense, kv, m.size);
    var d = denom(s, bwVram, bwRam);
    return m.aDec * Math.pow(d / anchorDenom(m), m.exp);
  }

  function prefill(m, compute, bwRam) {
    return m.aPP * Math.pow(compute / m.aComp, 0.35) * Math.pow(bwRam / m.aRam, 0.2);
  }

  function requiresNvidia(m) { return m.engine === "Maya" || m.engine === "Maya-ds4"; }
  function requiresBlackwell(m) { return m.engine === "Basalt"; }

  // полный расчёт сборки
  function build(sel) {
    var gpu = sel.gpu, n = sel.count, cpu = sel.cpu, mb = sel.mb, ram = sel.ram;
    var ctx = sel.ctx || 32768;
    var vram = gpu.vram * n, bwVram = gpu.bw * n, compute = gpu.comp * n;
    // планки RAM: цена и полоса от выбранного количества
    var sticks = Math.max(1, Math.min(sel.sticks || ram.mods, mb.ramSlots));
    var ramPrice = Math.round(ram.price / ram.mods * sticks);
    var ramGB = sticks * ram.gb;
    var bwRam = cpu.ch ? cpu.bw * Math.min(1, sticks / cpu.ch) : cpu.bw;
    var price = gpu.price * n + cpu.price + mb.price + ramPrice + sel.psu.price + sel.case.price +
      ((sel.ssd && sel.ssd.price) || 0) + ((sel.cooler && sel.cooler.price) || 0) +
      ((sel.fan && sel.fan.price) || 0);
    var power = gpu.tdp * n * 1.1 + cpu.tdp * 1.3 + 100 + (sel.fan ? 5 : 0);
    var psuNeed = Math.ceil(power / 0.75 / 50) * 50;

    var models = sel.models.map(function (m) {
      var maya = requiresNvidia(m);
      var blackwell = requiresBlackwell(m);
      var blk = (maya && gpu.vendor !== "NVIDIA") || (blackwell && gpu.arch !== "Blackwell");
      var kv = (m.kvRate || 0.1) * ctx / 1000;
      var dec = blk ? null : decode(m, vram, bwVram, bwRam, kv);
      var pp = blk ? null : prefill(m, compute, bwRam);
      if (!blk && m.engine === "Strata") dec *= (gpu.kStrata || 1);
      if (!blk && m.engine === "Basalt") {
        var bk = (sel.platform.basaltK == null) ? 1 : sel.platform.basaltK;
        dec *= bk;
        pp *= Math.sqrt(bk);
      }
      var s = sShare(vram, m.dense, kv, m.size);
      var lim = s > 0.8 ? "всё в VRAM" : (s > 0.3 ? "VRAM + RAM-ярус" : "упирается в RAM/SSD");
      var needRam = Math.max(0, m.size - vram) + kv;
      var fits = needRam <= ramGB + 0.5;
      if (!fits) lim = "не влезает: нужно " + Math.round(needRam) + " ГБ, есть " + Math.round(ramGB) + " — пойдёт с SSD-ярусом";
      if (!blk && m.engine === "Basalt" && (sel.platform.basaltK || 1) < 1) lim = "упирается в CPU (AVX2)";
      return {
        name: m.name, engine: m.engine, s: s, decode: dec, prefill: pp, blocked: blk,
        reason: blk ? (maya ? "нет NVIDIA" : "нужен Blackwell") : null,
        needRam: needRam, fits: fits, size: m.size, kv: kv,
        lim: lim,
      };
    });

    var checks = [
      { name: "Сокет CPU = сокет платы", ok: !!(sel.platform && mb.platform === sel.platform.name && cpu.platform === sel.platform.name), msg: "разные сокеты" },
      { name: "Тип памяти совпадает с платой", ok: mb.ram === ram.type, msg: "не совпадает" },
      { name: "Число GPU ≤ слотов PCIe", ok: n <= mb.slots, msg: "не хватит слотов" },
      { name: "Длина карты ≤ корпуса", ok: gpu.len <= sel.case.len, msg: "не влезет" },
      { name: "Мощности БП хватает", ok: sel.psu.w >= psuNeed, msg: "БП слабый" },
      { name: "Слотов GPU у корпуса хватает", ok: n <= sel.case.slots, msg: "мало слотов" },
      { name: "Планок RAM ≤ слотов платы", ok: sticks <= mb.ramSlots, msg: "планок " + sticks + " при " + mb.ramSlots + " слотах" },
      (function () {
        var g = models[0];
        var okRam = g.needRam <= ramGB + 0.5;
        return {
          name: "GLM-L при контексте " + Math.round(ctx / 1024) + "K: память под модель + KV",
          ok: okRam,
          warn: okRam && g.s < 0.3,
          msg: "нужно " + Math.round(g.needRam) + " ГБ (модель до " + Math.round(g.size - Math.min(g.size, vram)) +
               " + KV " + Math.round(g.kv) + "), есть " + Math.round(ramGB) + " ГБ" +
               (okRam ? " — влезает, но KV не в VRAM: RAM-ярус, скорость " + (g.decode ? g.decode.toFixed(1) : "—") + " ток/с" : "")
        };
      })(),
    ];
    if (sel.cooler) {
      var cs = sel.cooler.sockets || [];
      var ch = sel.case.dims ? sel.case.dims[1] : 0;
      checks.push({ name: "Кулер подходит под сокет", ok: !cs.length || cs.indexOf(sel.platform.name) >= 0, msg: "сокет " + sel.platform.name + " не поддерживается" });
      checks.push({ name: "Кулер по TDP", ok: !sel.cooler.tdp || sel.cooler.tdp >= cpu.tdp, msg: "нужен мощнее " + cpu.tdp + " Вт" });
      if (ch) checks.push({ name: "Кулер влезает в корпус", ok: !sel.cooler.height || sel.cooler.height <= ch - 15, msg: sel.cooler.height + " мм при корпусе " + ch + " мм" });
    }

    return {
      vram: vram, bwVram: bwVram, compute: compute, bwRam: bwRam,
      price: price, power: power, psuNeed: psuNeed,
      models: models, checks: checks, count: n, ctx: ctx,
      sticks: sticks, ramGb: ramGB, ramPrice: ramPrice,
      vendorOk: gpu.vendor === "NVIDIA" ? "NVIDIA — все модели" : gpu.vendor + " — только Strata (Qwen)",
    };
  }

  // таблица «максимум»: все карты × 1..4 на текущей платформе
  function maxTable(sel) {
    var DBx = root.DB;
    var rows = [];
    DBx.gpus.forEach(function (g) {
      [1, 2, 3, 4].forEach(function (n) {
        var s2 = Object.assign({}, sel, { gpu: g, count: n });
        var r = build(s2);
        var glm = r.models[0], qwen = r.models[2];
        rows.push({
          gpu: g.name, n: n, vram: r.vram, bwVram: r.bwVram, compute: r.compute,
          price: r.price, glmDec: glm.decode, glmPP: glm.prefill,
          qwenDec: qwen.decode, qwenPP: qwen.prefill,
          perGlm: glm.decode ? r.price / glm.decode : null,
          perQwen: qwen.decode ? r.price / qwen.decode : null,
          fits: n <= sel.mb.slots,
        });
      });
    });
    return rows;
  }

  var api = { build: build, maxTable: maxTable, sShare: sShare, decode: decode, prefill: prefill, requiresNvidia: requiresNvidia, requiresBlackwell: requiresBlackwell };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.Calc = api;
})(typeof window !== "undefined" ? window : globalThis);
