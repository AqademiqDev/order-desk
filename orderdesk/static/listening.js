// Listening tickets: record what was really played, play one step of a stepped file, and
// play a file with its play_with file in sync. Files are the ticket's WAVs byte for byte:
// decoded at their own sample rate, with no gain.
(function () {
  const form = document.getElementById("lt");
  if (!form) return;
  const heard = {};

  function markHeard(qid, rels) {
    heard[qid] = heard[qid] || [];
    for (const r of rels) if (!heard[qid].includes(r)) heard[qid].push(r);
    const input = form.querySelector('input[name="heard_' + qid + '"]');
    if (input) input.value = JSON.stringify(heard[qid]);
    const txt = document.getElementById("heard_txt_" + qid);
    if (txt) txt.textContent = heard[qid].map(r => r.split("/").pop()).join(", ");
    warn(qid);
  }

  // The plain players: a file counts as heard once it starts playing.
  const players = [...document.querySelectorAll("audio[data-q]")];
  players.forEach(a => a.addEventListener("play", () => {
    stopWeb();
    players.forEach(o => { if (o !== a) o.pause(); });
    markHeard(a.dataset.q, [a.dataset.file]);
  }));

  // listen_at marks: start 4 s before the mark.
  document.querySelectorAll("button[data-seek]").forEach(b => b.addEventListener("click", () => {
    const a = document.getElementById(b.dataset.audio);
    a.currentTime = Math.max(0, parseFloat(b.dataset.seek) - 4);
    a.play();
  }));

  // The WAV's own sample rate, from its fmt chunk, so nothing is resampled.
  function rateOf(buf) {
    const v = new DataView(buf);
    for (let i = 12; i + 8 <= v.byteLength;) {
      const id = String.fromCharCode(v.getUint8(i), v.getUint8(i + 1), v.getUint8(i + 2),
                                     v.getUint8(i + 3));
      const size = v.getUint32(i + 4, true);
      if (id === "fmt ") return v.getUint32(i + 12, true);
      i += 8 + size + (size % 2);
    }
    return 48000;
  }

  const bytes = {};
  function fetchBytes(url) {
    if (!bytes[url]) {
      bytes[url] = fetch(url).then(r => r.ok ? r.arrayBuffer()
        : r.text().then(t => { delete bytes[url]; throw new Error(t); }));
    }
    return bytes[url];
  }

  let ctx = null, sources = [], playing = null;
  function stopWeb() {
    sources.forEach(s => { try { s.stop(); } catch (e) { /* already stopped */ } });
    sources = [];
    if (playing) { playing.textContent = playing.dataset.label; playing.classList.remove("playing"); playing = null; }
  }

  async function play(btn) {
    if (playing === btn) { stopWeb(); return; }
    stopWeb();
    players.forEach(a => a.pause());
    const rels = JSON.parse(btn.dataset.play);
    const start = parseFloat(btn.dataset.start || "0");
    const end = btn.dataset.end ? parseFloat(btn.dataset.end) : null;
    btn.textContent = "Loading...";
    try {
      const raw = await Promise.all(rels.map(r => fetchBytes(btn.dataset.base + encodeURIComponent(r))));
      const rate = rateOf(raw[0]);
      if (!ctx || ctx.sampleRate !== rate) {
        if (ctx) ctx.close();
        ctx = new AudioContext({ sampleRate: rate });
      }
      await ctx.resume();
      const bufs = await Promise.all(raw.map(b => ctx.decodeAudioData(b.slice(0))));
      const t0 = ctx.currentTime + 0.15;  // every file starts on the same sample
      sources = bufs.map(buf => {
        const s = ctx.createBufferSource();
        s.buffer = buf;
        s.connect(ctx.destination);  // no gain node: as rendered
        if (end !== null) s.start(t0, start, end - start); else s.start(t0, start);
        return s;
      });
      sources[0].onended = () => { if (playing === btn) stopWeb(); };
      playing = btn;
      btn.textContent = "Stop";
      btn.classList.add("playing");
      markHeard(btn.dataset.q, rels);
    } catch (e) {
      btn.textContent = btn.dataset.label;
      alert("Not played: " + e.message);
    }
  }
  document.querySelectorAll("button[data-play]").forEach(b => {
    b.dataset.label = b.textContent;
    b.addEventListener("click", () => play(b));
  });

  // Change opens its details.
  form.querySelectorAll('input[type=radio][value=change]').forEach(r => r.addEventListener(
    "change", () => {
      const d = document.getElementById("chg_" + r.name.slice(2));
      if (d) d.open = true;
    }));

  // Answered without listening: a plain warning beside the question, never a block.
  function answeredQ(card) {
    return [...card.querySelectorAll("input[type=radio], input[type=checkbox]")]
      .some(i => i.checked && /^(a|pick)_/.test(i.name)) ||
      [...card.querySelectorAll("textarea")].some(x => x.value.trim());
  }
  function warn(qid) {
    const card = form.querySelector('[data-qcard="' + qid + '"]');
    const box = document.getElementById("nolisten_" + qid);
    if (!card || !box || (!touched.has(qid) && !sending)) return;
    box.hidden = !(answeredQ(card) && !(heard[qid] || []).length);
  }
  const qids = [...form.querySelectorAll("[data-qcard]")].map(c => c.dataset.qcard);
  let sending = false;
  const warnAll = () => { sending = true; qids.forEach(warn); };
  const touched = new Set();  // a suggested default alone is not flagged until submit
  form.addEventListener("change", e => {
    const card = e.target.closest("[data-qcard]");
    if (card) { touched.add(card.dataset.qcard); warn(card.dataset.qcard); }
  });
  form.addEventListener("submit", warnAll);  // shown as it is sent; the submit goes on
})();
