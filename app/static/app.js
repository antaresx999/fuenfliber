"use strict";
document.documentElement.classList.add("js");
// Fünfliber: Rückfragen vor dem Löschen, Rechte-Tabelle in der Benutzerverwaltung.

document.addEventListener("submit", (e) => {
  const form = e.target.closest("form[data-confirm]");
  if (form && !confirm(form.dataset.confirm)) e.preventDefault();
});

// Administratoren dürfen alles: Die Rechte je Modul sind dann ohne Wirkung und werden ausgegraut.
const role = document.querySelector("select[data-role]");
if (role) {
  const table = document.querySelector("[data-rights]");
  const note = document.querySelector("[data-admin-note]");
  const sync = () => {
    const admin = role.value === "admin";
    table.classList.toggle("off", admin);
    note.hidden = !admin;
  };
  role.addEventListener("change", sync);
  sync();
}

// Eine Auswahl, die gleich gilt: der Mandant in der Kopfzeile.
document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
  select.addEventListener("change", () => select.form.submit());
});

// Benutzerformular: Der Haken «arbeitet in …» klappt die Rechte des Mandanten auf und zu.
document.querySelectorAll("details.tenant-rights").forEach((box) => {
  const member = box.querySelector("input[data-member]");
  const sync = () => { box.open = member.checked; };
  member.addEventListener("change", sync);
  box.querySelector("summary").addEventListener("click", (e) => {
    if (!e.target.closest("label")) e.preventDefault();      // nur der Haken klappt auf
  });
});

// Das Benutzermenü schliesst sich bei einem Klick daneben.
document.addEventListener("click", (e) => {
  document.querySelectorAll("details.usermenu[open]").forEach((d) => {
    if (!d.contains(e.target)) d.removeAttribute("open");
  });
});

// Buchung erfassen: Währung neben dem Betrag, Art passend zur Richtung, Gegenkonto nur beim Übertrag.
const txForm = document.querySelector("form[data-tx-form]");
if (txForm) {
  const account = txForm.elements.account_id, type = txForm.elements.type, peer = txForm.elements.peer_account_id;
  const currencyOf = (select) => (select && select.selectedOptions[0] && select.selectedOptions[0].dataset.currency) || "";
  const sync = () => {
    txForm.querySelector("[data-currency]").textContent = currencyOf(account);
    const block = txForm.querySelector("[data-transfer]");
    if (!block) return;
    block.hidden = type.value !== "transfer";
    const other = block.hidden ? "" : currencyOf(peer);
    const differs = other !== "" && other !== currencyOf(account);
    txForm.querySelector("[data-peer-amount]").hidden = !differs;
    txForm.querySelector("[data-peer-currency]").textContent = other;
  };
  txForm.addEventListener("change", (e) => {
    // Wer die Richtung wechselt, meint bei «Ausgabe» und «Sonstige Einnahme» auch die andere Art
    if (e.target.name === "direction") {
      if (e.target.value === "in" && type.value === "expense") type.value = "income";
      if (e.target.value === "out" && (type.value === "income" || type.value === "salary")) type.value = "expense";
    }
    if (e.target.name === "type" && (type.value === "salary" || type.value === "income")) txForm.elements.direction.value = "in";
    sync();
  });
  sync();
}

// Konto: Die Liste der Personen gibt es nur beim privaten Konto.
const sharing = document.querySelector("[data-sharing]");
if (sharing) {
  sharing.addEventListener("change", () => {
    sharing.querySelector("[data-owners]").hidden = sharing.querySelector("input[name=sharing]:checked").value !== "private";
  });
}

// Konto: Ein Unterkonto übernimmt Institut, IBAN, Eigentümer und Sichtbarkeit vom Hauptkonto – die Felder entfallen.
const parentPick = document.querySelector("select[data-parent]");
if (parentPick) {
  const sync = () => document.querySelectorAll("[data-own]").forEach((el) => { el.hidden = parentPick.value !== ""; });
  parentPick.addEventListener("change", sync);
  sync();
}

