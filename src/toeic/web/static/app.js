// TOEIC Trainer — 出題画面とツールチップ。正解はサーバ側にあり、ここには届かない。
"use strict";

// ------------------------------------------------------------------ ツールチップ
(() => {
  const tip = document.querySelector(".tooltip");
  if (!tip) return;
  const show = (el, x, y) => {
    tip.textContent = el.dataset.tip;
    tip.hidden = false;
    const r = tip.getBoundingClientRect();
    const left = Math.min(window.innerWidth - r.width - 8, Math.max(8, x - r.width / 2));
    const top = y - r.height - 12 < 8 ? y + 16 : y - r.height - 12;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  };
  document.addEventListener("pointermove", (e) => {
    const el = e.target.closest("[data-tip]");
    if (el) show(el, e.clientX, e.clientY);
    else tip.hidden = true;
  });
  document.addEventListener("pointerleave", () => (tip.hidden = true));
  // キーボードで移動したとき・タップしたとき（フォーカスが当たる要素）にも出す
  document.addEventListener("focusin", (e) => {
    const el = e.target.closest?.("[data-tip]");
    if (!el || !el.matches(":focus-visible, .info")) return;
    const r = el.getBoundingClientRect();
    show(el, r.left + r.width / 2, r.top);
  });
  document.addEventListener("focusout", () => (tip.hidden = true));
})();

// ------------------------------------------------------------------ 最初に聞くこと
// data-open-on-load の <dialog>（PC の起動時に起動するか、など）は、ページを開いたら表示する
document.querySelectorAll("dialog[data-open-on-load]").forEach((d) => {
  if (typeof d.showModal === "function") d.showModal();
});

// ------------------------------------------------------------------ 詳細パネル
// data-detail="<template の id>" の要素を押すと、その <template> の中身を右から出るパネルに表示する。
// <template data-hash="words"> は /progress#words のような URL で開いたときにも自動で表示する
// （検索や絞り込みでページを読み直しても、一覧を開いたままにできる）。data-size="wide" なら幅を広くする。
(() => {
  const dlg = document.getElementById("detail");
  if (!dlg || typeof dlg.showModal !== "function") return;
  const title = dlg.querySelector(".detail-title");
  const body = dlg.querySelector(".detail-body");
  let opener = null;
  let fromHash = false;
  const show = (tpl, el) => {
    if (!dlg.open) opener = el;
    title.textContent = tpl.dataset.title || (el ? el.textContent.trim() : "");
    dlg.classList.toggle("wide", tpl.dataset.size === "wide");
    body.replaceChildren(tpl.content.cloneNode(true));
    body.scrollTop = 0;
    if (!dlg.open) dlg.showModal();
  };
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-detail]");
    if (!el) return;
    const tpl = document.getElementById(el.dataset.detail);
    if (!tpl) return;
    e.preventDefault();
    show(tpl, el);
  });
  // 背景（パネルの外）か「閉じる」を押したら閉じる。Esc はブラウザが処理する
  dlg.addEventListener("click", (e) => {
    if (e.target === dlg || e.target.closest("[data-close]")) dlg.close();
  });
  dlg.addEventListener("close", () => {
    body.replaceChildren();
    if (opener && document.contains(opener)) opener.focus();
    opener = null;
    // URL の #words などで開いたときは、閉じたら URL からも外す（再読み込みで開き直さない）
    if (fromHash) history.replaceState(null, "", location.pathname + location.search);
    fromHash = false;
  });
  const openFromHash = () => {
    const key = decodeURIComponent(location.hash.slice(1));
    if (!key) return;
    const tpl = [...document.querySelectorAll("template[data-hash]")].find((t) => t.dataset.hash === key);
    if (!tpl) return;
    fromHash = true;
    show(tpl, null);
  };
  openFromHash();
  window.addEventListener("hashchange", openFromHash);
})();

