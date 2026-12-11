"use strict";
// Fünfliber, Modul Depots: Verlaufsgrafiken, Schätzung beim Auftrag, Eintrag mit Datum.
// Übernommen aus dem Programm «Musterdepot». Texte kommen aus data-l-…-Angaben der Seite (vier Sprachen).

const THIN = "’";
function fmt(v, decimals = 2) {
  if (v === null || v === undefined || isNaN(v)) return "–";
  const [i, d] = Math.abs(v).toFixed(decimals).split(".");
  return (v < 0 ? "-" : "") + i.replace(/\B(?=(\d{3})+(?!\d))/g, THIN) + (d ? "." + d : "");
}
function fmtPrice(v) {
  const a = Math.abs(v);
  if (a >= 1 || a === 0) return fmt(v, 2);
  if (a >= 0.01) return fmt(v, 4);
  return fmt(v, Math.min(12, 3 - Math.floor(Math.log10(a))));
}
function num(s) {
  if (!s) return NaN;
  return parseFloat(String(s).replace(/[\s'’]/g, "").replace(",", "."));
}
function fmtDate(d) {
  const [y, m, day] = d.split("-");
  return `${day}.${m}.${y}`;
}
const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, key) => (key in values ? values[key] : ""));
const feeOf = (d) => (gross) => {
  const fixed = num(d.feeFixed) || 0, pct = num(d.feePct) || 0, min = num(d.feeMin) || 0;
  if (!fixed && !pct && !min) return 0;
  return Math.round(Math.max(min, fixed + gross * pct / 100) * 100) / 100;
};

// --- Depot anlegen: Spielgeld und Gebühren gibt es nur im Musterdepot ----------
const depotForm = document.querySelector("form[data-depot-form]");
if (depotForm && depotForm.elements.kind) {
  depotForm.addEventListener("change", (e) => {
    if (e.target.name !== "kind") return;
    depotForm.querySelector("[data-paper]").hidden = e.target.value !== "paper";
    depotForm.querySelector("[data-real]").hidden = e.target.value !== "real";
  });
}

// --- Grafiken ------------------------------------------------------------------
const SVGNS = "http://www.w3.org/2000/svg";
function el(name, attrs, parent) {
  const n = document.createElementNS(SVGNS, name);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(n);
  return n;
}
function niceTicks(min, max, count) {
  const span = max - min || Math.abs(max) || 1;
  const step0 = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0);
  const ticks = [];
  for (let t = Math.ceil(min / step) * step; t <= max + step * 1e-9; t += step) ticks.push(t);
  return ticks;
}
function message(box, text) {
  box.textContent = "";
  const m = document.createElement("div");
  m.className = "msg";
  m.textContent = text;
  box.appendChild(m);
}

