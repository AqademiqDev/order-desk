// Order Desk in the browser: the theme, the sliding capsules, the audio players, the bar
// that holds Submit, and the Listen badge. Nothing here decides anything: every choice is a
// plain form field, and every player plays the very file the server sends.
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const css = (el, name) => getComputedStyle(el).getPropertyValue(name).trim();
  const fontsReady = (document.fonts && document.fonts.ready) || Promise.resolve();

  // ----- the theme: dark (R13's own ground) or light, kept on this machine -----
  const root = document.documentElement;
  const toggle = $("#theme-toggle");
  if (toggle) toggle.addEventListener("click", () => {
    const next = root.dataset.theme === "light" ? "dark" : "light";
    const swap = () => {
      root.dataset.theme = next;
      try { localStorage.setItem("od-theme", next); } catch (e) { /* private mode */ }
      document.dispatchEvent(new Event("od-theme"));
    };
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      document.startViewTransition(swap);
    } else swap();
  });

  // ----- a capsule that slides under the chosen item -----
  function place(cap, target, box) {
    if (!target) { cap.classList.remove("on"); cap.style.opacity = "0"; return; }
    const r = target.getBoundingClientRect(), b = box.getBoundingClientRect();
    cap.style.width = r.width + "px";
    cap.style.transform = `translateX(${r.left - b.left - box.clientLeft}px)`;
    cap.style.opacity = "1";
    cap.classList.add("on");
  }

  // the tabs in the top bar: under the open tab, following the pointer
  const nav = $("header nav");
  if (nav) {
    const cap = $(".cap", nav);
    const active = $("a.on", nav);
    const home = () => { cap.classList.toggle("hover-only", !active); place(cap, active, nav); };
    nav.classList.add("no-anim"); home();
    requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.remove("no-anim")));
    $$("a", nav).forEach(a => a.addEventListener("mouseenter", () => {
      cap.classList.toggle("hover-only", a !== active); place(cap, a, nav);
    }));
    nav.addEventListener("mouseleave", home);
    fontsReady.then(() => { nav.classList.add("no-anim"); home();
      requestAnimationFrame(() => nav.classList.remove("no-anim")); });
    addEventListener("resize", home);
  }

  // ----- choices: a choice of one slides a capsule, a choice of many lights up chips -----
  const TONE = { keep: "go", keep_a: "go", pass: "go", picks: "go", whole: "go",
                 toss: "stop", fail: "stop", change: "change" };
  const segs = [];
  $$(".choice").forEach(box => {
    if (box.tagName === "TD") return;
    const inputs = $$(":scope > label > input", box);
    if (!inputs.length) return;
    if (inputs.every(i => i.type === "checkbox")) { box.classList.add("chips"); return; }
    if (inputs.length < 2 || !inputs.every(i => i.type === "radio")) return;
    box.classList.add("seg");
    const cap = document.createElement("span");
    cap.className = "cap";
    box.prepend(cap);
    inputs.forEach(i => { const t = TONE[i.value]; if (t) i.parentElement.classList.add("tone-" + t); });
    segs.push({ box, cap, inputs });
  });
  function paintSegs() {
    segs.forEach(({ box, cap, inputs }) => {
      const on = inputs.find(i => i.checked);
      cap.dataset.tone = on ? (TONE[on.value] || "") : "";
      place(cap, on ? on.parentElement : null, box);
    });
  }
  if (segs.length) {
    segs.forEach(s => s.box.parentElement && s.cap.style.setProperty("transition", "none"));
    paintSegs();
    requestAnimationFrame(() => segs.forEach(s => s.cap.style.removeProperty("transition")));
    document.addEventListener("change", e => { if (e.target.type === "radio") paintSegs(); });
    fontsReady.then(paintSegs);
    addEventListener("resize", paintSegs);
  }

  // ----- the player -----
  const fmt = s => {
    if (!isFinite(s)) return "--:--";
    s = Math.max(0, s);
    return Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
  };
  const ICONS = '<svg class="i-play" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 2.6v10.8a.6.6 0 0 0 .9.5l8.6-5.4a.6.6 0 0 0 0-1L5.4 2.1a.6.6 0 0 0-.9.5z"/></svg>' +
    '<svg class="i-pause" viewBox="0 0 16 16" aria-hidden="true"><rect x="3.5" y="2.5" width="3.2" height="11" rx="1"/><rect x="9.3" y="2.5" width="3.2" height="11" rx="1"/></svg>';

  // Waveforms are drawn from the file itself, one at a time, only once a player is in view.
  const queue = [];
  let busy = false;
  async function pump() {
    if (busy || !queue.length) return;
    busy = true;
    try { await queue.shift()(); } catch (e) { /* no waveform: the player still plays */ }
    busy = false;
    pump();
  }
  const BUCKETS = 800, MAX_BYTES = 160e6;
  async function peaksOf(url) {
    const r = await fetch(url);
    if (!r.ok) { const e = new Error(r.status); e.status = r.status; throw e; }
    if (+(r.headers.get("content-length") || 0) > MAX_BYTES) { r.body && r.body.cancel(); throw new Error("big"); }
    const ctx = new OfflineAudioContext(1, 1, 8000);
    const buf = await ctx.decodeAudioData(await r.arrayBuffer());
    const n = buf.length, per = Math.max(1, Math.floor(n / BUCKETS)), out = new Float32Array(BUCKETS);
    for (let c = 0; c < buf.numberOfChannels; c++) {
      const d = buf.getChannelData(c);
      for (let b = 0; b < BUCKETS; b++) {
        let m = 0;
        for (let i = b * per, e = Math.min(n, i + per); i < e; i++) { const v = Math.abs(d[i]); if (v > m) m = v; }
        if (m > out[b]) out[b] = m;
      }
    }
    let top = 0; out.forEach(v => { if (v > top) top = v; });
    if (top > 0) for (let b = 0; b < BUCKETS; b++) out[b] = Math.pow(out[b] / top, 0.8);
    return { peaks: out, duration: buf.duration };
  }

  // One volume for every player, kept between pages: two sounds are always compared at the
  // same level. It changes only how loud the browser plays; files and readings are untouched.
  const VOL_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 6h2.2L8 3.2v9.6L4.7 10H2.5z"/><path class="w1" d="M10.3 5.6a3.4 3.4 0 0 1 0 4.8"/><path class="w2" d="M12 3.9a5.8 5.8 0 0 1 0 8.2"/></svg>';
  let volume = 1;
  try { const v = parseFloat(localStorage.getItem("od-volume")); if (v >= 0 && v <= 1) volume = v; } catch (e) { /* private mode */ }
  const volumes = [];
  function setVolume(v, from) {
    volume = Math.min(1, Math.max(0, v));
    document.querySelectorAll("audio").forEach(a => { a.volume = volume; });
    volumes.forEach(r => { if (r !== from) r.value = volume; r.closest(".vol").classList.toggle("muted", volume === 0); });
    try { localStorage.setItem("od-volume", String(volume)); } catch (e) { /* private mode */ }
  }

  const players = [];
  function enhance(audio) {
    audio.classList.add("enhanced");
    audio.removeAttribute("controls");
    const p = document.createElement("div");
    p.className = "player";
    p.innerHTML = '<button type="button" class="pp" aria-label="Play">' + ICONS + "</button>" +
      '<div class="wave" tabindex="0" role="slider" aria-label="Position" aria-valuemin="0" aria-valuenow="0">' +
      '<canvas></canvas><div class="marks"></div><div class="hover"></div><div class="tip">0:00</div></div>' +
      '<div class="time"><b>0:00</b> / --:--</div>' +
      '<label class="vol" title="Volume: how loud it plays here, the same for every player">' + VOL_ICON +
      '<input type="range" min="0" max="1" step="0.05" aria-label="Volume"></label>';
    audio.after(p);
    const vol = p.querySelector(".vol input");
    vol.value = volume; audio.volume = volume; volumes.push(vol);
    vol.closest(".vol").classList.toggle("muted", volume === 0);
    vol.addEventListener("input", () => setVolume(parseFloat(vol.value), vol));
    const pp = $(".pp", p), wave = $(".wave", p), canvas = $("canvas", p), tip = $(".tip", p),
          hover = $(".hover", p), time = $(".time", p), marksBox = $(".marks", p);
    const st = { peaks: null, duration: NaN, pending: null, raf: 0 };
    const dur = () => isFinite(audio.duration) ? audio.duration : st.duration;
    const now = () => st.pending !== null ? st.pending : audio.currentTime;

    const marks = (audio.dataset.marks || "").split(",").filter(Boolean).map(m => {
      const [s, ...label] = m.split(":"); return { s: parseFloat(s), label: label.join(":") };
    }).filter(m => isFinite(m.s));
    function placeMarks() {
      const d = dur();
      marksBox.innerHTML = "";
      if (!isFinite(d) || !d) return;
      marks.forEach(m => {
        if (m.s <= 0 || m.s >= d) return;
        const el = document.createElement("div");
        el.className = "mark";
        el.style.left = (100 * m.s / d) + "%";
        if (m.label) el.innerHTML = "<span></span>", el.firstChild.textContent = m.label;
        marksBox.appendChild(el);
      });
    }

    function draw() {
      const dpr = window.devicePixelRatio || 1, w = wave.clientWidth, h = wave.clientHeight;
      if (!w) return;
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      const g = canvas.getContext("2d");
      g.scale(dpr, dpr);
      const played = css(p, "--signal"), idle = css(p, "--wave-idle"), grain = css(p, "--wave-grain");
      const d = dur(), frac = isFinite(d) && d ? Math.min(1, now() / d) : 0, mid = h / 2;
      if (!st.peaks) {             // not drawn yet: a row of grain, like the R13 plate
        for (let x = 1; x < w; x += 4) {
          g.fillStyle = x / w <= frac ? played : grain;
          g.fillRect(x, mid - 1, 1.5, 2);
        }
        return;
      }
      const bar = 2, gap = 1, n = Math.floor(w / (bar + gap));
      for (let i = 0; i < n; i++) {
        const a = Math.floor(i * BUCKETS / n), b = Math.max(a + 1, Math.floor((i + 1) * BUCKETS / n));
        let m = 0; for (let k = a; k < b; k++) if (st.peaks[k] > m) m = st.peaks[k];
        const bh = Math.max(2, m * (h - 6));
        g.fillStyle = (i + 0.5) / n <= frac ? played : idle;
        g.beginPath();
        if (g.roundRect) g.roundRect(i * (bar + gap), mid - bh / 2, bar, bh, 1); else g.rect(i * (bar + gap), mid - bh / 2, bar, bh);
        g.fill();
      }
    }
    function text() {
      if (p.classList.contains("missing")) return;
      time.innerHTML = "<b>" + fmt(now()) + "</b> / " + fmt(dur());
      wave.setAttribute("aria-valuenow", Math.round(now()));
      if (isFinite(dur())) wave.setAttribute("aria-valuemax", Math.round(dur()));
      wave.setAttribute("aria-valuetext", fmt(now()) + " of " + fmt(dur()));
    }
    function tick() { draw(); text(); if (!audio.paused) st.raf = requestAnimationFrame(tick); }
    const refresh = () => { draw(); text(); };

    function seek(t) {
      const d = dur();
      if (isFinite(d)) t = Math.min(Math.max(0, t), d - 0.01);
      if (audio.readyState >= 1) { audio.currentTime = t; st.pending = null; }
      else st.pending = Math.max(0, t);
      refresh();
    }
    const at = e => {
      const r = wave.getBoundingClientRect();
      return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    };

    pp.addEventListener("click", () => { audio.paused ? audio.play() : audio.pause(); });
    audio.addEventListener("loadedmetadata", () => {
      if (st.pending !== null) { audio.currentTime = st.pending; st.pending = null; }
      placeMarks(); refresh();
    });
    audio.addEventListener("waiting", () => pp.classList.add("loading"));
    audio.addEventListener("playing", () => pp.classList.remove("loading"));
    audio.addEventListener("play", () => {
      pp.classList.toggle("loading", audio.readyState < 3);
      p.classList.add("playing"); pp.setAttribute("aria-label", "Pause");
      cancelAnimationFrame(st.raf); tick();
    });
    const stop = () => {
      pp.classList.remove("loading"); p.classList.remove("playing");
      pp.setAttribute("aria-label", "Play"); cancelAnimationFrame(st.raf); refresh();
    };
    audio.addEventListener("pause", stop);
    audio.addEventListener("ended", stop);
    audio.addEventListener("seeked", refresh);
    audio.addEventListener("error", () => { pp.classList.remove("loading");
      time.textContent = "not playable"; });

    let dragging = false;
    wave.addEventListener("pointerdown", e => {
      dragging = true; wave.setPointerCapture(e.pointerId);
      const d = dur(); if (isFinite(d)) seek(at(e) * d);
    });
    wave.addEventListener("pointermove", e => {
      const f = at(e), d = dur();
      hover.style.left = (f * 100) + "%"; tip.style.left = (f * 100) + "%";
      tip.textContent = isFinite(d) ? fmt(f * d) : "--:--";
      if (dragging && isFinite(d)) seek(f * d);
    });
    wave.addEventListener("pointerup", () => { dragging = false; });
    wave.addEventListener("keydown", e => {
      const d = dur(), step = e.shiftKey ? 1 : 5;
      if (e.key === "ArrowRight") seek(now() + step);
      else if (e.key === "ArrowLeft") seek(now() - step);
      else if (e.key === "Home") seek(0);
      else if (e.key === "End" && isFinite(d)) seek(d);
      else if (e.key === " " || e.key === "Enter") audio.paused ? audio.play() : audio.pause();
      else return;
      e.preventDefault();
    });

    const job = () => peaksOf(audio.currentSrc || audio.src).then(r => {
      st.peaks = r.peaks; st.duration = r.duration; placeMarks(); refresh();
    }, e => {
      // Say plainly when the server has no file; any other failure just leaves no waveform.
      if (e.status >= 400) { p.classList.add("missing"); pp.disabled = true;
        time.textContent = e.status === 404 ? "file not found" : "not playable"; }
    });
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver(es => {
        if (es.some(e => e.isIntersecting)) { io.disconnect(); queue.push(job); pump(); }
      }, { rootMargin: "300px" });
      io.observe(p);
    } else { queue.push(job); pump(); }
    if ("ResizeObserver" in window) new ResizeObserver(refresh).observe(wave);
    players.push(refresh);
    refresh();
  }
  $$("audio[controls]").forEach(enhance);
  document.addEventListener("od-theme", () => players.forEach(f => f()));
  fontsReady.then(() => players.forEach(f => f()));
  // one sound at a time
  document.addEventListener("play", e => {
    $$("audio").forEach(a => { if (a !== e.target) a.pause(); });
  }, true);

  // ----- the bar that holds Submit: how many choices are made -----
  $$(".submitbar").forEach(bar => {
    const form = bar.closest("form"), count = $(".count", bar);
    if (!form || !count) return;
    const names = [...new Set($$("input[type=radio]", form).map(i => i.name))];
    if (!names.length) { count.hidden = true; return; }
    const label = count.dataset.word || "decided";
    count.innerHTML = '<span class="meter"><i></i></span><span class="n"></span>';
    const meter = $(".meter i", count), n = $(".n", count);
    // A choice ticked by the page (a suggested answer) is not a decision: a group counts once
    // the person clicks a choice in it (the suggested one too), or ticks a pick in that question.
    const touched = new Set();
    const checked = nm => form.querySelector(`input[type=radio][name="${CSS.escape(nm)}"]:checked`);
    const paint = () => {
      const picked = names.filter(nm => checked(nm));
      const done = picked.filter(nm => touched.has(nm) || !checked(nm).defaultChecked).length;
      const only = picked.length - done;
      picked.forEach(nm => {
        const box = checked(nm).closest(".choice");
        if (box) box.classList.toggle("only-suggested", !(touched.has(nm) || !checked(nm).defaultChecked));
      });
      // pick-any: the pre-ticked picks stay outlined until the person clicks in that question
      $$("[data-qcard]", form).forEach(card => {
        const picks = $$("input[type=checkbox][name^=pick_]", card);
        if (!picks.length) return;
        const mine = $$("input[type=radio]", card).some(r => touched.has(r.name));
        picks[0].closest(".choice").classList.toggle("only-suggested",
          !mine && picks.some(c => c.defaultChecked));
      });
      n.textContent = `${done} of ${names.length} ${label}` + (only ? ` · ${only} only suggested` : "");
      meter.style.width = (100 * done / names.length) + "%";
      bar.classList.toggle("all", done === names.length);
    };
    const touch = e => {
      const el = e.target;
      // only a click on a choice counts; typing a note does not choose anything
      if (!(el instanceof HTMLInputElement) || (el.type !== "radio" && el.type !== "checkbox")) return;
      if (el.type === "radio") touched.add(el.name);
      // ticking picks in a pick-any question decides its "These picks" answer
      const card = el.closest("[data-qcard]");
      if (card && el.type === "checkbox" && el.name.startsWith("pick_"))
        $$("input[type=radio]", card).forEach(r => {
          touched.add(r.name);
          if (r.value === "picks") r.checked = true;
        });
      paint();
    };
    form.addEventListener("click", touch);   // clicking the suggested answer itself fires no change
    form.addEventListener("change", touch);
    paint();
  });

  // ----- dropping a file on a file field (the spec sheet) -----
  // The drop only fills the field; nothing is sent until the person presses the button.
  document.querySelectorAll(".drop[data-drop-for]").forEach(zone => {
    const input = document.getElementById(zone.dataset.dropFor);
    const hint = zone.querySelector(".drop-hint");
    if (!input) return;
    const ok = name => {
      const exts = (input.accept || "").split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
      return !exts.length || exts.some(x => name.toLowerCase().endsWith(x));
    };
    const over = e => { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; zone.classList.add("over"); };
    zone.addEventListener("dragenter", over);
    zone.addEventListener("dragover", over);
    zone.addEventListener("dragleave", e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove("over"); });
    zone.addEventListener("drop", e => {
      e.preventDefault(); zone.classList.remove("over");
      const f = e.dataTransfer.files;
      if (!f || f.length !== 1) { hint.textContent = "Drop one file."; zone.classList.add("refused"); return; }
      if (!ok(f[0].name)) { hint.textContent = f[0].name + " is not a PDF, Word or text file."; zone.classList.add("refused"); return; }
      const dt = new DataTransfer(); dt.items.add(f[0]); input.files = dt.files;
      zone.classList.remove("refused"); hint.textContent = "Ready: " + f[0].name;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    input.addEventListener("change", () => {
      if (input.files.length) { zone.classList.remove("refused"); hint.textContent = "Ready: " + input.files[0].name; }
    });
  });
  // A file dropped anywhere else must not open in the tab and lose the page.
  if (document.querySelector(".drop[data-drop-for]")) {
    ["dragover", "drop"].forEach(k => window.addEventListener(k, e => {
      if (!e.target.closest || !e.target.closest(".drop")) e.preventDefault();
    }));
  }

  // ----- the Listen badge, and reloading a waiting page when the machine finishes -----
  const badge = document.getElementById("listen-badge");
  const watch = document.body.dataset.watch === "1";
  let last = null;
  async function poll() {
    try {
      const r = await fetch("/api/status", { cache: "no-store" });
      const s = await r.json();
      if (badge) {
        if (badge.textContent.trim() !== String(s.open_tickets)) {
          badge.classList.remove("bump"); void badge.offsetWidth; badge.classList.add("bump");
        }
        badge.textContent = s.open_tickets;
        badge.classList.toggle("zero", s.open_tickets === 0);
      }
      const sig = s.open_tickets + ":" + s.jobs.map(j => j.id + j.status).join(",") + ":" +
        (s.runner || "");
      const playing = $$("audio").some(a => !a.paused);
      if (watch && last !== null && sig !== last && !playing) location.reload();
      if (!playing || last === null) last = sig;
    } catch (e) { /* the app may be restarting */ }
  }
  poll();
  setInterval(poll, 2500);
})();