// Buchungsliste: mehrere Buchungen ankreuzen (mit der Umschalttaste einen ganzen Bereich) und zusammen löschen.
const bulk = document.querySelector("form[data-bulk]");
if (bulk) {
  const boxes = [...bulk.querySelectorAll("input[name=tx]")];
  const all = bulk.querySelector("[data-check-all]"), button = bulk.querySelector("[data-bulk-button]");
  let last = null;
  const sync = () => {
    const n = boxes.filter((b) => b.checked).length;
    button.disabled = n === 0;
    button.textContent = n ? `${button.dataset.label} (${n})` : button.dataset.label;
    all.checked = n > 0 && n === boxes.length;
    all.indeterminate = n > 0 && n < boxes.length;
  };
  all.addEventListener("change", () => { boxes.forEach((b) => { b.checked = all.checked; }); sync(); });
  bulk.addEventListener("click", (e) => {
    const at = boxes.indexOf(e.target);
    if (at < 0) return;
    if (e.shiftKey && last !== null) {
      for (let i = Math.min(at, last); i <= Math.max(at, last); i++) boxes[i].checked = e.target.checked;
    }
    last = at;
    sync();
  });
  window.addEventListener("pageshow", sync);     // der Browser merkt sich Häkchen beim Zurückblättern
  sync();
}

// Vorschläge des Sprachmodells: ankreuzen, übernehmen oder verwerfen. Wer in einer Zeile Art oder Kategorie
// ändert, meint diese Zeile – sie wird gleich angekreuzt.
document.querySelectorAll("form[data-picks]").forEach((form) => {
  const boxes = [...form.querySelectorAll("input[name=pick]")];
  const all = form.querySelector("[data-check-all]"), buttons = [...form.querySelectorAll("button[name=decision]")];
  const sync = () => {
    const n = boxes.filter((b) => b.checked).length;
    buttons.forEach((b) => { b.disabled = n === 0; });
    all.checked = n > 0 && n === boxes.length;
    all.indeterminate = n > 0 && n < boxes.length;
  };
  all.addEventListener("change", () => { boxes.forEach((b) => { b.checked = all.checked; }); sync(); });
  form.addEventListener("change", (e) => {
    if (e.target.tagName === "SELECT") e.target.closest("tr").querySelector("input[name=pick]").checked = true;
    sync();
  });
  window.addEventListener("pageshow", sync);
  sync();
});

// Kredit: Die Angaben zum Ansparen gibt es nur, wenn Zins und Rückzahlung getrennt laufen.
const loanMode = document.querySelector("select[data-loan-mode]");
if (loanMode) {
  const sync = () => document.querySelectorAll("[data-separate]").forEach((el) => { el.hidden = loanMode.value !== "separate"; });
  loanMode.addEventListener("change", sync);
  sync();
}

