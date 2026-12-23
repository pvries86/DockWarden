// Saves every setting as soon as it is changed. Without JavaScript the page has normal save buttons.
"use strict";
const REFRESH = ["MODE", "NTFY_URL", "NTFY_TOPIC", "NTFY_TOKEN", "CLAUDE_TOKEN"]; // these change other parts of the page
const timers = new Map();
let queue = Promise.resolve();

function show(el, error) {
  const box = el.closest(".ctl"), field = el.closest(".field, .rules");
  let bad = field.querySelector(".bad");
  if (error) {
    if (!bad) field.append(bad = Object.assign(document.createElement("strong"), { className: "bad", role: "alert" }));
    bad.textContent = error.startsWith("Not saved") ? error : "Not saved. " + error;
    el.setAttribute("aria-invalid", "true");
    return;
  }
  bad?.remove();
  el.removeAttribute("aria-invalid");
  box.querySelector(".saved")?.remove();
  const note = Object.assign(document.createElement("span"), { className: "saved", role: "status", textContent: "Saved" });
  box.append(note);
  el.classList.remove("glow");
  void el.offsetWidth; // restart the animation
  el.classList.add("glow");
  setTimeout(() => { note.remove(); el.classList.remove("glow"); }, 2200);
}

async function refresh() {
  const page = new DOMParser().parseFromString(await (await fetch("/settings")).text(), "text/html");
  const parts = ["#try", ".top .shadow"];
  for (const part of parts) {
    const now = document.querySelector(part), next = page.querySelector(part);
    if (now && next) now.replaceWith(next); else if (now) now.remove(); else if (next) document.querySelector(".top").append(next);
  }
  for (const next of page.querySelectorAll("input[type=password]")) {
    const now = document.getElementById(next.id);
    now.placeholder = next.placeholder;
    document.getElementById(next.id + "-hint").textContent = page.getElementById(next.id + "-hint").textContent;
  }
}

async function send(el) {
  const value = el.value;
  try {
    const answer = await fetch(el.form.action, {
      method: "POST", redirect: "manual", keepalive: true, headers: { Accept: "application/json" },
      body: new URLSearchParams([[el.name, value]]),
    });
    const result = await answer.json();
    if (el.value !== value) return; // changed again in the meantime; that save is on its way
    show(el, result.error);
    if (result.error) return;
    if (el.type === "password") el.value = "";
    if (REFRESH.includes(el.name)) await refresh();
  } catch {
    show(el, "Not saved. Reload the page and try again.");
  }
}

function save(el) {
  clearTimeout(timers.get(el));
  timers.delete(el);
  if (el.type === "password" && !el.value) return;
  queue = queue.then(() => send(el));
}

function plan(el, wait) {
  clearTimeout(timers.get(el));
  timers.set(el, setTimeout(() => save(el), wait));
}

for (const form of document.querySelectorAll("form.live")) {
  form.addEventListener("change", (e) => (["number", "time"].includes(e.target.type) ? plan(e.target, 500) : save(e.target)));
  form.addEventListener("input", (e) => e.target.tagName === "TEXTAREA" && plan(e.target, 1000));
  form.addEventListener("submit", (e) => e.preventDefault());
}
// a test must use what was just filled in
document.addEventListener("submit", (e) => {
  if (e.target.classList.contains("live")) return;
  e.preventDefault();
  [...timers.keys()].forEach(save);
  queue.then(() => e.target.submit());
});
addEventListener("pagehide", () => [...timers.keys()].forEach((el) => { clearTimeout(timers.get(el)); send(el); }));
