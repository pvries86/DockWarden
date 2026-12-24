// The crane on the dock. It carries containers whose state changed since your last visit to their new place, now and then
// moves one for fun, and sorts everything after a shuffle. Without this script the dock is simply sorted already.
(() => {
  const yard = document.querySelector(".yard"), tools = document.querySelector(".tools"), news = document.querySelector(".news");
  if (!yard) return;
  const calm = matchMedia("(prefers-reduced-motion:reduce)").matches;
  const pick = list => list[Math.floor(Math.random() * list.length)];
  const wait = ms => new Promise(done => setTimeout(done, ms));
  const area = el => el.closest(".area").dataset.area;
  const keep = { // the browser may refuse storage
    get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* nothing to do */ } },
  };
  const boxes = root => [...root.querySelectorAll(".cell a")];
  const state = root => Object.fromEntries(boxes(root).map(a => [a.dataset.id, area(a)]));
  const now = state(yard);
  let paused = calm || keep.get("crane-paused") === true;

  const SKY = 30, UP = 8; // where the arm of the crane is, and how far the hook hangs below it at rest
  const svg = (name, attributes) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [k, v] of Object.entries(attributes)) el.setAttribute(k, v);
    return el;
  };
  // The bars between the two sides of a mast or an arm.
  const lattice = (from, to, one, two, point) => {
    const n = Math.max(2, Math.round((to - from) / 11));
    return "M" + Array.from({ length: n + 1 }, (_, i) => point(from + (to - from) * i / n, i % 2 ? one : two)).join("L");
  };

  class Quay {
    constructor(ground) {
      this.ground = ground;
      this.busy = false;
      this.frame = svg("svg", { class: "crane", "aria-hidden": "true" });
      this.hook = document.createElement("div");
      this.hook.className = "hook";
      this.hook.setAttribute("aria-hidden", "true");
      this.rope = document.createElement("i");
      this.hook.append(this.rope);
      ground.prepend(this.frame);
      ground.append(this.hook);
      ground.classList.add("cranes");
      boxes(ground).forEach(a => { a.home = area(a); });
      this.x = 0;
      this.length = UP;
      this.stay();
      const cell = this.hole();
      if (cell) this.x = this.spot(cell).x;
      this.stay();
      new ResizeObserver(() => this.draw()).observe(ground);
    }
    draw() {
      const w = this.ground.clientWidth, h = this.ground.clientHeight, m = w - 32, top = SKY - 9;
      const lines = [`M0 ${SKY}H${w - 2}M6 ${top}H${w - 2}M0 ${SKY}L6 ${top}M${w - 2} ${top}V${SKY}`, `M${m} ${h}V${SKY}M${m + 12} ${h}V${SKY}`,
        lattice(6, m, top, SKY, (x, y) => `${x} ${y}`), lattice(SKY, h, m, m + 12, (y, x) => `${x} ${y}`),
        `M${m} ${top}L${m + 6} 3L${m + 12} ${top}`, `M${m * 0.35} ${top}L${m + 6} 3L${w - 4} ${top}M${m * 0.72} ${top}L${m + 6} 3`];
      this.frame.replaceChildren(svg("path", { d: lines.join("") }), svg("rect", { x: w - 15, y: SKY - 5, width: 13, height: 15 }),
        svg("rect", { x: m - 13, y: SKY + 1, width: 11, height: 12, class: "cab" }));
      if (!this.busy && this.x > m - 50) { this.x = Math.max(0, m - 50); this.stay(); }
    }
    stay() {
      this.hook.style.transform = `translateX(${this.x}px)`;
      this.rope.style.height = `${this.length}px`;
    }
    cells(kind) { return [...this.ground.querySelectorAll(kind ? `[data-area=${kind}] .cell` : ".cell")].filter(c => c.offsetParent); }
    hole() { return this.cells().find(c => !c.firstElementChild); }
    spot(cell) {
      const g = this.ground.getBoundingClientRect(), c = cell.getBoundingClientRect();
      return { x: c.left - g.left, y: c.top - g.top };
    }
    // The containers above a place, the highest first.
    above(cell) {
      const { x, y } = this.spot(cell);
      return this.cells().filter(c => c.firstElementChild).map(c => [this.spot(c), c.firstElementChild])
        .filter(([s]) => Math.abs(s.x - x) < 2 && s.y < y).sort((a, b) => a[0].y - b[0].y).map(([, a]) => a);
    }
    // Move the hook, with a container on it or not. Lengths are measured from the arm.
    async move(x, length, speed, box) {
      const far = Math.abs(x - this.x) + Math.abs(length - this.length);
      if (far < 1) return;
      const how = { duration: Math.min(1500, 160 + far * 2.6) / speed, easing: "cubic-bezier(.4,.05,.4,1)", fill: "forwards" };
      const runs = [this.hook.animate({ transform: [`translateX(${this.x}px)`, `translateX(${x}px)`] }, how),
        this.rope.animate({ height: [`${this.length}px`, `${length}px`] }, how)];
      if (box) {
        const { x: bx, y: by } = this.spot(box.parentElement), at = (px, l) => `translate(${px - bx}px,${l + SKY - by}px)`;
        runs.push(box.animate({ transform: [at(this.x, this.length), at(x, length)] }, how));
      }
      await Promise.all(runs.map(r => r.finished));
      this.x = x;
      this.length = length;
      this.stay();
      if (box) box.style.transform = getComputedStyle(box).transform;
      runs.forEach(r => r.cancel());
    }
    async carry(box, to, speed = 1) {
      const a = this.spot(box.parentElement), b = this.spot(to);
      await this.move(a.x, UP, speed);
      await this.move(a.x, a.y - SKY, speed);
      box.classList.add("lifted");
      await this.move(a.x, UP, speed, box);
      await this.move(b.x, UP, speed, box);
      await this.move(b.x, b.y - SKY, speed, box);
      to.append(box);
      box.style.transform = "";
      box.classList.remove("lifted");
      await this.move(b.x, UP, speed);
    }
    // Containers do not float: fill a gap in a stack with the highest one above it.
    async settle(speed) {
      const hole = this.hole(), high = hole && this.above(hole)[0];
      if (high && area(high) === area(hole)) await this.carry(high, hole, speed);
    }
    // Change the layout, and let every container slide from its old to its new place.
    async slide(change, ms) {
      const old = new Map(boxes(this.ground).map(a => [a, a.getBoundingClientRect()])), tall = this.ground.offsetHeight;
      change();
      const high = this.ground.offsetHeight;
      if (tall !== high) this.ground.animate({ height: [`${tall}px`, `${high}px`] }, { duration: ms, easing: "ease-in-out" });
      const runs = [];
      for (const [a, was] of old) {
        const is = a.getBoundingClientRect(), x = was.left - is.left, y = was.top - is.top;
        if (x || y) runs.push(a.animate({ transform: [`translate(${x}px,${y}px)`, "none"] }, { duration: ms, easing: "cubic-bezier(.6,0,.2,1)" }).finished);
      }
      await Promise.all(runs);
    }
    async work(job) {
      if (this.busy) return;
      this.busy = true;
      try { await job(); } finally { this.busy = false; this.draw(); }
    }
    // Start with the changed containers on top of the stacks where they were, then carry each to where it belongs now.
    changed(list) {
      return this.work(async () => {
        const was = new Map(list), extra = [];
        const areas = [...this.ground.querySelectorAll(".area")].map(el => ({ el, blocks: el.querySelector(".blocks"), kind: el.dataset.area }));
        const all = boxes(this.ground);
        for (const { el, blocks, kind } of areas) {
          const leaving = list.filter(([, old]) => old === kind).map(([box]) => box);
          for (const _ of leaving) {
            const cell = document.createElement("span");
            cell.className = "cell";
            blocks.append(cell);
            extra.push(cell);
          }
          if (leaving.length) el.hidden = false;
          const start = [...all.filter(a => a.home === kind && !was.has(a)), ...leaving];
          start.forEach((a, i) => blocks.children[i].append(a));
        }
        await wait(700);
        for (let todo = list.map(([box]) => box).reverse(); todo.length;) {
          // take from the top, and fill a place only when nothing below it still has to leave
          const high = todo.filter(a => !this.above(a.parentElement).length);
          const box = high.find(a => !todo.some(t => area(t) === a.home)) || high[0] || todo[0];
          todo = todo.filter(a => a !== box);
          await this.carry(box, this.cells(box.home).find(c => !c.firstElementChild), Math.max(1, list.length / 3));
        }
        await this.slide(() => {
          const order = areas.map(({ blocks }) => boxes(blocks));
          extra.forEach(c => c.remove());
          areas.forEach(({ el, blocks }, i) => {
            order[i].forEach((a, n) => blocks.children[n].append(a));
            el.hidden = !order[i].length;
          });
        }, 400);
      });
    }
    // Mix each area, and swap containers on top of the stacks with those of the other areas. The crane only ever has to
    // take the highest one of a stack, so nothing is left floating.
    shuffle() {
      return this.work(async () => {
        await this.settle(2);
        const all = boxes(this.ground), lost = () => all.filter(a => area(a) !== a.home);
        const mix = list => list.map(v => [Math.random(), v]).sort((a, b) => a[0] - b[0]).map(([, v]) => v);
        const hole = this.hole(), full = this.cells().filter(c => c.firstElementChild);
        const top = full.filter(c => !this.above(c).length);
        const inside = mix(top.filter(c => area(c) === "running" && !(hole && Math.abs(this.spot(c).x - this.spot(hole).x) < 2)));
        const outside = mix(top.filter(c => area(c) !== "running"));
        await this.slide(() => {
          for (const kind of ["attention", "running", "off"]) {
            const cells = full.filter(c => area(c) === kind), order = mix(cells.map(c => c.firstElementChild));
            cells.forEach((c, i) => c.append(order[i]));
          }
          outside.slice(0, inside.length).forEach((c, i) => {
            const a = c.firstElementChild, b = inside[i].firstElementChild;
            c.append(b);
            inside[i].append(a);
          });
        }, 800);
        const speed = Math.min(5, Math.max(1.7, lost().length / 4));
        for (let wrong = lost(); wrong.length; wrong = lost()) {
          const free = this.hole(), high = wrong.filter(a => !this.above(a.parentElement).length), fit = high.filter(a => a.home === area(free));
          await this.carry(pick(fit.length ? fit : high), free, speed);
        }
      });
    }
    potter() {
      return this.work(async () => {
        await this.settle(1);
        const hole = this.hole(), under = hole && this.spot(hole).x;
        const free = this.cells("running").filter(c => c.firstElementChild && !this.above(c).length && Math.abs(this.spot(c).x - under) > 2).map(c => c.firstElementChild);
        if (hole && free.length) await this.carry(pick(free), hole, 0.9);
      });
    }
  }

  const quays = [...yard.querySelectorAll(".ground")].map(g => new Quay(g));
  const busy = () => quays.some(q => q.busy);
  const inUse = () => yard.matches(":hover") || yard.contains(document.activeElement);

  const before = keep.get("yard") || {}, moved = boxes(yard).filter(a => before[a.dataset.id] && before[a.dataset.id] !== now[a.dataset.id]);
  if (moved.length) {
    const say = { attention: "needs attention", running: "is fine", off: "is not running" };
    const parts = moved.slice(0, 4).map(a => `${a.dataset.name} ${say[a.home]}`);
    if (moved.length > 4) parts.push(`${moved.length - 4} more changed`);
    news.textContent = `Since your last visit: ${parts.join(", ")}.`;
    news.hidden = false;
  }
  const tell = () => keep.set("yard", now);
  if (moved.length && moved.length <= 15 && !paused) {
    Promise.all(quays.map(q => {
      const mine = moved.filter(a => q.ground.contains(a)).map(a => [a, before[a.dataset.id]]);
      return mine.length && q.changed(mine);
    })).then(tell);
  } else tell();

  if (!calm) {
    const [mix, stop] = tools.querySelectorAll("button");
    const label = () => { stop.textContent = paused ? "Start crane" : "Pause crane"; };
    label();
    tools.hidden = false;
    mix.addEventListener("click", async () => {
      if (busy()) return;
      mix.disabled = true;
      await Promise.all(quays.map(q => q.shuffle()));
      mix.disabled = false;
    });
    stop.addEventListener("click", () => { paused = !paused; keep.set("crane-paused", paused); label(); });
    (async () => {
      for (;;) {
        await wait(8000 + Math.random() * 12000);
        if (!paused && !document.hidden && !busy() && !inUse()) await pick(quays).potter();
      }
    })();
  }

  // An open page follows along: after a change it reloads, and the crane does the rest.
  setInterval(async () => {
    if (document.hidden || busy() || inUse()) return;
    try {
      const answer = await fetch("/", { headers: { Accept: "text/html" } });
      const fresh = new DOMParser().parseFromString(await answer.text(), "text/html").querySelector(".yard");
      const sorted = s => JSON.stringify(Object.entries(s).sort());
      if (answer.ok && fresh && sorted(state(fresh)) !== sorted(now) && !busy()) location.replace("/");
    } catch { /* try again in a minute */ }
  }, 60000);
})();