// ------------------------------------------------------------------ 読み上げ（ブラウザの音声合成）
const speech = (() => {
  const synth = window.speechSynthesis;
  let voice = null;
  const pick = () => {
    if (!synth) return null;
    const en = synth.getVoices().filter((v) => /^en([-_]|$)/i.test(v.lang));
    voice = en.find((v) => /en[-_]US/i.test(v.lang)) || en[0] || null;
    return voice;
  };
  // 英語の音声があるときだけ「聞き取り」の形式を出してもらう
  const ready = new Promise((resolve) => {
    if (!synth) return resolve(false);
    if (pick()) return resolve(true);
    synth.addEventListener("voiceschanged", () => resolve(!!pick()), { once: true });
    setTimeout(() => resolve(!!pick()), 1500);
  });
  function say(text) {
    if (!synth || !text) return;
    synth.cancel();
    const u = new SpeechSynthesisUtterance(text);
    if (voice) u.voice = voice;
    u.lang = voice ? voice.lang : "en-US";
    u.rate = 0.9;
    synth.speak(u);
  }
  // 1 文を読み上げる。最後まで読んだら true、途中で止めたら false
  let stopRead = null;
  function read(text, rate) {
    stop();
    return new Promise((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      if (voice) u.voice = voice;
      u.lang = voice ? voice.lang : "en-US";
      u.rate = rate;
      const done = (ok) => { if (stopRead === cancel) stopRead = null; resolve(ok); };
      const cancel = () => done(false);
      stopRead = cancel;
      u.onend = () => done(true);
      u.onerror = () => done(false);
      synth.speak(u);
    });
  }
  function stop() {
    if (stopRead) stopRead();
    if (synth) synth.cancel();
  }
  return { ready, say, read, stop, get ok() { return !!voice; } };
})();

speech.ready.then((ok) => {
  if (!ok) document.querySelectorAll("button.speak[data-speak]").forEach((b) => (b.hidden = true));
});

document.addEventListener("click", async (e) => {
  const sp = e.target.closest("[data-speak]");
  if (sp) {
    e.preventDefault();
    speech.say(sp.dataset.speak);
    return;
  }
  const cp = e.target.closest("[data-copy]");
  if (cp) {
    e.preventDefault();
    try {
      await navigator.clipboard.writeText(cp.dataset.copy);
      const old = cp.textContent;
      cp.textContent = "コピーしました";
      setTimeout(() => (cp.textContent = old), 1500);
    } catch {
      window.prompt("コピーしてください", cp.dataset.copy);
    }
  }
});

// ------------------------------------------------------------------ 音声パックのダウンロード（リスニングの各画面）
(() => {
  const dl = document.getElementById("audio-download");
  if (!dl) return;
  const btn = dl.querySelector("button");
  const msg = dl.querySelector(".dl-status");
  const mb = (b) => (b / 1e6).toFixed(1);
  const call = async (opt) => {
    const res = await fetch("/api/listening/fetch", opt);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `エラー (${res.status})`);
    return data;
  };
  const fail = (e) => { msg.textContent = e.message; btn.disabled = false; };
  const poll = async () => {
    const s = await call();
    msg.textContent = s.error || (s.running ? `${s.message}（${mb(s.done_bytes)} / ${mb(s.total_bytes)} MB）` : s.message);
    if (s.running) setTimeout(() => poll().catch(fail), 1000);
    else if (!s.error) setTimeout(() => location.reload(), 800);
    else btn.disabled = false;
  };
  btn.addEventListener("click", () => {
    btn.disabled = true;
    call({ method: "POST" }).then(poll).catch(fail);
  });
})();

// ------------------------------------------------------------------ 出題
const root = document.getElementById("study");
if (root) initStudy(root);

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const BLANK = "-------";

// replaceChildren は null を文字列 "null" として表示するので除く
function setChildren(el, ...kids) {
  el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
}

function stemNode(stem, filled) {
  const p = h("p", { class: "prompt-stem" });
  const parts = stem.split(BLANK);
  parts.forEach((part, i) => {
    p.append(part);
    if (i < parts.length - 1) p.append(h("span", { class: "blank" + (filled ? " filled" : "") }, filled || " "));
  });
  return p;
}

function lexemeDetails(info) {
  const dl = h("dl");
  const add = (label, ...value) => {
    if (value.every((v) => v == null || v === "" || (Array.isArray(v) && !v.length))) return;
    dl.append(h("dt", {}, label), h("dd", {}, ...value));
  };
  if (info.example) add("例文", h("span", { class: "en" }, info.example), info.example_ja ? h("br") : null, info.example_ja || null);
  if (info.collocations && info.collocations.length) add("よく使う形", h("span", { class: "en" }, info.collocations.join(" / ")));
  if (info.family && info.family.length) add("派生語", h("span", { class: "en" }, info.family.join("、")));
  if (info.other_senses && info.other_senses.length) add("他の意味", info.other_senses.join(" / "));
  if (info.en) add("英英", h("span", { class: "en" }, info.en));
  if (info.ref_ja) add("辞書", h("span", { class: "muted" }, info.ref_ja));
  if (info.level) add("レベル", info.level);
  return dl;
}