// Hypothek: Teilhypotheken gibt es nur bei dieser Art. Sind Teile eingetragen, ergeben sich Kredithöhe und Zinssatz
// aus den Teilen, die heute laufen: Die beiden Felder zeigen Summe und gewichteten Schnitt und lassen sich nicht
// mehr von Hand ändern. Massgebend ist, was der Server beim Speichern rechnet.
const loanKind = document.querySelector("select[data-loan-kind]");
const partsBox = document.querySelector("[data-mortgage]");
if (loanKind && partsBox) {
  const total = document.querySelector("input[data-parts-sum]");
  const rate = document.querySelector("input[data-parts-rate]");
  const number = (text) => {
    const value = parseFloat(String(text).replace(/['’\s]/g, "").replace(",", "."));
    return Number.isFinite(value) ? value : 0;
  };
  const sync = () => {
    const mortgage = loanKind.value === "mortgage";
    partsBox.hidden = !mortgage;
    const column = (name) => [...partsBox.querySelectorAll("input[name=part_" + name + "]")].map((el) => el.value);
    const now = new Date();
    const today = [now.getFullYear(), String(now.getMonth() + 1).padStart(2, "0"), String(now.getDate()).padStart(2, "0")].join("-");
    const starts = column("start_on");
    const ends = column("end_on");
    const all = column("amount").map(number);
    const runs = all.map((amount, i) => amount > 0 && (!starts[i] || starts[i] <= today) && (!ends[i] || ends[i] >= today));
    const amounts = all.map((amount, i) => (runs[i] || !runs.includes(true) ? amount : 0));
    const rates = column("rate").map(number);
    const sum = amounts.reduce((a, b) => a + b, 0);
    const derived = mortgage && sum > 0;
    total.readOnly = rate.readOnly = derived;
    total.required = !derived;
    if (derived) {
      total.value = sum.toFixed(2);
      rate.value = String(Math.round(amounts.reduce((a, b, i) => a + b * rates[i], 0) / sum * 1000) / 1000);
    }
  };
  loanKind.addEventListener("change", sync);
  partsBox.addEventListener("input", sync);
  partsBox.addEventListener("change", sync);
  sync();
}

// Aufklappbare Bereiche merken sich, ob sie offen waren (in diesem Browser).
document.querySelectorAll("details[data-remember]").forEach((box) => {
  const key = "offen-" + box.dataset.remember;
  try {
    const stored = localStorage.getItem(key);
    if (stored !== null) box.open = stored === "1";
  } catch (e) { /* ohne Speicher gilt die Vorgabe */ }
  box.addEventListener("toggle", () => { try { localStorage.setItem(key, box.open ? "1" : "0"); } catch (e) { /* dito */ } });
});

// Kacheln in eine neue Reihenfolge ziehen: Beim Loslassen geht die ganze Reihenfolge des Bereichs an den Server.
document.querySelectorAll("form[data-sortable]").forEach((form) => {
  let dragged = null;
  const tiles = () => [...form.querySelectorAll("[data-id]")];
  tiles().forEach((tile) => {
    tile.draggable = true;
    tile.addEventListener("dragstart", (e) => { dragged = tile; tile.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
    tile.addEventListener("dragend", () => { tile.classList.remove("dragging"); dragged = null; });
    tile.addEventListener("dragover", (e) => {
      if (!dragged || dragged === tile) return;
      e.preventDefault();
      const box = tile.getBoundingClientRect();
      const after = (e.clientY - box.top) / box.height > 0.5 || (e.clientX - box.left) / box.width > 0.5;
      form.insertBefore(dragged, after ? tile.nextSibling : tile);
    });
  });
  const before = tiles().map((t) => t.dataset.id).join(",");
  form.addEventListener("drop", (e) => {
    e.preventDefault();
    const order = tiles().map((t) => t.dataset.id).join(",");
    if (order === before) return;
    const field = form.elements.order;
    field.disabled = false;
    field.value = order;
    form.submit();
  });
});

// Controlling, Buchungen nach Eigentümer: Filter wirken sofort; Zeilen lassen sich auf- und zuklappen. Welche
// Eigentümer und Zeilen offen sind, merkt sich der Browser bis zum Schliessen des Fensters.
document.querySelectorAll("form[data-auto]").forEach((form) => {
  form.addEventListener("change", () => form.submit());
});
// Die Kontenauswahl daneben schliesst sich bei einem Klick ausserhalb.
document.addEventListener("click", (e) => {
  document.querySelectorAll("details.ov-accounts[open]").forEach((d) => {
    if (!d.contains(e.target)) d.removeAttribute("open");
  });
});
// Tabellenzeilen auf- und zuklappen: Eine Zeile hängt über data-parent an der Zeile mit diesem data-key; ihr Knopf
// .tw klappt, was unter ihr hängt.
const rowTree = (box) => {
  const rows = [...box.querySelectorAll("tr[data-key], tr[data-parent]")];
  const kids = (key) => (key ? rows.filter((r) => r.dataset.parent === key) : []);
  const button = (row) => row.querySelector("button.tw");
  const isOpen = (row) => { const b = button(row); return !!b && b.getAttribute("aria-expanded") === "true"; };
  const show = (row, visible) => {            // zeigt eine Zeile und, soweit aufgeklappt, was unter ihr hängt
    row.hidden = !visible;
    kids(row.dataset.key).forEach((k) => show(k, visible && isOpen(row)));
  };
  const set = (row, open) => {
    const b = button(row);
    if (!b) return;
    b.setAttribute("aria-expanded", open ? "true" : "false");
    kids(row.dataset.key).forEach((k) => show(k, open && !row.hidden));
  };
  return { rows, set, isOpen, folds: () => rows.filter(button) };
};
document.querySelectorAll("details[data-ov]").forEach((box) => {
  const store = "ov-" + box.dataset.ov;
  let state = {};
  try { state = JSON.parse(sessionStorage.getItem(store)) || {}; } catch (e) { state = {}; }
  const save = () => { try { sessionStorage.setItem(store, JSON.stringify(state)); } catch (e) { /* ohne Speicher eben nicht */ } };
  const { rows, set, isOpen } = rowTree(box);
  const keys = () => rows.filter(isOpen).map((r) => r.dataset.key);
  if (state.rows) rows.forEach((r) => set(r, state.rows.includes(r.dataset.key)));
  if (typeof state.open === "boolean") box.open = state.open;
  box.addEventListener("toggle", () => { state.open = box.open; save(); });
  box.addEventListener("click", (e) => {
    const toggle = e.target.closest("button.tw"), all = e.target.closest("[data-ov-all]");
    if (toggle) set(toggle.closest("tr"), toggle.getAttribute("aria-expanded") !== "true");
    else if (all) rows.forEach((r) => set(r, all.dataset.ovAll === "1"));
    else return;
    state.rows = keys();
    save();
  });
});

// Budget: Blöcke und Gruppen zuklappen. Was zu ist, merkt sich der Browser – für alle Jahre gleich; darum bleibt
// stehen, was auf dieser Seite gar nicht vorkommt.
document.querySelectorAll("[data-fold]").forEach((box) => {
  const store = "zu-" + box.dataset.fold, tree = rowTree(box);
  let closed = [];
  try { closed = JSON.parse(localStorage.getItem(store)) || []; } catch (e) { closed = []; }
  if (!Array.isArray(closed)) closed = [];
  tree.folds().forEach((r) => { if (closed.includes(r.dataset.key)) tree.set(r, false); });
  box.addEventListener("click", (e) => {
    const toggle = e.target.closest("button.tw"), all = e.target.closest("[data-fold-all]");
    if (toggle) tree.set(toggle.closest("tr"), toggle.getAttribute("aria-expanded") !== "true");
    else if (all) tree.folds().forEach((r) => tree.set(r, all.dataset.foldAll === "1"));
    else return;
    const here = tree.folds().map((r) => r.dataset.key);
    closed = closed.filter((k) => !here.includes(k)).concat(tree.folds().filter((r) => !tree.isOpen(r)).map((r) => r.dataset.key));
    try { localStorage.setItem(store, JSON.stringify(closed)); } catch (e) { /* ohne Speicher eben nicht */ }
  });
});

// Budget und Kategorien: Nach einem Eingriff, der die Seite neu lädt (verschieben, löschen, Anmerkung), steht man
// wieder dort, wo man war.
const budgetArea = document.querySelector("[data-fold=budget]");
const SCROLL = "stelle";
const keepPlace = () => {
  try { sessionStorage.setItem(SCROLL, JSON.stringify([Date.now(), window.scrollY, location.pathname])); } catch (e) { /* dann eben oben */ }
};
try {
  const [at, y, path] = JSON.parse(sessionStorage.getItem(SCROLL)) || [];
  sessionStorage.removeItem(SCROLL);
  if (at && Date.now() - at < 8000 && path === location.pathname) window.scrollTo(0, y);
} catch (e) { /* dito */ }
document.addEventListener("submit", (e) => { if (!e.defaultPrevented && e.target.closest(".row-tools, [data-keep]")) keepPlace(); });

// Budget: Anmerkungen wie in einer Tabellenkalkulation. Ein Klick in die Spalte «Anmerkungen» öffnet die Anmerkung
// zur Zeile, ein Doppelklick auf ein Monatsfeld die zu diesem Feld; ein Feld mit markierter Ecke öffnet sich schon
// beim einfachen Klick. Im Fenster lässt sich zwischen der Zeile und ihren Monaten wechseln.
const noteDialog = document.querySelector("dialog[data-note-dialog]");
if (noteDialog && noteDialog.showModal) {
  const form = noteDialog.querySelector("form"), write = noteDialog.hasAttribute("data-write");
  const title = noteDialog.querySelector("[data-note-title]"), by = noteDialog.querySelector("[data-note-by]");
  const remove = noteDialog.querySelector("[data-note-delete]");
  let current = null;
  const cellOf = (month) => (month ? current.cells[month] : current.querySelector("td.note"));
  const load = () => {                          // zeigt, was zur Zeile oder zum gewählten Monat schon steht
    const cell = cellOf(Number(form.elements.month.value));
    form.elements.text.value = (cell && cell.dataset.note) || "";
    by.textContent = (cell && cell.dataset.by) || "";
    if (remove) remove.hidden = !(cell && cell.dataset.note);
  };
  const open = (row, month) => {
    current = row;
    form.elements.row.value = row.dataset.row;
    title.textContent = row.dataset.label;
    form.elements.month.value = String(month);
    load();
    noteDialog.showModal();
    if (write) form.elements.text.focus();
  };
  const target = (e) => {
    const node = e.target.nodeType === 1 ? e.target : e.target.parentElement;
    const cell = node && node.closest("td"), row = cell && cell.closest("tr[data-row]");
    return row && !node.closest("a, button, form") ? [cell, row] : [null, null];
  };
  budgetArea.addEventListener("click", (e) => {
    const [cell, row] = target(e);
    if (!cell) return;
    if (cell.matches("td.note")) { if (write || cell.dataset.note) open(row, 0); }
    else if (cell.dataset.note && cell.cellIndex >= 1 && cell.cellIndex <= 12) open(row, cell.cellIndex);
  });
  budgetArea.addEventListener("dblclick", (e) => {
    const [cell, row] = target(e);
    if (cell && write && cell.cellIndex >= 1 && cell.cellIndex <= 12 && !noteDialog.open) open(row, cell.cellIndex);
  });
  form.elements.month.addEventListener("change", load);
  noteDialog.querySelector("[data-note-close]").addEventListener("click", () => noteDialog.close());
  noteDialog.addEventListener("click", (e) => { if (e.target === noteDialog) noteDialog.close(); });   // Klick daneben
}

// Budget: Zeilen mit der Maus an einen anderen Platz ziehen – innerhalb ihres Blocks, in eine andere Gruppe oder in
// einen anderen Block – und die Blöcke des Rasters in eine andere Reihenfolge. Während des Ziehens rückt die Zeile
// schon an ihren Platz; beim Loslassen geht er an den Server. Wer abbricht, findet alles wie zuvor.
const moveForm = document.querySelector("form[data-budget-move]");
if (moveForm) {
  const area = moveForm.closest("[data-fold]"), blocksForm = area.querySelector("form[data-budget-blocks]");
  area.querySelectorAll("tr.line[data-line], tr.block[data-drag]").forEach((row) => { row.draggable = true; });
  const element = (node) => (node && node.nodeType === 1 ? node : node && node.parentElement);
  const HEAD = "tr.group, tr.block";
  const where = (row) => {                      // Block, Gruppe und die Zeilen dieser Gruppe in ihrer Reihenfolge
    let head = row.previousElementSibling;
    while (head && !head.matches(HEAD)) head = head.previousElementSibling;
    const ids = [];
    for (let r = head ? head.nextElementSibling : null; r && !r.matches(HEAD); r = r.nextElementSibling) {
      if (r.dataset.line) ids.push(r.dataset.line);
    }
    return [row.closest("tbody[data-block]").dataset.block, head && head.matches("tr.group") ? head.dataset.group : "", ids.join(",")];
  };
  const bodies = () => [...area.querySelectorAll("tbody[data-block]")].filter((b) => b.querySelector("tr.block[data-drag]"));
  const state = () => (line ? where(line).join("|") : bodies().map((b) => b.dataset.block).join(","));
  let line = null, block = null, moved = null, origin = null, before = "", dropped = false;
  area.addEventListener("dragstart", (e) => {
    const row = element(e.target).closest("tr[draggable=true]");
    if (!row) return;
    line = row.matches("tr.line") ? row : null;
    block = line ? null : row.closest("tbody");
    moved = line || block;
    origin = [moved.parentNode, moved.nextSibling];
    before = state();
    dropped = false;
    moved.classList.add("dragging");
    if (e.dataTransfer) { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", ""); }
  });
  area.addEventListener("dragover", (e) => {
    if (!moved) return;
    const target = element(e.target);
    if (line) {
      const over = target.closest("tbody[data-block] > tr");
      if (!over) return;
      e.preventDefault();
      if (over === line) return;
      let ref;                                  // die Zeile, vor der die gezogene landet
      if (over.matches("tr.block")) {
        const actual = over.nextElementSibling;
        ref = actual && actual.matches("tr.block-actual") ? actual.nextSibling : over.nextSibling;
      } else if (over.matches("tr.block-actual, tr.group")) {
        ref = over.nextSibling;
      } else {
        const box = over.getBoundingClientRect();
        ref = (e.clientY - box.top) / box.height > 0.5 ? over.nextSibling : over;
      }
      if (ref !== line && ref !== line.nextSibling) over.parentNode.insertBefore(line, ref);
    } else {
      const over = target.closest("tbody[data-block]");
      if (!over || over.parentNode !== block.parentNode || !over.querySelector("tr.block[data-drag]")) return;
      e.preventDefault();
      if (over === block) return;
      const box = over.getBoundingClientRect();
      const ref = (e.clientY - box.top) / box.height > 0.5 ? over.nextSibling : over;
      if (ref !== block && ref !== block.nextSibling) over.parentNode.insertBefore(block, ref);
    }
  });
  area.addEventListener("drop", (e) => {
    if (!moved) return;
    e.preventDefault();
    if (state() === before) return;
    dropped = true;
    keepPlace();
    if (line) {
      const [key, grp, ids] = where(line);
      moveForm.elements.line.value = line.dataset.line;
      moveForm.elements.block.value = key;
      moveForm.elements.grp.value = grp;
      moveForm.elements.order.value = ids;
      moveForm.submit();
    } else {
      blocksForm.elements.order.value = bodies().map((b) => b.dataset.block).join(",");
      blocksForm.submit();
    }
  });
  area.addEventListener("dragend", () => {
    if (!moved) return;
    moved.classList.remove("dragging");
    if (!dropped) origin[0].insertBefore(moved, origin[1]);
    line = block = moved = origin = null;
  });
}

// Budgetzeile: «+» neben der Auswahl der Gruppe öffnet das Feld für eine neue; wieder zu, ist es auch wieder leer.
const grpAdd = document.querySelector("[data-grp-add]");
if (grpAdd) {
  const box = document.querySelector("[data-grp-new]"), field = box.querySelector("input[name=grp_new]");
  const sync = () => grpAdd.setAttribute("aria-expanded", box.classList.contains("open") ? "true" : "false");
  grpAdd.addEventListener("click", () => {
    if (box.classList.toggle("open")) field.focus(); else field.value = "";
    sync();
  });
  sync();
}

// Kategorien: Der Stift öffnet das Feld zum Umbenennen (bei einer Kategorie auch die Wahl der Gruppe). Mit der Maus
// lassen sich Gruppen in eine andere Reihenfolge ziehen und Kategorien an einen anderen Platz – auch in eine andere
// Gruppe. Beim Loslassen geht der neue Platz an den Server.
const catForm = document.querySelector("form[data-cat-move]");
if (catForm) {
  const table = document.querySelector("table.cats");
  const rows = () => [...table.querySelectorAll("tr[data-cat]")];
  rows().forEach((row) => { row.draggable = true; });
  table.addEventListener("click", (e) => {
    const button = e.target.closest("[data-cat-edit]");
    if (!button) return;
    const row = button.closest("tr"), open = row.classList.toggle("editing");
    button.setAttribute("aria-expanded", open ? "true" : "false");
    row.draggable = !open;                      // im offenen Feld soll die Maus Text markieren, nicht die Zeile ziehen
    if (open) row.querySelector(".cat-edit input[name=name]").select();
  });
  const element = (node) => (node && node.nodeType === 1 ? node : node && node.parentElement);
  const kids = (body) => [...body.querySelectorAll("tr.cat-child")].map((r) => r.dataset.cat).join(",");
  const groups = () => [...table.tBodies].map((b) => b.dataset.group).join(",");
  let row = null, body = null, moved = null, origin = null, before = "", dropped = false;
  const state = () => (row ? row.closest("tbody").dataset.group + ":" + kids(row.closest("tbody")) : groups());
  table.addEventListener("dragstart", (e) => {
    const start = element(e.target).closest("tr[draggable=true]");
    if (!start) return;
    row = start.matches("tr.cat-child") ? start : null;
    body = row ? null : start.closest("tbody");
    moved = row || body;
    origin = [moved.parentNode, moved.nextSibling];
    before = state();
    dropped = false;
    moved.classList.add("dragging");
    if (e.dataTransfer) { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", ""); }
  });
  table.addEventListener("dragover", (e) => {
    if (!moved) return;
    const over = element(e.target).closest(row ? "tbody[data-group] > tr" : "tbody[data-group]");
    if (!over) return;
    e.preventDefault();
    if (over === moved) return;
    const box = over.getBoundingClientRect();
    const after = row && over.matches("tr.cat-group") ? true : (e.clientY - box.top) / box.height > 0.5;
    const ref = after ? over.nextSibling : over;
    if (ref !== moved && ref !== moved.nextSibling) over.parentNode.insertBefore(moved, ref);
  });
  table.addEventListener("drop", (e) => {
    if (!moved) return;
    e.preventDefault();
    if (state() === before) return;
    dropped = true;
    keepPlace();
    catForm.elements.id.value = row ? row.dataset.cat : body.dataset.group;
    catForm.elements.parent.value = row ? row.closest("tbody").dataset.group : "";
    catForm.elements.order.value = row ? kids(row.closest("tbody")) : groups();
    catForm.submit();
  });
  table.addEventListener("dragend", () => {
    if (!moved) return;
    moved.classList.remove("dragging");
    if (!dropped) origin[0].insertBefore(moved, origin[1]);
    row = body = moved = origin = null;
  });
}