function drawChart(box, data) {
  const pts = data.points || [];
  if (pts.length < 2) {
    message(box, data.error || box.dataset.lEmpty);
    return;
  }
  box.textContent = "";
  const base = box.dataset.baseline ? data[box.dataset.baseline] || [] : [];
  const W = box.clientWidth, H = box.clientHeight;
  const pad = { l: 8, r: 64, t: 10, b: 24 };
  const vals = pts.map((p) => p[1]).concat(base.map((p) => p[1]));
  let min = Math.min(...vals), max = Math.max(...vals);
  if (min === max) { min -= Math.abs(min) * 0.05 || 1; max += Math.abs(max) * 0.05 || 1; }
  const ticks = niceTicks(min, max, 4);
  min = Math.min(min, ticks[0]); max = Math.max(max, ticks[ticks.length - 1]);
  const x = (i) => pad.l + (i / (pts.length - 1)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - (v - min) / (max - min)) * (H - pad.t - pad.b);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" }, box);

  const grid = el("g", { class: "grid" }, svg), axis = el("g", { class: "axis" }, svg);
  const decimals = Math.max(...ticks.map(Math.abs)) >= 100 ? 0 : 2;
  ticks.forEach((t) => {
    el("line", { x1: pad.l, x2: W - pad.r, y1: y(t), y2: y(t) }, grid);
    el("text", { x: W - pad.r + 8, y: y(t) + 4 }, axis).textContent = fmt(t, decimals);
  });
  const labels = W < 500 ? [0, pts.length - 1] : [0, Math.floor((pts.length - 1) / 2), pts.length - 1];
  labels.forEach((i, k) => {
    el("text", { x: x(i), y: H - 6, "text-anchor": k === 0 ? "start" : k === labels.length - 1 ? "end" : "middle" }, axis)
      .textContent = fmtDate(pts[i][0]);
  });

  const up = pts[pts.length - 1][1] >= pts[0][1];
  const line = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
  el("path", { class: "area" + (up ? "" : " neg"), d: `${line}L${x(pts.length - 1)},${H - pad.b}L${x(0)},${H - pad.b}Z` }, svg);
  if (base.length === pts.length) {
    el("path", { class: "base", d: base.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join("") }, svg);
  }
  el("path", { class: "line" + (up ? "" : " neg"), d: line }, svg);

  // Fadenkreuz mit Wert
  const cross = el("line", { class: "cross", y1: pad.t, y2: H - pad.b, visibility: "hidden" }, svg);
  const dot = el("circle", { class: "dot", r: 4, visibility: "hidden" }, svg);
  const tip = document.createElement("div");
  tip.className = "tip"; tip.hidden = true; box.appendChild(tip);
  const head = document.createElement("b"), rest = document.createElement("span");
  tip.append(head, rest);
  const ccy = box.dataset.currency || "";
  function move(ev) {
    const r = svg.getBoundingClientRect();
    const px = (ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left;
    const i = Math.max(0, Math.min(pts.length - 1, Math.round(((px - pad.l) / (W - pad.l - pad.r)) * (pts.length - 1))));
    const cx = x(i), cy = y(pts[i][1]);
    cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", cx); dot.setAttribute("cy", cy); dot.setAttribute("visibility", "visible");
    head.textContent = `${ccy} ${fmtPrice(pts[i][1])}`;
    let text = fmtDate(pts[i][0]);
    if (base[i]) {
      const d = pts[i][1] - base[i][1];
      text += ` · ${d >= 0 ? "+" : ""}${fmt(d)} ${box.dataset.lBase}`;
    } else {
      const d = (pts[i][1] / pts[0][1] - 1) * 100;
      text += ` · ${d >= 0 ? "+" : ""}${d.toFixed(2)} %`;
    }
    rest.textContent = text;
    tip.hidden = false;
    const tw = tip.offsetWidth;
    tip.style.left = Math.max(0, Math.min(W - tw, cx - tw / 2)) + "px";
    tip.style.top = (cy > 70 ? cy - 56 : cy + 14) + "px";
  }
  function leave() {
    cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true;
  }
  svg.addEventListener("mousemove", move);
  svg.addEventListener("touchmove", move, { passive: true });
  svg.addEventListener("mouseleave", leave);
  svg.addEventListener("touchend", leave);
}

async function loadChart(box) {
  message(box, box.dataset.lLoading);
  try {
    const parts = box.dataset.parts ? `&teile=${encodeURIComponent(box.dataset.parts)}` : "";
    const r = await fetch(`${box.dataset.src}?range=${encodeURIComponent(box.dataset.range)}${parts}`, { credentials: "same-origin" });
    if (!r.ok) throw new Error(r.status);
    box._data = await r.json();
    drawChart(box, box._data);
  } catch (e) {
    message(box, box.dataset.lFailed);
  }
}

// Auswahl der Teile (Konten, Depots, Schulden): mehrere zugleich, mindestens einer; der Browser merkt sie sich.
// Steht vor dem ersten Laden, damit die Grafik gleich mit der gemerkten Auswahl kommt.
document.querySelectorAll("[data-chart-parts]").forEach((seg) => {
  const box = document.getElementById(seg.dataset.chartParts);
  const buttons = [...seg.querySelectorAll("button[data-part]")];
  const key = `fuenfliber-teile-${seg.dataset.chartParts}`;
  const apply = (on) => {
    buttons.forEach((b) => { const yes = on.includes(b.dataset.part); b.classList.toggle("on", yes); b.setAttribute("aria-pressed", yes ? "true" : "false"); });
    if (on.length === buttons.length) delete box.dataset.parts; else box.dataset.parts = on.join(",");
  };
  try {
    const stored = (localStorage.getItem(key) || "").split(",").filter((part) => buttons.some((b) => b.dataset.part === part));
    if (stored.length) apply(stored);
  } catch (e) { /* ohne Speicher gilt die Auswahl bis zum Neuladen */ }
  seg.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-part]");
    if (!b) return;
    const on = buttons.filter((other) => other.classList.contains("on") !== (other === b)).map((other) => other.dataset.part);
    if (!on.length) return;                       // der letzte Teil bleibt gewählt
    apply(on);
    try { localStorage.setItem(key, on.join(",")); } catch (err) { /* dito */ }
    loadChart(box);
  });
});
document.querySelectorAll(".chart[data-src]").forEach((box) => {
  loadChart(box);
  let timer;
  window.addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(() => box._data && drawChart(box, box._data), 150); });
});
document.querySelectorAll("[data-chart-range]").forEach((seg) => {
  seg.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-range]");
    if (!b) return;
    seg.querySelectorAll("button").forEach((other) => other.classList.toggle("on", other === b));
    const box = document.getElementById(seg.dataset.chartRange);
    box.dataset.range = b.dataset.range;
    loadChart(box);
  });
});

