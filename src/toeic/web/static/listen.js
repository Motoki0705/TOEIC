"use strict";
// 長文と言い回しを聞く画面。app.js の h / setChildren / speech を使う。
// 1 行（1〜2 文）ずつ再生する。音声ファイルが無い行（自分の英文など）は、ブラウザの音声で読む。

const listenData = JSON.parse(document.getElementById("listen-data").textContent);
const passageRoot = document.getElementById("passage");
const phrasesRoot = document.getElementById("phrases");

// 設定を画面ごとに覚えておく（使えないブラウザでは毎回初期値になるだけ）
const memo = {
  get(key, fallback) { try { const v = localStorage.getItem(`listen.${key}`); return v == null ? fallback : JSON.parse(v); } catch { return fallback; } },
  set(key, v) { try { localStorage.setItem(`listen.${key}`, JSON.stringify(v)); } catch { /* 保存できなくても聞ける */ } },
};

// ------------------------------------------------------------------ 1 行ずつの再生
// play / wait は、最後まで進んだら true、stop() などで止めたら false を返す
function createPlayer() {
  const el = new Audio(); // 1 つを使い回す（スマホでは、最初に押して許可された要素だけが続けて鳴らせる）
  const ahead = new Audio();
  ahead.preload = "auto";
  let cancel = null;
  let rate = 1;
  const begin = (start) => new Promise((resolve, reject) => {
    stop();
    let cleanup = null;
    const end = (f, v) => { if (cancel === stopThis) cancel = null; if (cleanup) cleanup(); f(v); };
    const stopThis = () => end(resolve, false);
    cancel = stopThis;
    cleanup = start(() => end(resolve, true), (e) => end(reject, e));
  });
  function stop() {
    el.pause();
    if (cancel) cancel();
  }
  return {
    stop,
    setRate(r) { rate = r; el.playbackRate = r; },
    preload(line) { if (line && line.url) ahead.src = line.url; },
    wait: (ms) => begin((done) => { const t = setTimeout(done, ms); return () => clearTimeout(t); }),
    play: (line) => begin((done, fail) => {
      if (line.url) {
        const bad = () => fail(new Error("音声を読み込めませんでした"));
        el.addEventListener("ended", done);
        el.addEventListener("error", bad);
        el.src = line.url;
        el.defaultPlaybackRate = rate;
        el.playbackRate = rate;
        el.play().catch((e) => { if (e.name !== "AbortError") fail(e.name === "NotAllowedError" ? new Error("▶ 再生 を押してください") : e); });
        return () => { el.removeEventListener("ended", done); el.removeEventListener("error", bad); };
      }
      let live = true;
      speech.ready.then((ok) => {
        if (!live) return;
        if (!ok) return fail(new Error("このブラウザには英語の読み上げの音声がありません（Edge か Chrome で開いてください）"));
        speech.read(line.say || line.text, rate).then((finished) => { if (live) (finished ? done() : fail(new Error("読み上げが止まりました"))); });
      });
      return () => { live = false; speech.stop(); };
    }),
  };
}

// ------------------------------------------------------------------ 再生の操作（2 つの画面で共通）
// run(isCurrent) は再生の本体。move(±1) は前後への移動
function createControls(root, name, defaults, { run, move, onView }) {
  const player = createPlayer();
  const btn = (act) => root.querySelector(`[data-act="${act}"]`);
  const msg = root.querySelector(".listen-msg");
  const speed = root.querySelector("#speed");
  const state = { loop: false, en: memo.get(`${name}.en`, defaults.en), ja: memo.get(`${name}.ja`, defaults.ja) };
  let playing = false;
  let session = 0;

  const paint = () => {
    btn("play").textContent = playing ? "⏸ 止める" : "▶ 再生";
    for (const k of ["loop", "en", "ja"]) btn(k).setAttribute("aria-pressed", String(state[k]));
    root.classList.toggle("hide-en", !state.en);
    root.classList.toggle("hide-ja", !state.ja);
    onView();
  };
  async function start() {
    const id = ++session;
    playing = true;
    msg.textContent = "";
    paint();
    try {
      await run(() => id === session);
    } catch (e) {
      if (id === session) msg.textContent = e.message;
    }
    if (id === session) { playing = false; paint(); }
  }
  function stop() {
    session++;
    playing = false;
    player.stop();
    paint();
  }
  const actions = {
    play: () => (playing ? stop() : start()),
    prev: () => { move(-1); if (playing) start(); else paint(); },
    next: () => { move(1); if (playing) start(); else paint(); },
    loop: () => { state.loop = !state.loop; paint(); },
    en: () => { state.en = !state.en; memo.set(`${name}.en`, state.en); paint(); },
    ja: () => { state.ja = !state.ja; memo.set(`${name}.ja`, state.ja); paint(); },
  };
  root.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => actions[b.dataset.act]()));
  const saved = memo.get("speed", null);
  if (saved && [...speed.options].some((o) => o.value === saved)) speed.value = saved;
  const applySpeed = () => player.setRate(parseFloat(speed.value) || 1);
  speed.addEventListener("change", () => { memo.set("speed", speed.value); applySpeed(); });
  applySpeed();
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.target.closest("input, select, textarea")) return;
    const act = { " ": "play", ArrowLeft: "prev", ArrowRight: "next", l: "loop", e: "en", j: "ja" }[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    // Tab キーで選んだボタンの上の Space は、そのボタンを押す（ブラウザの標準の動き）
    if (!act || (e.key === " " && e.target.closest("a, button"))) return;
    e.preventDefault();
    if (!e.repeat || act === "prev" || act === "next") actions[act]();
  });
  // マウスや指で押したボタンは選択を外す（次の Space が、同じボタンではなく再生・停止になるように）
  document.addEventListener("click", (e) => { if (e.detail) e.target.closest("button")?.blur(); });
  window.addEventListener("pagehide", stop);
  return { player, state, start, stop, paint, get playing() { return playing; } };
}

