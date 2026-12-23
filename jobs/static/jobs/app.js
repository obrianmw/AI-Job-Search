const $$ = (q, el = document) => [...el.querySelectorAll(q)];

// Light, dark, or the same as this device. Remembered in this browser.
const root = document.documentElement, themes = $$("[data-theme-set]");
const showTheme = () => themes.forEach(b => b.setAttribute("aria-pressed", b.dataset.themeSet === (root.dataset.theme || "")));
themes.forEach(b => b.addEventListener("click", () => {
  const t = b.dataset.themeSet;
  if (t) root.dataset.theme = t; else delete root.dataset.theme;
  try { t ? localStorage.setItem("theme", t) : localStorage.removeItem("theme"); } catch { /* Not remembered in private windows. */ }
  showTheme();
}));
if (themes.length) { themes[0].parentElement.hidden = false; showTheme(); }

// Questions and warnings in the system's own design. Resolves to true when the person goes ahead.
const popup = document.createElement("dialog");
popup.className = "popup";
popup.innerHTML = '<form method="dialog"><h2 id="popup-title"></h2><p id="popup-text"></p><div class="pair"><button class="btn" value="" autofocus></button><button class="btn" value="yes"></button></div></form>';
popup.setAttribute("aria-labelledby", "popup-title");
popup.setAttribute("aria-describedby", "popup-text");
document.body.append(popup);
popup.addEventListener("click", e => { if (e.target === popup) popup.close(""); });
function question(text, yes, no = "Cancel") {
  const [, title, more] = text.match(/^(.*?\?)\s+(.+)$/s) || [text, text, ""];
  const [stay, go] = $$("button", popup), p = popup.querySelector("p");
  popup.querySelector("h2").textContent = title;
  p.textContent = more; p.hidden = !more;
  stay.textContent = no; go.textContent = yes;
  go.className = `btn ${/delete|remove|disconnect|leave/i.test(yes) ? "danger" : "primary"}`;
  popup.returnValue = "";
  popup.showModal();
  return new Promise(done => popup.addEventListener("close", () => done(popup.returnValue === "yes"), { once: true }));
}

// What is wrong with a field, said under it instead of in the browser's own bubble.
function complaint(el) {
  const v = el.validity, email = el.type === "email";
  if (v.badInput) return "Enter a number.";
  if (v.valueMissing) return el.type === "file" ? "Choose a file." : el.type === "checkbox" ? "Tick this box to go on." : el.type === "radio" || el.tagName === "SELECT" ? "Choose one." : email ? "Enter an email address." : "Fill this in.";
  if (v.typeMismatch && email) return "Enter a full email address, such as name@example.com.";
  if (v.rangeUnderflow || v.rangeOverflow) return el.min && el.max ? `Enter a number from ${el.min} to ${el.max}.` : el.validationMessage;
  return v.stepMismatch ? "Enter a whole number." : el.validationMessage;
}
const fieldPlace = el => (el.type === "radio" && el.closest(".choices")) || el.closest(".join, .pick") || el;
function clearProblem(el) {
  const next = fieldPlace(el).nextElementSibling;
  if (next?.classList.contains("problem")) next.remove();
  (el.type === "radio" ? $$(`[name="${el.name}"]`, el.form) : [el]).forEach(x => { x.removeAttribute("aria-invalid"); x.removeAttribute("aria-describedby"); });
}
let firstWrong = null, problems = 0;
document.addEventListener("invalid", e => {
  const el = e.target;
  e.preventDefault();
  clearProblem(el);
  const note = document.createElement("span");
  note.className = "problem"; note.id = `problem-${++problems}`; note.textContent = complaint(el);
  fieldPlace(el).after(note);
  el.setAttribute("aria-invalid", "true"); el.setAttribute("aria-describedby", note.id);
  for (let d = el.closest("details"); d; d = d.parentElement.closest("details")) d.open = true;
  if (!firstWrong) { firstWrong = el; setTimeout(() => { firstWrong.focus(); firstWrong.scrollIntoView({ block: "center" }); firstWrong = null; }); }
}, true);
["input", "change"].forEach(n => document.addEventListener(n, e => { if (e.target.hasAttribute?.("aria-invalid") || e.target.type === "radio") clearProblem(e.target); }));

// Unsaved edits stop the page from refreshing itself or closing without a warning.
const hold = document.querySelector("[data-hold]");
let dirty = hold?.dataset.hold === "dirty";
$$("textarea, input:not([type=hidden])").forEach(el => el.addEventListener("input", () => { if (!el.closest(".filters")) dirty = true; }));
// Quick apply shows the employer check without reloading, so nothing typed is lost.
let check = document.getElementById("employer-check");
async function showCheck(options) {
  const r = await fetch(check.dataset.url, options);
  if (!r.ok || r.redirected) return;
  const box = document.createElement("template");
  box.innerHTML = await r.text();
  const next = box.content.getElementById("employer-check");
  if (next && next.dataset.state !== check.dataset.state) {
    check.replaceWith(next); check = next;
    if (check.dataset.state === "warning") { $$("[name=files]").forEach(x => (x.checked = false)); document.getElementById("ticked")?.remove(); }
  }
}
let agreed = false;
document.addEventListener("submit", e => {
  if (e.target.method === "dialog") return;
  if ("inPlace" in e.target.dataset) {
    e.preventDefault();
    showCheck({ method: "POST", body: new FormData(e.target), headers: { "X-In-Place": "1" } });
    return;
  }
  const ask = e.submitter?.dataset.ask || e.target.dataset.confirm;
  if (ask && !agreed) {
    e.preventDefault();
    const { target: form, submitter } = e;
    question(ask, submitter?.textContent.trim() || "Continue").then(yes => {
      if (!yes) return;
      agreed = true;
      form.requestSubmit(submitter);
      agreed = false;
    });
    return;
  }
  dirty = false;
});
// Browsers only allow their own message when a tab is closed or reloaded. Links inside the system ask in its own design.
let leaving = false;
const leave = () => { leaving = true; setTimeout(() => (leaving = false), 3000); };
addEventListener("beforeunload", e => { if (dirty && !leaving) e.preventDefault(); });
document.addEventListener("click", e => {
  const a = e.target.closest("a[href]");
  if (!a || !dirty || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || a.target === "_blank" || !a.protocol.startsWith("http")) return;
  if (a.hash && a.href.split("#")[0] === location.href.split("#")[0]) return;
  if (a.pathname.includes("/download/")) { leave(); return; }  // A file is saved and the page stays.
  e.preventDefault();
  question("Leave without saving? What you've changed on this page will be lost.", "Leave", "Stay").then(yes => { if (yes) { leave(); location.assign(a.href); } });
});