// --- Auftrag im Musterdepot: was er ungefähr kostet oder bringt ------------------
const tf = document.getElementById("trade-form");
if (tf) {
  const d = tf.dataset;
  const price = num(d.price), fx = num(d.fx), cash = num(d.cash), free = num(d.free);
  const fee = feeOf(d);
  const qty = tf.querySelector("#qty"), amount = tf.querySelector("#amount");
  const type = tf.querySelector("#order-type");
  const side = () => tf.querySelector("input[name=side]:checked").value;
  const execPrice = () => {
    const lim = num(tf.elements.limit_price.value), stop = num(tf.elements.stop_price.value);
    if (type.value === "limit" && lim > 0) return lim;
    if (type.value === "stop" && stop > 0) return stop;
    return price;
  };
  const update = () => {
    const t = type.value;
    tf.querySelectorAll(".only-limit").forEach((n) => (n.hidden = t !== "limit"));
    tf.querySelectorAll(".only-stop").forEach((n) => (n.hidden = t !== "stop"));
    tf.querySelectorAll(".only-pending").forEach((n) => (n.hidden = t === "market"));
    tf.querySelector(".for-amount").hidden = side() === "sell";
    const q = num(qty.value);
    const g = q > 0 && fx > 0 ? q * execPrice() * fx : NaN;
    const f = isNaN(g) ? NaN : fee(g);
    const buy = side() === "buy";
    const total = buy ? g + f : g - f;
    tf.querySelector("#est-gross").textContent = isNaN(g) ? "–" : `${d.currency} ${fmt(g)}`;
    tf.querySelector("#est-fee").textContent = isNaN(f) ? "–" : `${d.currency} ${fmt(f)}`;
    tf.querySelector("#est-label").textContent = (buy ? d.lDebit : d.lCredit) + (t !== "market" ? " " + d.lPending : "");
    tf.querySelector("#est-total").textContent = isNaN(total) ? "–" : `${d.currency} ${fmt(total)}`;
    let warn = "";
    if (buy && total > cash + 0.005) warn = d.lNoCash;
    if (!buy && q > free + 1e-9) warn = d.lNoQty;
    if (!(price > 0) || !(fx > 0)) warn = d.lNoQuote;
    const out = tf.querySelector("#est-warn");
    out.textContent = warn;
    out.classList.toggle("warn", !!warn);
    tf.querySelector("#submit").textContent = buy ? d.lBuy : d.lSell;
  };
  amount.addEventListener("input", () => {
    const a = num(amount.value), p = execPrice();
    if (a > 0 && p > 0 && fx > 0) {
      const q = (a - fee(a)) / (p * fx);      // die Gebühr abziehen, damit der Betrag ungefähr aufgeht
      qty.value = q >= 1 ? Math.floor(q * 1000) / 1000 : Number(q.toPrecision(6));
    }
    update();
  });
  tf.querySelector("#qty-max").addEventListener("click", () => {
    if (side() === "sell") qty.value = free;
    else {
      const p = execPrice();
      if (p > 0 && fx > 0) {
        let q = (cash - fee(cash)) / (p * fx);
        q = q >= 1 ? Math.floor(q) : Math.floor(q * 1e6) / 1e6;
        while (q > 0 && q * p * fx + fee(q * p * fx) > cash) q = q >= 1 ? q - 1 : Math.floor(q * 0.999 * 1e6) / 1e6;
        qty.value = Math.max(0, q);
      }
    }
    amount.value = "";
    update();
  });
  tf.addEventListener("input", (e) => { if (e.target !== amount) update(); });
  tf.addEventListener("change", update);
  update();
}