async function logPlayed(ref) {
  const res = await fetch("/api/listen/played", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref }) });
  if (!res.ok) throw new Error("聞いた回数を記録できませんでした");
  return (await res.json()).plays;
}

// ------------------------------------------------------------------ 長文
function initPassage(root, d) {
  const listEl = root.querySelector(".lines");
  const pos = root.querySelector(".pos");
  const endEl = root.querySelector(".listen-end");
  const heard = new Set();
  let i = 0;
  let c = null;

  const items = d.lines.map((ln, k) => h("li", { class: ln.head ? "head" : "" },
    ln.who && ln.head ? h("span", { class: "who" }, ln.who) : null,
    h("button", { type: "button", class: "line", "aria-label": `${k + 1} 文目から聞く`, onclick: () => { i = k; c.start(); } },
      h("span", { class: "en", lang: "en" }, ln.text), ln.ja ? h("span", { class: "ja" }, ln.ja) : null)));
  setChildren(listEl, items);
  if (d.mine) root.querySelector('[data-act="ja"]').hidden = true;

  function view() {
    items.forEach((el, k) => el.classList.toggle("now", k === i));
    pos.textContent = `${i + 1} / ${d.lines.length}`;
  }
  function follow() {
    const r = items[i].getBoundingClientRect();
    if (r.top < 150 || r.bottom > window.innerHeight - 60) items[i].scrollIntoView({ block: "center", behavior: "smooth" });
  }
  async function run(isCurrent) {
    endEl.hidden = true;
    while (isCurrent()) {
      view();
      follow();
      c.player.preload(d.lines[i + 1]);
      if (!(await c.player.play(d.lines[i]))) return;
      heard.add(i);
      if (c.state.loop) {
        if (!(await c.player.wait(700))) return;
        continue;
      }
      if (i === d.lines.length - 1) return finish();
      const nextHead = d.lines[i + 1].head;
      if (!(await c.player.wait(nextHead ? 550 : 300))) return;
      i += 1;
    }
  }
  async function finish() {
    const whole = heard.size >= d.lines.length * 0.8; // 途中から聞いただけのときは数えない
    i = 0;
    heard.clear();
    let note = "";
    if (whole) {
      try { note = `これまでに ${await logPlayed(d.id)} 回聞きました。`; } catch (e) { note = e.message; }
    }
    setChildren(endEl,
      h("h2", {}, "おしまい"),
      note ? h("p", { class: "muted" }, note) : null,
      h("div", { class: "actions" },
        d.next ? h("a", { class: "btn primary", href: `/listen/${d.next.id}` }, `第 ${d.next.episode} 話「${d.next.title}」へ`) : null,
        h("button", { class: "btn", type: "button", onclick: () => c.start() }, "もう一度聞く"),
        h("a", { class: "btn", href: "/listen" }, "一覧へ")));
    endEl.hidden = false;
    endEl.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  c = createControls(root, "passage", { en: false, ja: false }, {
    run, onView: view, move: (step) => { i = Math.max(0, Math.min(d.lines.length - 1, i + step)); },
  });
  c.paint();
}

// ------------------------------------------------------------------ 言い回し
function initPhrases(root, d) {
  const card = root.querySelector(".phrase-card");
  const listEl = root.querySelector(".phrase-list");
  const chipsEl = root.querySelector(".chips");
  const pos = root.querySelector(".pos");
  const reps = root.querySelector("#reps");
  const echo = root.querySelector("#echo");
  let scene = memo.get("phrases.scene", "");
  if (scene && !d.scenes.some((s) => s.id === scene)) scene = "";
  let rows = [];
  let i = 0;
  let c = null;

  reps.value = String(memo.get("phrases.reps", 2));
  if (!reps.value) reps.value = "2";
  reps.addEventListener("change", () => memo.set("phrases.reps", reps.value));
  echo.checked = memo.get("phrases.echo", false);
  echo.addEventListener("change", () => memo.set("phrases.echo", echo.checked));

  const lead = (p) => ({ url: p.url, text: p.phrase, say: p.say });
  const marked = (ex) => {
    const at = ex.text.indexOf(ex.hit);
    return [ex.text.slice(0, at), h("mark", {}, ex.hit), ex.text.slice(at + ex.hit.length)];
  };
  // 聞いた回数がいちばん少ない言い回しから始める（前回の続きになる）
  function choose(id) {
    scene = id;
    memo.set("phrases.scene", id);
    rows = d.phrases.filter((p) => !scene || p.scene === scene);
    const least = Math.min(...rows.map((p) => p.plays));
    i = rows.findIndex((p) => p.plays === least);
    setChildren(chipsEl, [{ id: "", name: "すべて" }, ...d.scenes].map((s) =>
      h("button", { type: "button", class: "chip", "aria-pressed": String(s.id === scene), onclick: () => { c.stop(); choose(s.id); c.paint(); } }, s.name)));
    setChildren(listEl, rows.map((p, k) => h("li", {},
      h("button", { type: "button", onclick: () => { i = k; c.start(); } },
        h("span", { class: "en", lang: "en" }, p.phrase), h("span", { class: "ja" }, p.ja), h("span", { class: "plays muted" })))));
  }
  function view() {
    const p = rows[i];
    pos.textContent = `${i + 1} / ${rows.length}`;
    if (card.dataset.id !== p.id) {
      card.dataset.id = p.id;
      setChildren(card,
        h("div", { "data-step": 0 }, h("p", { class: "phrase en", lang: "en" }, p.phrase), h("p", { class: "ja" }, p.ja)),
        ...p.examples.map((ex, k) => h("div", { class: "ex", "data-step": k + 1 },
          h("p", { class: "en", lang: "en" }, marked(ex)), h("p", { class: "ja" }, ex.ja))),
        p.note ? h("p", { class: "note muted small" }, p.note) : null);
    }
    [...listEl.children].forEach((li, k) => {
      li.classList.toggle("now", k === i);
      li.querySelector(".plays").textContent = rows[k].plays ? `✓ ${rows[k].plays}` : "";
    });
  }
  const mark = (step) => card.querySelectorAll("[data-step]").forEach((el) => el.classList.toggle("now", Number(el.dataset.step) === step));

  async function run(isCurrent) {
    try {
      while (isCurrent()) {
        view();
        const p = rows[i];
        const steps = [lead(p), ...p.examples];
        for (let n = 0; n < Number(reps.value); n++) {
          for (let k = 0; k < steps.length; k++) {
            mark(k);
            c.player.preload(steps[k + 1]);
            const t = performance.now();
            if (!(await c.player.play(steps[k]))) return;
            // まねする間は、いま聞いた音声と同じ長さ + 少し
            if (!(await c.player.wait(echo.checked ? (performance.now() - t) * 1.1 + 500 : 500))) return;
          }
        }
        mark(-1);
        logPlayed(p.id).then((count) => { p.plays = count; view(); }).catch((e) => { root.querySelector(".listen-msg").textContent = e.message; });
        if (!c.state.loop) i = (i + 1) % rows.length; // 最後まで来たら先頭に戻る
        if (!(await c.player.wait(700))) return;
      }
    } finally {
      if (isCurrent()) mark(-1);
    }
  }
  choose(scene);
  c = createControls(root, "phrases", { en: true, ja: true }, {
    run, onView: view, move: (step) => { i = (i + step + rows.length) % rows.length; mark(-1); },
  });
  c.paint();
}

if (passageRoot) initPassage(passageRoot, listenData);
if (phrasesRoot) initPhrases(phrasesRoot, listenData);