$$(".filters select, [data-submit]").forEach(el => el.addEventListener("change", () => el.form.requestSubmit()));

document.addEventListener("click", async e => {
  const b = e.target.closest("button");
  if (!b) return;
  if ("add" in b.dataset) {
    const box = b.closest("[data-section]");
    const rows = box.querySelector("[data-rows]");
    rows.append(box.querySelector("template").content.cloneNode(true));
    rows.lastElementChild.querySelector("input")?.focus();
    dirty = true;
  }
  if ("remove" in b.dataset) { b.closest(".row").remove(); dirty = true; }
  if (b.dataset.address) {
    const to = document.getElementById("to");
    to.value = [to.value.trim().replace(/[,;]$/, ""), b.dataset.address].filter(Boolean).join(", ");
    b.remove(); dirty = true;
  }
  if (b.dataset.copy) {
    await navigator.clipboard.writeText(document.getElementById(b.dataset.copy).value);
    b.textContent = "Copied";
    setTimeout(() => (b.textContent = "Copy"), 1500);
  }
});

// Long adverts start folded, so what follows stays within reach.
$$("[data-unfold]").forEach(b => {
  const box = document.getElementById(b.dataset.unfold), label = b.textContent;
  if (box.offsetHeight < 640) return;
  const set = open => { box.classList.toggle("folded", !open); b.setAttribute("aria-expanded", open); b.textContent = open ? "Show less" : label; };
  set(false); b.hidden = false;
  b.addEventListener("click", () => { const open = b.getAttribute("aria-expanded") !== "true"; set(open); if (!open) document.getElementById("advert").scrollIntoView(); });
});

// Remember which of the lower sections are open, and open the one a link points to.
const kept = () => { try { return JSON.parse(localStorage.getItem("open")) || {}; } catch { return {}; } };
$$("[data-keep]").forEach(d => {
  const id = d.parentElement.id;
  if (kept()[id]) d.open = true;
  d.addEventListener("toggle", () => { try { localStorage.setItem("open", JSON.stringify({ ...kept(), [id]: d.open })); } catch { /* Not remembered in private windows. */ } });
});
const openTarget = () => { const d = location.hash && document.getElementById(location.hash.slice(1))?.querySelector(":scope > details"); if (d) { d.open = true; d.scrollIntoView(); } };
addEventListener("hashchange", openTarget); openTarget();

$$("[data-drop]").forEach(zone => {
  const input = zone.querySelector("input"), names = zone.querySelector("[data-names]"), first = names.textContent;
  const show = () => { names.textContent = [...input.files].map(f => f.name).join(", ") || first; };
  input.addEventListener("change", show);
  ["dragenter", "dragover"].forEach(n => zone.addEventListener(n, e => { e.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach(n => zone.addEventListener(n, e => { e.preventDefault(); zone.classList.remove("over"); }));
  zone.addEventListener("drop", e => { input.files = e.dataTransfer.files; dirty = true; show(); });
});

// Follow the agents: reload when they finish, or offer to when something is being edited.
const { pulse, working } = document.body.dataset;
const badge = document.getElementById("working"), text = document.getElementById("working-text"), fresh = document.getElementById("fresh");
let mark = null, busy = +working > 0;
async function follow() {
  try {
    const checking = check?.dataset.state === "checking";
    if (checking) await showCheck();
    const now = await (await fetch(pulse)).json();
    badge.hidden = !now.working;
    text.textContent = `${now.working} working`;
    if (!checking && (mark !== null && now.mark !== mark || busy && !now.working)) {
      const editing = dirty || hold || popup.open || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
      if (editing || !["/", "/add", "/profile", "/settings", "/activity"].includes(location.pathname) && now.working) fresh.hidden = false;
      else return location.reload();
    }
    mark = now.mark; busy = now.working > 0;
  } catch { /* The system was stopped; try again later. */ }
  setTimeout(follow, busy ? 2500 : 8000);
}
fresh.href = location.href;
follow();

// Show only what the chosen AI service needs.
$$("[data-services]").forEach(form => {
  const show = () => {
    const now = form.querySelector("[name=service]:checked")?.value;
    $$("[data-for]", form).forEach(el => (el.hidden = !el.dataset.for.split(" ").includes(now)));
    form.querySelector("[name=url]").required = now === "other";
  };
  form.addEventListener("change", show); show();
});