// --- Eintrag mit Datum: Felder je Art, Vorschlag für Kurs und Wechselkurs, Summe ---
const ef = document.getElementById("entry-form");
if (ef) {
  const d = ef.dataset;
  const $ = (id) => document.getElementById(id);
  const fee = feeOf(d);
  const kind = () => ef.querySelector("input[name=kind]:checked").value;
  // Was der Benutzer selbst eingetragen hat, überschreibt kein Vorschlag
  const touched = new Set(["en-price", "en-fx"].filter((id) => $(id).value && $(id).type !== "hidden"));
  ["en-price", "en-fx"].forEach((id) => $(id).addEventListener("input", () => touched.add(id)));

  const update = () => {
    const k = kind();
    ef.querySelectorAll("[data-for]").forEach((n) => {
      const on = n.dataset.for.split(" ").includes(k);
      n.hidden = !on;
      n.querySelectorAll("input").forEach((input) => { input.disabled = !on; });
      if (n.tagName === "LABEL" && n.querySelector("input")) n.querySelector("input").disabled = !on;
    });
    ["en-qty", "en-price"].forEach((id) => { $(id).required = k !== "dividend"; });
    $("en-gross").required = k === "dividend";
    const tax = num($("en-tax").value) || 0;
    let gross = NaN, f = 0, total = NaN, rule = false;
    if (k === "dividend") {
      gross = num($("en-gross").value);
      total = gross - tax;
    } else {
      const q = num($("en-qty").value), p = num($("en-price").value), fx = num($("en-fx").value);
      gross = q > 0 && p > 0 && fx > 0 ? Math.round(q * p * fx * 100) / 100 : NaN;
      const typed = $("en-fee").value.trim();
      rule = !typed && d.paper === "1";
      f = isNaN(gross) ? NaN : typed ? num(typed) : rule ? fee(gross) : 0;
      total = k === "buy" ? gross + f : gross - f - tax;
    }
    $("en-out-gross").textContent = isNaN(gross) ? "–" : `${d.currency} ${fmt(gross)}`;
    $("en-out-fee").textContent = isNaN(f) ? "–" : `${d.currency} ${fmt(f)}` + (rule && f ? ` (${d.lRule})` : "");
    $("en-out-label").textContent = k === "buy" ? d.lTotalBuy : k === "sell" ? d.lTotalSell : d.lTotalDividend;
    $("en-out-total").textContent = isNaN(total) ? "–" : `${d.currency} ${fmt(total)}`;
    const funding = ef.querySelector("input[name=funding]:checked");
    const short = k === "buy" && funding && funding.value === "cash" && total > num(d.cash) + 0.005;
    $("en-warn").textContent = short ? d.lNoCash : "";
    $("en-warn").classList.toggle("warn", short);
  };

  let seq = 0;
  async function suggest() {
    const day = $("en-day").value;
    if (!day || kind() === "dividend") return;
    const mine = ++seq, out = $("en-suggest");
    out.textContent = fill(d.lSearching, { day: fmtDate(day) });
    try {
      const r = await fetch(`${d.api}&tag=${day}`, { credentials: "same-origin" });
      const s = await r.json();
      if (mine !== seq) return;
      const parts = [];
      if (s.price) {
        if (!touched.has("en-price")) $("en-price").value = s.price >= 1 ? Math.round(s.price * 1e4) / 1e4 : Number(s.price.toPrecision(6));
        parts.push(fill(s.price_day !== day ? d.lCloseEarlier : d.lClose, { day: fmtDate(s.price_day), price: fmtPrice(s.price) }));
      } else parts.push(d.lNone);
      if (d.foreign === "1") {
        if (s.fx) {
          if (!touched.has("en-fx")) $("en-fx").value = Number(s.fx.toPrecision(6));
          parts.push(fill(d.lFx, { fx: s.fx.toFixed(4) }));
        } else parts.push(d.lFxNone);
      }
      const text = parts.join(" · ");
      out.textContent = text + (/[.!?]$/.test(text) ? " " : ". ") + d.lOwn;
    } catch (e) {
      if (mine === seq) out.textContent = d.lNone;
    }
    update();
  }
  $("en-day").addEventListener("change", suggest);
  ef.addEventListener("input", update);
  ef.addEventListener("change", update);
  update();
  if ($("en-day").value && !$("en-price").value) suggest();
}