function pct(p) {
  return Math.round(p * 100);
}

const AUTO_NEXT_MS = 450;

function initStudy(root) {
  const kind = root.dataset.kind;
  const mode = root.dataset.mode;
  const size = parseInt(root.dataset.size, 10);
  const qEl = document.getElementById("question");
  const fbEl = document.getElementById("feedback");
  const countEl = document.getElementById("count");
  const fill = document.getElementById("progress-fill");

  const st = { count: 0, correct: 0, graded: 0, q: null, shownAt: 0, busy: false, phase: "idle", hinted: false, last: null, timer: 0 };

  const setProgress = () => {
    countEl.textContent = st.count;
    fill.style.width = `${Math.min(100, (100 * st.count) / size)}%`;
  };

  async function api(path, body) {
    const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `エラー (${res.status})`);
    return data;
  }

  function showError(msg) {
    setChildren(qEl, h("p", { class: "verdict ng" }, msg), h("button", { class: "btn", onclick: next }, "もう一度読み込む"));
  }

  async function next() {
    clearTimeout(st.timer);
    if (st.busy) return;
    fbEl.hidden = true;
    setChildren(fbEl);
    if (st.count >= size) return finish("session");
    st.busy = true;
    try {
      const params = new URLSearchParams();
      if (kind === "grammar") {
        params.set("mode", mode);
        if (st.last) params.set("exclude", st.last);
      } else if (await speech.ready) {
        params.set("audio", "1");
      }
      const q = await api(`/api/${kind}/next?${params}`);
      if (q.done) return finish(q.reason || "empty", q);
      st.q = q;
      st.hinted = false;
      render(q);
      st.shownAt = performance.now();
      st.phase = "asking";
    } catch (e) {
      showError(e.message);
    } finally {
      st.busy = false;
    }
  }

  function finish(reason, data) {
    st.phase = "done";
    const acc = st.graded ? Math.round((100 * st.correct) / st.graded) : null;
    const title = {
      session: "セッション終了",
      empty: "出題できる単語がありません",
      no_items: "出題できる問題がありません",
      diagnostic_done: "診断テスト終了",
    }[reason] || "終了";
    const box = h("div", { class: "done" }, h("p", { class: "eyebrow" }, title));
    if (st.graded) box.append(h("p", { class: "hero" }, `${acc}`, h("span", { class: "unit" }, "%")), h("p", { class: "muted" }, `${st.graded} 問中 ${st.correct} 問正解`));
    if (reason === "empty" && data && data.summary) {
      box.append(h("p", { class: "muted" }, `選んだデッキの語をすべて学習済みで、期限が来た復習もありません。今日の新出 ${data.summary.new_today} 語 ・ 復習 ${data.summary.reviews_today} 回`));
      box.append(h("p", {}, h("a", { href: "/settings" }, "設定"), "で出題するデッキ（ngsl など）を追加できます。"));
    }
    if (reason === "no_items") box.append(h("p", {}, "文法問題がまだありません。", h("a", { href: "/generate" }, "教材の生成"), "の手順で作成してください。"));
    if (reason === "diagnostic_done") box.append(h("p", {}, h("a", { href: "/progress#grammar" }, "学習状況"), "で結果を確認できます。"));
    const actions = h("div", { class: "actions", style: "justify-content:center" });
    if (reason === "session") actions.append(h("button", { class: "btn primary", onclick: () => { st.count = 0; st.correct = 0; st.graded = 0; setProgress(); next(); } }, "続ける"));
    actions.append(h("a", { class: "btn", href: "/" }, "ホームへ"));
    box.append(actions);
    setChildren(qEl, box);
  }

  // ---------------------------------------------------------------- 描画
  function render(q) {
    st.scramble = null;
    if (q.type === "typing") return renderTyping(q);
    if (q.type === "scramble") return renderScramble(q);
    if (q.type === "judge") return renderJudge(q);
    return renderMcq(q);
  }

  function tag(q) {
    if (q.kind === "grammar") return h("span", { class: "tag" }, q.mode === "kc_review" ? "確認問題" : q.mode === "diagnostic" ? "診断" : "Part 5");
    return h("span", { class: "tag" }, `${{ new: "新しい単語", learn: "学習中" }[q.mode] || "復習"}・${q.format_name}`);
  }

  function speakBtn(text) {
    if (!speech.ok || !text) return null;
    return h("button", { class: "btn small ghost speak", type: "button", "data-speak": text, "aria-label": "発音を聞く" }, "🔊");
  }

  function listenBox(q) {
    setTimeout(() => speech.say(q.speak), 200);
    return h("div", { class: "listen-box" }, h("button", { class: "btn listen", type: "button", "data-speak": q.speak }, "🔊 もう一度聞く"));
  }

  function promptNode(q) {
    if (q.listen) return listenBox(q);
    if (q.context) return h("p", { class: "prompt-stem" }, q.context.before, h("mark", {}, q.context.word), q.context.after);
    if (q.stem_style) return stemNode(q.prompt);
    if (q.prompt_ja) return h("p", { class: "prompt-ja" }, q.prompt);
    return h("p", { class: "prompt-word" }, q.prompt, " ", speakBtn(q.speak));
  }

  function subNodes(q) {
    return [
      q.sub ? h("p", { class: "sub" }, q.sub) : null,
      q.translation ? h("p", { class: "sub" }, h("span", { class: "muted" }, "和訳: "), q.translation) : null,
    ];
  }

  function idkButton(label = "わからない") {
    return h("button", { class: "btn small ghost idk", onclick: () => submit({ choice: null }) }, label);
  }

  // キーボードでの答え方をボタンに添える（タッチ操作の端末では CSS で隠す）
  function hotkey(name) {
    return h("kbd", { class: "hotkey", "aria-hidden": "true" }, name);
  }

  function renderMcq(q) {
    const en = !!(q.en_choices || q.kind === "grammar");
    const choices = h("div", { class: "choices", role: "group", "aria-label": "選択肢" });
    q.choices.forEach((c, i) => {
      choices.append(
        h(
          "button",
          { class: "choice" + (en ? " en" : ""), "data-i": i, onclick: () => submit({ choice: i }) },
          h("span", { class: "key" }, "ABCD"[i] || i + 1),
          h("span", {}, c),
        ),
      );
    });
    setChildren(qEl, tag(q), promptNode(q), subNodes(q), choices, idkButton());
  }

  function renderJudge(q) {
    const choices = h("div", { class: "choices judge", role: "group", "aria-label": "合っているか" });
    q.choices.forEach((c, i) => {
      const label = c.replace(/^[○×]\s*/, "");
      choices.append(h("button", { class: "choice", "data-i": i, onclick: () => submit({ choice: i }) }, h("span", { class: "key" }, i === 0 ? "○" : "×"), h("span", {}, label), hotkey(i === 0 ? "Enter" : "Space")));
    });
    setChildren(qEl,
      tag(q),
      promptNode(q),
      subNodes(q),
      h("p", { class: "statement" }, "意味は「", h("strong", {}, q.statement), "」？"),
      choices,
      idkButton(),
    );
  }

  function typingForm(q, input) {
    const hint = q.hint ? h("p", { class: "hint" }, q.hint, `（${q.length} 文字）`) : null;
    const form = h(
      "form",
      { class: "typing", onsubmit: (e) => { e.preventDefault(); submit({ text: input.value }); } },
      input,
      h("button", { class: "btn primary" }, "答える"),
    );
    const reveal = q.reveal ? h("button", {
      class: "btn small ghost idk",
      type: "button",
      onclick: () => { st.hinted = true; hint.textContent = q.reveal + " …"; reveal.disabled = true; input.focus(); },
    }, "ヒント（評価が下がります）") : null;
    return [form, hint, reveal];
  }

  function renderTyping(q) {
    const input = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "aria-label": "英語を入力", maxlength: 60 });
    const instruction = q.listen ? h("p", { class: "instruction" }, q.prompt) : null;
    setChildren(qEl, tag(q), promptNode(q), instruction, subNodes(q), typingForm(q, input));
    input.focus();
  }

  function renderScramble(q) {
    const picked = [];
    const out = h("p", { class: "scramble-out en", "aria-live": "polite" });
    const btns = q.tiles.map((t, i) => h("button", { class: "tile-btn en", type: "button", onclick: () => pick(i) }, t));
    const undo = h("button", { class: "btn small ghost", type: "button", onclick: () => back() }, "1 つ戻す");
    const done = h("button", { class: "btn primary", type: "button", onclick: () => send() }, "答える");
    const text = () => picked.map((i) => q.tiles[i]).join(q.joiner);
    function update() {
      out.textContent = text() || "　";
      btns.forEach((b, i) => (b.disabled = picked.includes(i)));
      undo.disabled = !picked.length;
      done.disabled = picked.length !== q.tiles.length;
    }
    function pick(i) {
      if (st.phase !== "asking" || picked.includes(i)) return;
      picked.push(i);
      update();
    }
    function back() {
      if (st.phase !== "asking") return;
      picked.pop();
      update();
    }
    function send() {
      if (picked.length === q.tiles.length) submit({ text: text() });
    }
    st.scramble = {
      key(k) {
        const i = q.tiles.findIndex((t, j) => !picked.includes(j) && t.toLowerCase().startsWith(k.toLowerCase()));
        if (i >= 0) pick(i);
      },
      back,
      send,
    };
    setChildren(qEl,
      tag(q),
      promptNode(q),
      subNodes(q),
      out,
      h("div", { class: "tiles-row", role: "group", "aria-label": q.joiner ? "単語" : "文字" }, btns),
      h("div", { class: "actions" }, done, undo, idkButton("わからない")),
    );
    update();
  }

  // ---------------------------------------------------------------- 採点
  async function submit(ans) {
    if (st.phase !== "asking" || st.busy) return;
    st.busy = true;
    st.phase = "grading";
    const q = st.q;
    const ms = Math.round(performance.now() - st.shownAt);
    try {
      const body = { token: q.token, ms, ...ans };
      if (q.kind === "vocab") body.hinted = st.hinted;
      const fb = await api(`/api/${q.kind}/answer`, body);
      st.count += 1;
      st.graded += 1;
      if (fb.correct) st.correct += 1;
      st.last = q.item_id || null;
      setProgress();
      if (fb.auto_next) flashCorrect(fb);
      else showFeedback(q, fb);
      st.phase = "feedback";
    } catch (e) {
      st.phase = "asking";
      showError(e.message);
    } finally {
      st.busy = false;
    }
  }

  // 正解したら、正解の選択肢を一瞬見せてから次へ進む（Enter ですぐ進める）
  function flashCorrect(fb) {
    if (st.q.type === "mcq" || st.q.type === "judge") markChoices(fb);
    else qEl.querySelectorAll("input, button").forEach((el) => (el.disabled = true));
    setChildren(fbEl, h("p", { class: "verdict ok", role: "status" }, "✓ 正解"));
    fbEl.hidden = false;
    st.timer = setTimeout(next, AUTO_NEXT_MS);
  }

  function markChoices(fb) {
    qEl.querySelectorAll(".choice").forEach((b) => {
      const i = parseInt(b.dataset.i, 10);
      b.disabled = true;
      if (i === fb.answer) { b.classList.add("correct"); b.append(h("span", { class: "mark" }, st.q.type === "judge" ? "✓" : "✓ 正解")); }
      else if (i === fb.chosen) { b.classList.add("wrong"); b.append(h("span", { class: "mark" }, "✗")); }
    });
    qEl.querySelectorAll(".idk").forEach((b) => (b.disabled = true));
    if (st.q.stem_style && fb.answer != null) {
      const stem = qEl.querySelector(".prompt-stem");
      if (stem) stem.replaceWith(stemNode(st.q.prompt, st.q.choices[fb.answer]));
    }
  }

  function showFeedback(q, fb) {
    const parts = [];
    const choiceType = q.type === "mcq" || q.type === "judge";
    if (choiceType) markChoices(fb);
    else qEl.querySelectorAll("input, button").forEach((el) => (el.disabled = true));
    const verdict = fb.correct ? "✓ 正解" : fb.chosen == null && choiceType ? "— わからない" : "✗ 不正解";
    parts.push(h("p", { class: "verdict " + (fb.correct ? "ok" : "ng") }, verdict, fb.seconds ? h("span", { class: "muted", style: "font-weight:400;font-size:0.9rem" }, `　${fb.seconds} 秒`) : null));
    if (fb.answer_text) {
      const stem = qEl.querySelector(".prompt-stem");
      if (q.stem_style && stem) stem.replaceWith(stemNode(q.prompt, fb.answer_text));
      else parts.push(h("p", { class: "lemma" }, fb.answer_text));
    }

    if (fb.info) {
      const info = fb.info;
      parts.push(h("p", { class: "row" }, h("strong", { class: "en", style: "font-family:var(--font-en);font-size:1.15rem" }, info.lemma), " ", h("span", { class: "pos" }, info.pos_ja), " ", speakBtn(info.lemma), "　", info.ja));
      parts.push(h("div", { class: "details" }, lexemeDetails(info)));
    }
    if (fb.translation) parts.push(h("p", { class: "row" }, h("span", { class: "muted" }, "訳: "), fb.translation));
    if (fb.explanation) parts.push(h("p", { class: "row" }, fb.explanation));
    if (fb.misconception) parts.push(h("p", { class: "row" }, h("span", { class: "badge" }, "選んだ選択肢のつまずき"), " ", fb.misconception));
    if (fb.kcs && fb.kcs.length) {
      const box = h("div", { class: "row" });
      fb.kcs.forEach((k) => {
        if (k.p_after == null) return;
        const d = pct(k.p_after) - pct(k.p_before);
        box.append(
          h(
            "div",
            { class: "kc-change" },
            h("a", { href: `/kcs/${k.id}` }, k.name),
            h("span", { class: "meter", role: "meter", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": pct(k.p_after), "aria-label": `${k.name} の習熟度` },
              h("span", { style: `width:${pct(k.p_after)}%` }), h("i", { class: "goal", style: "left:85%" })),
            h("span", { class: "delta" }, `${pct(k.p_after)}%（${d >= 0 ? "+" : ""}${d}）`),
          ),
        );
      });
      parts.push(box);
    }
    if (fb.mastered && fb.mastered.length) parts.push(h("p", { class: "row" }, h("span", { class: "badge" }, "習熟"), " ", fb.mastered.join("、")));

    const actions = h("div", { class: "actions" });
    const nextBtn = h("button", { class: "btn primary", onclick: next }, st.count >= size ? "結果を見る" : "次へ");
    actions.append(nextBtn);
    if (fb.next_review) actions.append(h("span", { class: "muted", style: "align-self:center" }, `次の復習: ${fb.next_review}`));
    const itemId = fb.item_id;
    if (itemId) {
      const flag = h("button", {
        class: "btn small ghost",
        style: "margin-left:auto",
        onclick: async () => {
          const note = window.prompt("どこがおかしいですか？（例: 正解が 2 つある、英文が不自然）");
          if (note === null) return;
          try {
            await api(`/api/items/${encodeURIComponent(itemId)}/flag`, { note });
            flag.textContent = "報告しました";
            flag.disabled = true;
          } catch (e) {
            flag.textContent = e.message;
          }
        },
      }, "この問題を報告");
      actions.append(flag);
    }
    parts.push(actions);
    setChildren(fbEl, ...parts);
    fbEl.hidden = false;
    nextBtn.focus();
  }

  // ---------------------------------------------------------------- キー操作
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const typing = e.target instanceof HTMLInputElement;
    if (st.phase === "feedback" && e.key === "Enter" && !(e.target instanceof HTMLButtonElement)) {
      e.preventDefault();
      next();
      return;
    }
    if (st.phase !== "asking" || typing || !st.q) return;
    if (st.q.type === "scramble" && st.scramble) {
      if (e.key === "Backspace") { e.preventDefault(); st.scramble.back(); }
      else if (e.key === "Enter") { e.preventDefault(); st.scramble.send(); }
      else if (e.key.length === 1 && /\S/.test(e.key)) { e.preventDefault(); st.scramble.key(e.key); }
      return;
    }
    // ○×: Enter = ○、Space = ×
    if (st.q.type === "judge" && (e.key === "Enter" || e.key === " ")) {
      // Tab キーで選んだボタンの上では、そのボタンを押す（ブラウザの標準の動き）
      if (e.target instanceof HTMLButtonElement && e.target.matches(":focus-visible")) return;
      e.preventDefault();
      if (e.repeat) return; // 押しっぱなしで次の問題まで答えない
      const yes = e.key === "Enter";
      submit({ choice: yes ? 0 : 1 });
      return;
    }
    if (st.q.type === "mcq" || st.q.type === "judge") {
      const k = e.key.toLowerCase();
      const n = st.q.type === "judge" && (k === "o" || k === "x") ? (k === "o" ? 1 : 2) : parseInt(e.key, 10);
      if (n >= 1 && n <= st.q.choices.length) { e.preventDefault(); submit({ choice: n - 1 }); }
      else if (e.key === "0") { e.preventDefault(); submit({ choice: null }); }
    }
  });

  setProgress();
  next();
}
