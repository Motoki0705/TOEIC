"use strict";
// リスニングの出題画面。app.js の h / setChildren / stemNode / pct を使う。
// 音声は発話ごとのファイル（クリップ）を順に再生する。Part 2 は質問のあとに応答 (A)(B)(C) が続く。

const lroot = document.getElementById("listening");
if (lroot) initListening(lroot);

function initListening(root) {
  const size = parseInt(root.dataset.size, 10);
  const qEl = document.getElementById("question");
  const fbEl = document.getElementById("feedback");
  const countEl = document.getElementById("count");
  const fill = document.getElementById("progress-fill");
  const speedSel = document.getElementById("speed");
  const st = {
    count: 0, correct: 0, graded: 0, q: null, phase: "idle", busy: false, last: null,
    answers: [], plays: 0, maxRate: 0, minRate: 9, shownAt: 0, player: null, interacted: false,
  };

  const setProgress = () => {
    countEl.textContent = st.count;
    fill.style.width = `${Math.min(100, (100 * st.count) / size)}%`;
  };
  const rate = () => parseFloat(speedSel ? speedSel.value : root.dataset.speed) || 1;
  if (speedSel) speedSel.addEventListener("change", () => { if (st.player) st.player.setRate(rate()); });

  async function api(path, body) {
    const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `エラー (${res.status})`);
    return data;
  }

  // ---------------------------------------------------------------- 再生
  function makePlayer(q, onClip) {
    const audios = q.clips.map((c) => { const a = new Audio(c.url); a.preload = "auto"; return a; });
    let token = 0;
    let current = null;
    const gapAfter = (i) => {
      const c = q.clips[i], n = q.clips[i + 1];
      if (!n) return 0;
      if (c.kind === "line" && n.kind === "choice") return 1300; // 質問 → (A)
      if (n.kind === "choice") return 1000; // 応答と応答の間
      return n.speaker === c.speaker ? 350 : 500;
    };
    const sleep = (ms, t) => new Promise((r) => setTimeout(() => r(t === token), ms));
    function playOne(i, t) {
      return new Promise((resolve, reject) => {
        const a = audios[i];
        current = a;
        a.playbackRate = rate();
        a.currentTime = 0;
        const done = () => { a.removeEventListener("ended", done); a.removeEventListener("error", fail); resolve(t === token); };
        const fail = () => { a.removeEventListener("ended", done); a.removeEventListener("error", fail); reject(new Error("音声を読み込めませんでした")); };
        a.addEventListener("ended", done);
        a.addEventListener("error", fail);
        a.play().catch((e) => { a.removeEventListener("ended", done); a.removeEventListener("error", fail); reject(e); });
      });
    }
    return {
      async play(from = 0, to = q.clips.length - 1) {
        const t = ++token;
        if (current) current.pause();
        for (let i = from; i <= to; i++) {
          onClip(i);
          if (!(await playOne(i, t))) return false;
          if (i < to && !(await sleep(gapAfter(i), t))) return false;
        }
        onClip(-1);
        return true;
      },
      stop() { token++; if (current) current.pause(); onClip(-1); },
      setRate(r) { audios.forEach((a) => (a.playbackRate = r)); },
    };
  }

  // ---------------------------------------------------------------- 出題
  async function next() {
    if (st.busy) return;
    if (st.player) st.player.stop();
    fbEl.hidden = true;
    setChildren(fbEl);
    if (st.count >= size) return finish("session");
    st.busy = true;
    try {
      const params = new URLSearchParams();
      if (st.last) params.set("exclude", st.last);
      const q = await api(`/api/listening/next?${params}`);
      if (q.done) return finish(q.reason);
      st.q = q;
      st.answers = q.questions.map(() => null);
      st.plays = 0;
      st.maxRate = 0;
      st.minRate = 9;
      render(q);
      st.shownAt = performance.now();
      st.phase = "asking";
      // 最初の 1 問は、ブラウザが自動再生を止めることがあるので、再生ボタンを押してもらう
      if (st.interacted) startPlay();
    } catch (e) {
      setChildren(qEl, h("p", { class: "verdict ng" }, e.message), h("button", { class: "btn", onclick: next }, "もう一度読み込む"));
    } finally {
      st.busy = false;
    }
  }

  function finish(reason) {
    st.phase = "done";
    const titles = {
      session: "セッション終了",
      no_items: "出題できる問題がありません",
      no_audio: "音声がありません",
    };
    const box = h("div", { class: "done" }, h("p", { class: "eyebrow" }, titles[reason] || "終了"));
    if (st.graded) {
      const acc = Math.round((100 * st.correct) / st.graded);
      box.append(h("p", { class: "hero" }, `${acc}`, h("span", { class: "unit" }, "%")), h("p", { class: "muted" }, `${st.graded} 問中 ${st.correct} 問正解`));
    }
    if (reason === "no_items") box.append(h("p", {}, "リスニングの問題がまだありません。", h("a", { href: "/generate" }, "教材の生成"), "の手順で作成してください。"));
    if (reason === "no_audio") box.append(h("p", {}, "問題はありますが、音声ファイルが手元にありません。上の「音声をダウンロード」を押すか、教材を作る人が ", h("code", {}, "uv run toeic listening audio"), " で作ってください。設定で出題する訛りを絞っている場合は、設定も確かめてください。"));
    const actions = h("div", { class: "actions", style: "justify-content:center" });
    if (reason === "session") actions.append(h("button", { class: "btn primary", onclick: () => { st.count = 0; st.correct = 0; st.graded = 0; setProgress(); next(); } }, "続ける"));
    actions.append(h("a", { class: "btn", href: "/" }, "ホームへ"));
    box.append(actions);
    setChildren(qEl, box);
  }

  // ---------------------------------------------------------------- 描画
  function render(q) {
    const playBtn = h("button", { class: "btn primary play", type: "button", onclick: () => startPlay() }, "▶ 再生", hotkey("R"));
    const status = h("span", { class: "play-status muted", "aria-live": "polite" });
    const scriptBtn = h("button", { class: "btn small ghost", type: "button", onclick: showScript }, "スクリプトを見る");
    const bar = h("div", { class: "player" }, playBtn, status, h("span", { class: "spacer" }), scriptBtn);
    const script = h("div", { class: "script", hidden: true });
    const tag = h("span", { class: "tag" }, q.mode === "kc_review" ? `確認問題・${q.type_ja}` : q.type_ja);
    const body = [];
    if (q.type === "part2") {
      const choices = h("div", { class: "choices abc", role: "group", "aria-label": "応答" });
      q.questions[0].labels.forEach((L, i) => choices.append(
        h("button", { class: "choice", "data-q": 0, "data-i": i, onclick: () => choose(0, i, true) }, h("span", { class: "key" }, L), h("span", { class: "resp" }, "…"), hotkey(String(i + 1))),
      ));
      body.push(choices, idkButton());
    } else if (q.type === "lc_dictation") {
      const qq = q.questions[0];
      const input = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "aria-label": "空欄に入る語句", maxlength: 80 });
      body.push(
        stemNode(qq.blank),
        h("form", { class: "typing", onsubmit: (e) => { e.preventDefault(); st.answers[0] = input.value; submit(); } }, input, h("button", { class: "btn primary" }, "答える")),
      );
    } else {
      q.questions.forEach((qq, qi) => {
        const multi = q.questions.length > 1;
        const box = h("div", { class: "lq" + (multi ? " multi" : "") });
        if (qq.question) box.append(h("p", { class: "lq-question en" }, multi ? `${qi + 1}. ` : "", qq.question));
        const en = q.type !== "lc_short";
        const choices = h("div", { class: "choices", role: "group", "aria-label": `設問 ${qi + 1} の選択肢` });
        qq.choices.forEach((c, i) => choices.append(
          h("button", { class: "choice" + (en ? " en" : ""), "data-q": qi, "data-i": i, onclick: () => choose(qi, i, !multi) }, h("span", { class: "key" }, "ABCD"[i]), h("span", {}, c)),
        ));
        box.append(choices);
        body.push(box);
      });
      if (q.questions.length > 1) body.push(h("div", { class: "actions" }, h("button", { class: "btn primary", id: "submit-all", onclick: submit }, "答える", hotkey("Enter"))));
      else body.push(idkButton());
    }
    setChildren(qEl, tag, h("p", { class: "instruction" }, q.instructions), bar, script, ...body);
    st.ui = { playBtn, status, scriptBtn, script };
    st.player = makePlayer(q, (i) => highlight(i));
    if (q.type === "lc_dictation") qEl.querySelector("input").focus({ preventScroll: true });
  }

  function hotkey(name) {
    return h("kbd", { class: "hotkey", "aria-hidden": "true" }, name);
  }

  function idkButton() {
    return h("button", { class: "btn small ghost idk", type: "button", onclick: () => { st.answers = st.answers.map(() => null); submit(); } }, "わからない", hotkey("0"));
  }

  function highlight(i) {
    const q = st.q;
    qEl.querySelectorAll(".choices.abc .choice").forEach((b) => b.classList.remove("speaking"));
    if (!st.ui) return;
    if (i < 0) { st.ui.status.textContent = ""; return; }
    const c = q.clips[i];
    if (c.kind === "choice") {
      const b = qEl.querySelector(`.choices.abc .choice[data-i="${c.index}"]`);
      if (b) b.classList.add("speaking");
      st.ui.status.textContent = `(${"ABC"[c.index]})`;
    } else {
      st.ui.status.textContent = q.clips.length > 1 ? `再生中 ${i + 1} / ${q.clips.length}` : "再生中";
    }
  }

  async function startPlay() {
    const q = st.q;
    if (!q || !st.player) return;
    if (st.phase === "asking" && q.replay === "once" && st.plays >= 1) return;
    st.interacted = true;
    if (st.phase === "asking") {
      st.plays += 1;
      st.maxRate = Math.max(st.maxRate, rate());
      st.minRate = Math.min(st.minRate, rate());
      if (q.replay === "once") st.ui.playBtn.disabled = true;
      else st.ui.playBtn.firstChild.textContent = "↻ もう一度聞く";
    }
    try {
      await st.player.play();
    } catch (e) {
      if (e && e.name === "NotAllowedError") {
        if (st.phase === "asking") st.plays = Math.max(0, st.plays - 1);
        st.ui.playBtn.disabled = false;
        st.ui.status.textContent = "▶ を押すと再生します";
      } else if (st.ui) {
        st.ui.status.textContent = e.message || "再生できませんでした";
      }
    }
  }

  async function showScript() {
    if (st.phase !== "asking") return;
    if (!window.confirm("スクリプトを見ると、この問題は実力の推定に使いません（解答は記録します）。見ますか？")) return;
    try {
      const data = await api("/api/listening/script", { token: st.q.token });
      setChildren(st.ui.script, transcriptNode(data.transcript, null));
      st.ui.script.hidden = false;
      st.ui.scriptBtn.disabled = true;
    } catch (e) {
      st.ui.status.textContent = e.message;
    }
  }

  function choose(qi, i, submitNow) {
    if (st.phase !== "asking") return;
    st.answers[qi] = i;
    qEl.querySelectorAll(`.choice[data-q="${qi}"]`).forEach((b) => b.classList.toggle("selected", parseInt(b.dataset.i, 10) === i));
    if (submitNow) submit();
  }

  // ---------------------------------------------------------------- 採点
  async function submit() {
    if (st.phase !== "asking" || st.busy) return;
    st.busy = true;
    st.phase = "submitting";
    const ms = Math.round(performance.now() - st.shownAt);
    try {
      const fb = await api("/api/listening/answer", {
        token: st.q.token,
        answers: st.answers,
        plays: Math.max(1, st.plays),
        rate: st.plays ? st.minRate : rate(),
        ms,
      });
      st.count += 1;
      st.graded += fb.results.length;
      st.correct += fb.n_correct;
      st.last = fb.set_id;
      setProgress();
      showFeedback(st.q, fb);
      st.phase = "feedback";
    } catch (e) {
      st.phase = "asking";
      if (st.ui) st.ui.status.textContent = e.message;
    } finally {
      st.busy = false;
    }
  }

  function speakerLabel(t) {
    return `${t.speaker}（${t.gender}・${t.accent}）`;
  }

  function transcriptNode(lines, q) {
    const ol = h("ol", { class: "transcript" });
    lines.forEach((t, i) => {
      const li = h("li", { class: t.label ? "resp" : "" },
        h("span", { class: "who" }, t.label ? `(${t.label})` : speakerLabel(t)),
        h("span", { class: "en" }, t.text));
      if (q && st.player) {
        li.append(h("button", { class: "btn small ghost", type: "button", "aria-label": "この発話を聞く", onclick: () => st.player.play(i, i).catch(() => {}) }, "🔊"));
      }
      ol.append(li);
    });
    return ol;
  }

  function markChoices(fb) {
    fb.results.forEach((r) => {
      qEl.querySelectorAll(`.choice[data-q="${r.index}"]`).forEach((b) => {
        const i = parseInt(b.dataset.i, 10);
        b.disabled = true;
        b.classList.remove("selected");
        if (st.q.type === "part2") b.querySelector(".resp").textContent = r.choices[i];
        if (i === r.answer) { b.classList.add("correct"); b.append(h("span", { class: "mark" }, "✓ 正解")); }
        else if (i === r.chosen) { b.classList.add("wrong"); b.append(h("span", { class: "mark" }, "✗")); }
      });
    });
    qEl.querySelectorAll(".idk, #submit-all, .typing input, .typing button, .player .play").forEach((b) => (b.disabled = true));
    if (st.ui) { st.ui.scriptBtn.disabled = true; st.ui.playBtn.disabled = false; st.ui.playBtn.firstChild.textContent = "↻ もう一度聞く"; }
  }

  function showFeedback(q, fb) {
    markChoices(fb);
    const parts = [];
    const n = fb.results.length;
    const allOk = fb.n_correct === n;
    const verdict = n === 1
      ? (fb.results[0].correct ? (fb.results[0].near ? "✓ 正解（つづりに小さな誤り）" : "✓ 正解") : fb.results[0].chosen == null && !fb.results[0].text ? "— わからない" : "✗ 不正解")
      : `${n} 問中 ${fb.n_correct} 問正解`;
    parts.push(h("p", { class: "verdict " + (allOk ? "ok" : "ng") }, verdict,
      h("span", { class: "muted", style: "font-weight:400;font-size:0.9rem" }, `　再生 ${fb.plays} 回${fb.hinted ? "・スクリプトを見た（推定には使いません）" : ""}`)));

    if (q.type === "lc_dictation") {
      const r = fb.results[0];
      const stem = qEl.querySelector(".prompt-stem");
      if (stem) stem.replaceWith(stemNode(r.blank, r.answer_text));
      if (!r.correct && r.text) parts.push(h("p", { class: "row" }, h("span", { class: "muted" }, "あなたの答え: "), h("span", { class: "en" }, r.text)));
    }

    fb.results.forEach((r) => {
      const box = h("div", { class: "row lq-fb" });
      if (n > 1) box.append(h("p", { class: "lq-head" }, h("strong", {}, `${r.index + 1}. ${r.correct ? "✓" : "✗"} `), r.question_ja || r.question || ""));
      box.append(h("p", {}, r.explanation));
      const k = r.skill;
      if (k && k.p_after != null) {
        const d = pct(k.p_after) - pct(k.p_before);
        box.append(h("div", { class: "kc-change" },
          h("span", {}, k.name),
          h("span", { class: "meter", role: "meter", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": pct(k.p_after), "aria-label": `${k.name} の推定` },
            h("span", { style: `width:${pct(k.p_after)}%` }), h("i", { class: "goal", style: "left:85%" })),
          h("span", { class: "delta" }, `${pct(k.p_after)}%（${d >= 0 ? "+" : ""}${d}）`)));
      } else if (k) {
        box.append(h("p", { class: "muted small" }, `技能: ${k.name}`));
      }
      parts.push(box);
    });

    parts.push(h("h3", { class: "fb-head" }, "スクリプト"), transcriptNode(fb.transcript, q));
    if (fb.translation) parts.push(h("p", { class: "row" }, h("span", { class: "muted" }, "訳: "), fb.translation));
    if (fb.mastered && fb.mastered.length) parts.push(h("p", { class: "row" }, h("span", { class: "badge" }, "習熟"), " ", fb.mastered.join("、")));

    const actions = h("div", { class: "actions" });
    const nextBtn = h("button", { class: "btn primary", onclick: next }, st.count >= size ? "結果を見る" : "次へ", hotkey("Enter"));
    actions.append(nextBtn);
    const flag = h("button", {
      class: "btn small ghost", style: "margin-left:auto",
      onclick: async () => {
        const note = window.prompt("どこがおかしいですか？（例: 正解が 2 つある、音声と文が違う、発音がおかしい）");
        if (note === null) return;
        try {
          await api(`/api/items/${encodeURIComponent(fb.set_id)}/flag`, { note });
          flag.textContent = "報告しました";
          flag.disabled = true;
        } catch (e) {
          flag.textContent = e.message;
        }
      },
    }, "この問題を報告");
    actions.append(flag);
    parts.push(actions);
    setChildren(fbEl, ...parts);
    fbEl.hidden = false;
    nextBtn.focus({ preventScroll: true });
    fbEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  // ---------------------------------------------------------------- キー操作
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const typing = e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement;
    if (st.phase === "feedback" && e.key === "Enter" && !(e.target instanceof HTMLButtonElement)) {
      e.preventDefault();
      next();
      return;
    }
    if (typing || !st.q) return;
    if (e.key === "r" || e.key === "R") { e.preventDefault(); startPlay(); return; }
    if (st.phase !== "asking") return;
    const qs = st.q.questions;
    if (st.q.type === "lc_dictation") return;
    if (e.key === "Enter" && qs.length > 1 && !(e.target instanceof HTMLButtonElement)) { e.preventDefault(); submit(); return; }
    const n = parseInt(e.key, 10);
    if (e.key === "0" && qs.length === 1) { e.preventDefault(); st.answers = [null]; submit(); return; }
    const qi = qs.length === 1 ? 0 : Math.max(0, st.answers.findIndex((a) => a == null));
    const count = st.q.type === "part2" ? 3 : (qs[qi].choices || []).length;
    if (n >= 1 && n <= count) { e.preventDefault(); choose(qi, n - 1, qs.length === 1); }
  });

  // ---------------------------------------------------------------- 音声パックのダウンロード
  const dl = document.getElementById("audio-download");
  if (dl) {
    const btn = dl.querySelector("button");
    const msg = dl.querySelector(".dl-status");
    const poll = async () => {
      const s = await api("/api/listening/fetch");
      const mb = (b) => (b / 1e6).toFixed(1);
      msg.textContent = s.error || (s.running ? `${s.message}（${mb(s.done_bytes)} / ${mb(s.total_bytes)} MB）` : s.message);
      if (s.running) setTimeout(poll, 1000);
      else if (!s.error) setTimeout(() => location.reload(), 800);
      else btn.disabled = false;
    };
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api("/api/listening/fetch", {});
        poll();
      } catch (e) {
        msg.textContent = e.message;
        btn.disabled = false;
      }
    });
  }

  setProgress();
  next();
}
