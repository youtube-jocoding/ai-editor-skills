/* 자막 검수 화면. 서버(scripts/review.py)가 주는 /api/session을 읽고, 확인할 때마다 /api/confirm으로 저장한다.
 * 자막 글자는 모두 textContent로만 넣는다(HTML로 해석하지 않는다). */
(function () {
  "use strict";

  const LEVEL = { low: "확실하지 않음", medium: "애매함", high: "확실함" };
  const SPEAKER = { narration: "나레이션", dialogue: "대사" };
  const REASON = {
    asr_disagree: "인식 결과가 서로 다름",
    asr_split: "절반 넘게 다르게 들음",
    single_source: "한 곳에서만 들림",
    spine_missing: "기준 인식기가 놓친 말",
    judge_edit: "AI가 후보에 없는 글자로 씀",
    proper_noun: "이름·고유명사",
    number: "숫자",
    low_asr_conf: "소리가 또렷하지 않음",
    script_mismatch: "대본과 다름",
    glossary_fix: "용어집이 고침",
    style_rule: "표기 규칙 적용",
    not_judged: "AI가 판정하지 않음",
    overlap_bgm: "배경음과 겹침",
    overlap_speech: "말이 겹침",
    low_volume: "소리가 작음",
    not_in_script: "대본에 없음",
    foreign_word: "외래어",
    uncertain: "불확실",
  };
  const SOURCE = { scribe: "Scribe", mai: "MAI", whisper: "Whisper", qwen: "Qwen", script: "대본" };
  const LEAD = 0.5; // 자막 시작 몇 초 전부터 들려줄지
  const TAIL = 0.15; // 끝 음절이 잘리지 않게 조금 더

  const $ = (id) => document.getElementById(id);
  const els = {};
  [
    "fileName", "progressText", "progressBar", "progressFill", "saveState", "srtLink", "player", "video", "overlay",
    "videoMsg", "strip", "stripHead", "seek", "playBtn", "clock", "loopChk", "rate", "edTime", "edSpeaker", "edLevel",
    "edDone", "edReason", "edGloss", "edGlossText", "glossUndo", "options", "text", "prevBtn", "nextBtn", "revertBtn",
    "confirmBtn", "showSuspect", "showWide", "showAll", "countSuspect", "countWide", "countAll", "list", "listEmpty",
  ].forEach((id) => { els[id] = $(id); });
  const video = els.video;

  const state = {
    cues: [], // 시간순
    byId: new Map(),
    view: "suspect",
    sel: null,
    seg: null, // 지금 들려주는 구간 {from, to}
    fallbackDur: 0,
    saving: false,
    overlayText: null,
    scrubUntil: 0,
    pendingSeek: null,
    shift: false,
  };

  // ── 작은 도구 ────────────────────────────────────────────────────────────────
  const pad2 = (n) => String(n).padStart(2, "0");

  /** 목록용 시각. 1시간 미만이면 MM:SS.d */
  function fmtClock(seconds) {
    const tenths = Math.round(Math.max(0, seconds) * 10);
    const d = tenths % 10;
    const whole = (tenths - d) / 10;
    const h = Math.floor(whole / 3600);
    const tail = pad2(Math.floor((whole % 3600) / 60)) + ":" + pad2(whole % 60) + "." + d;
    return h > 0 ? h + ":" + tail : tail;
  }

  function fmtShort(seconds) {
    const s = Math.floor(Math.max(0, seconds || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return (h > 0 ? h + ":" + pad2(m) : String(m)) + ":" + pad2(s % 60);
  }

  function reasonText(cue) {
    const parts = cue.flags.map((f) => REASON[f] || f);
    if (cue.reason) parts.push(cue.reason);
    return parts.join(", ");
  }

  function speakerText(cue) {
    return SPEAKER[cue.speaker] || "";
  }

  const dur = () => (isFinite(video.duration) && video.duration > 0 ? video.duration : state.fallbackDur);
  const isNarrow = () => window.matchMedia("(max-width: 820px)").matches;
  const current = () => state.byId.get(state.sel) || null;
  const visible = () => (state.view === "all" ? state.cues : state.cues.filter((c) => (state.view === "wide" ? c.wide : c.suspect)));

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function store(key, value) {
    try {
      if (value === undefined) return localStorage.getItem("subtitle-review:" + key);
      localStorage.setItem("subtitle-review:" + key, String(value));
    } catch (e) { /* 사생활 보호 모드 등: 기억하지 않을 뿐 */ }
    return null;
  }

  // ── 목록 ─────────────────────────────────────────────────────────────────────
  function buildRow(cue) {
    const li = el("li");
    const b = el("button", "row");
    b.type = "button";
    b.dataset.id = cue.id;
    b.append(el("span", "row-dot"), el("span", "row-text"), el("span", "row-done"), el("span", "row-info"));
    li.appendChild(b);
    cue.row = b;
    fillRow(cue);
    return li;
  }

  function fillRow(cue) {
    const b = cue.row;
    if (!b) return;
    b.className = "row " + cue.level + (cue.done ? " done" : "") + (cue.id === state.sel ? " sel" : "");
    if (cue.id === state.sel) b.setAttribute("aria-current", "true");
    else b.removeAttribute("aria-current");
    b.children[1].textContent = cue.text || "(빈 자막)";
    b.children[2].textContent = cue.done ? (cue.changed ? "✓ 고침" : "✓ 확인") : "";
    const info = b.children[3];
    info.textContent = "";
    info.append(el("span", "time", fmtClock(cue.start)));
    const sp = speakerText(cue);
    if (sp) info.append(" · " + sp);
    info.append(" · ", el("span", "lv " + cue.level, LEVEL[cue.level] || ""));
    const why = reasonText(cue);
    if (why) info.append(" · " + why);
  }

  function renderList() {
    state.cues.forEach((c) => { c.row = null; });
    const rows = visible();
    const frag = document.createDocumentFragment();
    rows.forEach((c) => frag.appendChild(buildRow(c)));
    els.list.textContent = "";
    els.list.appendChild(frag);
    els.listEmpty.hidden = rows.length > 0;
    if (!rows.length) els.listEmpty.textContent = state.view === "all" ? "자막이 없습니다." : "의심 자막이 없습니다. 전체 보기로 확인할 수 있습니다.";
    els.showSuspect.setAttribute("aria-pressed", String(state.view === "suspect"));
    els.showWide.setAttribute("aria-pressed", String(state.view === "wide"));
    els.showAll.setAttribute("aria-pressed", String(state.view === "all"));
  }

  function setView(view) {
    if (state.view === view) return;
    state.view = view;
    renderList();
    const cue = current();
    if (cue && cue.row) {
      if (!isNarrow()) cue.row.scrollIntoView({ block: "center" });
    } else if (cue) {
      const near = nearest(visible(), cue.start);
      if (near) select(near.id, { play: false });
    }
  }

  function nearest(list, t) {
    let best = null;
    let bd = Infinity;
    list.forEach((c) => {
      const d = t < c.start ? c.start - t : t > c.end ? t - c.end : 0;
      if (d < bd) { bd = d; best = c; }
    });
    return best;
  }

  // ── 영상 전체 띠 ─────────────────────────────────────────────────────────────
  function renderStrip() {
    const total = dur();
    els.strip.querySelectorAll(".tick").forEach((n) => n.remove());
    if (!(total > 0)) return;
    const frag = document.createDocumentFragment();
    state.cues.forEach((c) => {
      c.tick = null;
      if (!c.suspect) return;
      const t = el("div");
      t.style.left = Math.min(100, (c.start / total) * 100) + "%";
      t.style.width = Math.max(0, ((c.end - c.start) / total) * 100) + "%";
      c.tick = t;
      fillTick(c);
      frag.appendChild(t);
    });
    els.strip.insertBefore(frag, els.stripHead);
  }

  function fillTick(cue) {
    if (cue.tick) cue.tick.className = "tick " + cue.level + (cue.done ? " done" : "") + (cue.id === state.sel ? " sel" : "");
  }

  // ── 고치기 칸 ────────────────────────────────────────────────────────────────
  function diffInto(node, base, text) {
    const a = Array.from(base);
    const b = Array.from(text);
    let i = 0;
    while (i < a.length && i < b.length && a[i] === b[i]) i += 1;
    let j = 0;
    while (j < a.length - i && j < b.length - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j += 1;
    const mid = b.slice(i, b.length - j).join("");
    node.textContent = "";
    node.append(b.slice(0, i).join(""));
    if (mid) node.append(el("mark", "", mid));
    node.append(b.slice(b.length - j).join(""));
  }

  function renderEditor() {
    const cue = current();
    const off = !cue;
    [els.prevBtn, els.nextBtn, els.revertBtn, els.confirmBtn, els.text].forEach((n) => { n.disabled = off; });
    els.options.textContent = "";
    if (!cue) {
      els.edTime.textContent = "";
      els.edSpeaker.hidden = true;
      els.edLevel.textContent = "";
      els.edReason.textContent = "";
      els.edGloss.hidden = true;
      els.edDone.hidden = true;
      els.text.value = "";
      return;
    }
    els.edTime.textContent = fmtClock(cue.start) + " – " + fmtClock(cue.end);
    const sp = speakerText(cue);
    els.edSpeaker.hidden = !sp;
    els.edSpeaker.textContent = sp;
    els.edLevel.className = "level " + cue.level;
    els.edLevel.textContent = LEVEL[cue.level] || "";
    els.edDone.hidden = !cue.done;
    els.edDone.textContent = cue.done ? (cue.changed ? "✓ 고쳐서 확인함" : "✓ 확인함") : "";
    const why = reasonText(cue);
    els.edReason.textContent = why ? "사유: " + why : cue.suspect ? "" : "의심 표시가 없는 자막입니다.";

    // 용어집이 고친 자막: 무엇이 무엇으로 바뀌었는지
    const fixed = cue.fixes.length > 0 || (cue.was && cue.was !== cue.baseline);
    els.edGloss.hidden = !fixed;
    if (fixed) {
      els.edGlossText.textContent = "";
      els.edGlossText.append("용어집이 고침: ");
      const pairs = cue.fixes.length ? cue.fixes : [{ from: cue.was, to: cue.baseline }];
      pairs.forEach((f, i) => {
        if (i) els.edGlossText.append(", ");
        els.edGlossText.append(el("b", "", f.from), " → ", el("b", "", f.to));
      });
      els.glossUndo.hidden = !cue.was;
      els.glossUndo.title = cue.was || "";
    }

    if (!cue.options.length) els.options.appendChild(el("li", "options-empty", "다르게 들린 후보가 없습니다."));
    cue.options.slice(0, 9).forEach((opt, i) => {
      const li = el("li");
      const b = el("button", "opt");
      b.type = "button";
      b.dataset.index = String(i);
      const text = el("span", "opt-text");
      diffInto(text, cue.text, opt.text);
      b.append(el("span", "opt-key", String(i + 1)), text, el("span", "opt-src", opt.sources.map((s) => SOURCE[s] || s).join(" · ")));
      li.appendChild(b);
      els.options.appendChild(li);
    });
    els.text.value = cue.text;
    markOptions();
  }

  function markOptions() {
    const draft = els.text.value.trim();
    const cue = current();
    els.options.querySelectorAll(".opt").forEach((b) => {
      const opt = cue && cue.options[Number(b.dataset.index)];
      b.setAttribute("aria-pressed", String(!!opt && opt.text === draft));
    });
    state.overlayText = null; // 영상 위 글자도 고치는 중인 글자로
    paint();
  }

  function setDraft(text) {
    if (!current()) return;
    els.text.value = text;
    markOptions();
  }

  function pick(index) {
    const cue = current();
    if (cue && cue.options[index]) setDraft(cue.options[index].text);
  }

  // ── 고르기와 이동 ────────────────────────────────────────────────────────────
  function select(id, opts) {
    const o = opts || {};
    const cue = state.byId.get(id);
    if (!cue) return;
    const prev = current();
    state.sel = id;
    if (prev && prev !== cue) { fillRow(prev); fillTick(prev); }
    fillRow(cue);
    fillTick(cue);
    renderEditor();
    if (isNarrow()) {
      if (o.fromList) window.scrollTo(0, 0); // 휴대폰: 목록에서 고르면 위의 영상과 고치기 칸으로
    } else if (cue.row) {
      cue.row.scrollIntoView({ block: "nearest" });
    }
    playSegment(cue, o.play !== false);
  }

  function move(delta) {
    const list = visible();
    if (!list.length) return;
    let i = list.findIndex((c) => c.id === state.sel);
    if (i < 0) {
      const cue = current();
      const near = nearest(list, cue ? cue.start : 0);
      i = list.indexOf(near);
    } else {
      i = Math.max(0, Math.min(list.length - 1, i + delta));
    }
    if (list[i] && list[i].id !== state.sel) select(list[i].id);
  }

  /** 다음에 볼 자막: 지금 자막 뒤의 아직 확인하지 않은 의심 자막. 없으면 앞쪽에 남은 것. */
  function nextTarget(cue) {
    const todo = state.cues.filter((c) => c.suspect && !c.done);
    if (!todo.length) return null;
    const at = cue ? state.cues.indexOf(cue) : -1;
    return todo.find((c) => state.cues.indexOf(c) > at) || todo[0];
  }

  // ── 저장 ─────────────────────────────────────────────────────────────────────
  function setProgress(p) {
    els.progressText.textContent = "검수 " + p.done + " / " + p.total;
    els.progressBar.setAttribute("aria-valuenow", String(p.done));
    els.progressBar.setAttribute("aria-valuemax", String(p.total));
    els.progressFill.style.width = (p.total ? (p.done / p.total) * 100 : 0) + "%";
  }

  function setSave(kind, text) {
    els.saveState.className = "save-state" + (kind === "error" ? " error" : "");
    els.saveState.textContent = text;
  }

  function savedText(iso) {
    const d = iso ? new Date(iso) : null;
    if (!d || isNaN(d.getTime())) return "저장됨";
    return "저장됨 " + pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  }

  async function confirmCurrent() {
    const cue = current();
    if (!cue || state.saving) return;
    const text = els.text.value.trim();
    if (!text) {
      setSave("error", "빈 자막으로는 확인할 수 없습니다.");
      return;
    }
    state.saving = true;
    els.confirmBtn.disabled = true;
    setSave("", "저장 중…");
    try {
      const res = await fetch("/api/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: cue.id, text }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "서버가 " + res.status + "로 답했습니다.");
      Object.assign(cue, data.cue);
      setProgress(data.progress);
      setSave("", savedText(data.savedAt));
      fillRow(cue);
      fillTick(cue);
      if (document.activeElement === els.text) els.text.blur();
      const next = nextTarget(cue);
      if (next) {
        select(next.id);
      } else {
        renderEditor();
        setSave("", "의심 자막을 모두 확인했습니다. SRT 받기를 누르세요.");
      }
    } catch (err) {
      const msg = err && err.message === "Failed to fetch" ? "서버에 닿지 않습니다." : String((err && err.message) || err);
      setSave("error", "저장하지 못했습니다. " + msg + " 다시 확인을 눌러 주세요.");
    } finally {
      state.saving = false;
      els.confirmBtn.disabled = !current();
    }
  }

  // ── 영상 ─────────────────────────────────────────────────────────────────────
  function seekTo(t) {
    if (video.readyState >= 1) {
      video.currentTime = t;
    } else {
      state.pendingSeek = t; // 영상 정보가 오면 그때 이동
    }
  }

  function applyRate() {
    const r = Number(els.rate.value) || 1;
    video.defaultPlaybackRate = r; // 영상을 새로 읽어도 속도가 유지되게
    video.playbackRate = r;
  }

  function tryPlay() {
    const p = video.play();
    if (p && p.catch) p.catch(() => {}); // 브라우저가 자동 재생을 막으면 재생 버튼을 누르면 된다
  }

  /** 그 자막 시작 0.5초 전으로 가서 끝까지 들려준다. */
  function playSegment(cue, play) {
    state.seg = { from: Math.max(0, cue.start - LEAD), to: cue.end + TAIL };
    seekTo(state.seg.from);
    if (play) tryPlay();
    paint();
  }

  function togglePlay() {
    if (video.paused) {
      if (state.seg && video.currentTime >= state.seg.to - 0.03) seekTo(state.seg.from); // 끝난 구간은 다시 처음부터
      tryPlay();
    } else {
      video.pause();
    }
  }

  function checkSegmentEnd() {
    if (!state.seg || video.paused || video.seeking) return;
    if (video.currentTime >= state.seg.to) {
      if (els.loopChk.checked) video.currentTime = state.seg.from;
      else video.pause();
    }
  }

  function activeCue(t) {
    let lo = 0;
    let hi = state.cues.length - 1;
    let hit = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (state.cues[mid].start <= t) { hit = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return hit >= 0 && t < state.cues[hit].end ? state.cues[hit] : null;
  }

  /** 영상 위 자막, 시계, 재생 위치를 지금 시각에 맞춘다. */
  function paint() {
    const t = state.pendingSeek !== null ? state.pendingSeek : video.currentTime || 0;
    const cue = activeCue(t);
    const text = cue ? (cue.id === state.sel ? els.text.value.trim() : cue.text) : "";
    if (text !== state.overlayText) {
      els.overlay.textContent = text;
      state.overlayText = text;
    }
    const total = dur();
    els.clock.textContent = fmtShort(t) + " / " + fmtShort(total);
    const ratio = total > 0 ? Math.min(1, t / total) : 0;
    els.stripHead.style.left = ratio * 100 + "%";
    if (performance.now() > state.scrubUntil) els.seek.value = String(Math.round(ratio * 1000));
  }

  function frame() {
    checkSegmentEnd();
    paint();
    if (!video.paused) requestAnimationFrame(frame);
  }

  video.addEventListener("play", () => { els.playBtn.textContent = "멈춤"; requestAnimationFrame(frame); });
  video.addEventListener("pause", () => { els.playBtn.textContent = "재생"; paint(); });
  video.addEventListener("timeupdate", () => { checkSegmentEnd(); paint(); }); // 탭이 가려져 있을 때도 구간 끝에서 멈추게
  video.addEventListener("seeked", paint);
  video.addEventListener("loadedmetadata", () => {
    if (video.videoWidth && video.videoHeight) els.player.style.setProperty("--ratio", (video.videoWidth / video.videoHeight).toFixed(4));
    if (state.pendingSeek !== null) {
      video.currentTime = state.pendingSeek;
      state.pendingSeek = null;
    }
    renderStrip();
    paint();
  });
  video.addEventListener("durationchange", () => { renderStrip(); paint(); });
  video.addEventListener("error", () => {
    els.videoMsg.hidden = false;
    els.videoMsg.textContent = "이 브라우저에서 영상을 재생하지 못했습니다. 크롬에서 열어 보세요. 자막을 고치고 저장하는 것은 그대로 됩니다.";
  });
  video.addEventListener("click", togglePlay);
  els.playBtn.addEventListener("click", togglePlay);

  els.seek.addEventListener("input", () => {
    state.scrubUntil = performance.now() + 400;
    state.seg = null; // 직접 옮기면 구간 재생을 풀고 그 자리부터 이어서 본다
    seekTo((Number(els.seek.value) / 1000) * dur());
  });
  els.seek.addEventListener("change", () => els.seek.blur());

  els.rate.addEventListener("change", () => {
    applyRate();
    store("rate", els.rate.value);
    els.rate.blur();
  });
  els.loopChk.addEventListener("change", () => {
    store("loop", els.loopChk.checked ? "1" : "0");
    els.loopChk.blur();
  });

  els.strip.addEventListener("click", (e) => {
    const r = els.strip.getBoundingClientRect();
    if (!(r.width > 0)) return;
    const hit = nearest(state.cues.filter((c) => c.suspect), ((e.clientX - r.left) / r.width) * dur());
    if (hit) select(hit.id);
  });

  // ── 버튼과 키 ────────────────────────────────────────────────────────────────
  els.list.addEventListener("click", (e) => {
    const row = e.target.closest(".row");
    if (row) select(row.dataset.id, { fromList: true });
  });
  els.options.addEventListener("click", (e) => {
    const b = e.target.closest(".opt");
    if (b) pick(Number(b.dataset.index));
  });
  els.text.addEventListener("input", markOptions);
  // 한글 조합 중에 누른 Enter는 keydown에서 걸러지고, 브라우저에 따라 줄바꿈으로 들어온다. 그 줄바꿈을 확인으로 바꾼다.
  els.text.addEventListener("keydown", (e) => { state.shift = e.shiftKey; });
  els.text.addEventListener("beforeinput", (e) => {
    if (e.inputType === "insertLineBreak" && !state.shift) { e.preventDefault(); confirmCurrent(); }
  });
  els.glossUndo.addEventListener("click", () => { const c = current(); if (c && c.was) setDraft(c.was); });
  els.revertBtn.addEventListener("click", () => { const c = current(); if (c) setDraft(c.baseline); });
  els.prevBtn.addEventListener("click", () => move(-1));
  els.nextBtn.addEventListener("click", () => move(1));
  els.confirmBtn.addEventListener("click", confirmCurrent);
  els.showSuspect.addEventListener("click", () => setView("suspect"));
  els.showWide.addEventListener("click", () => setView("wide"));
  els.showAll.addEventListener("click", () => setView("all"));

  // 마우스로 누른 버튼이 초점을 쥐고 있으면 스페이스·Enter가 그 버튼을 다시 누르게 된다. 초점을 풀어 단축키가 먹게 한다.
  document.addEventListener("click", (e) => {
    if (e.detail > 0) {
      const b = e.target.closest && e.target.closest("button");
      if (b) b.blur();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return; // 한글 조합 중
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const t = e.target;
    if (t === els.text) {
      // 입력 칸 안에서는 글자 입력이 우선. Enter만 확인, Shift+Enter는 줄바꿈, Esc는 칸에서 나오기
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); confirmCurrent(); }
      else if (e.key === "Escape") els.text.blur();
      return;
    }
    const tag = t && t.tagName;
    if (tag === "SELECT" || tag === "INPUT" || tag === "TEXTAREA") return;
    if ((tag === "BUTTON" || tag === "A") && (e.key === " " || e.key === "Enter") && t.matches(":focus-visible")) return; // 탭으로 간 버튼은 원래대로
    if (e.key === " " || e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.key === "Enter") { e.preventDefault(); confirmCurrent(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); move(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); move(-1); }
    else if (e.key >= "1" && e.key <= "9" && e.key.length === 1) { e.preventDefault(); pick(Number(e.key) - 1); }
    else if (e.key === "0") { e.preventDefault(); const c = current(); if (c) setDraft(c.baseline); }
  });

  // ── 시작 ─────────────────────────────────────────────────────────────────────
  async function start() {
    const rate = store("rate");
    if (rate && Array.from(els.rate.options).some((o) => o.value === rate)) els.rate.value = rate;
    els.loopChk.checked = store("loop") === "1";
    renderEditor();
    let data;
    try {
      const res = await fetch("/api/session", { cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      data = await res.json();
    } catch (err) {
      els.listEmpty.hidden = false;
      els.listEmpty.textContent = "자막을 불러오지 못했습니다. 검수 서버가 켜져 있는지 확인해 주세요.";
      setSave("error", "서버에 닿지 않습니다.");
      return;
    }
    state.cues = data.cues;
    state.byId = new Map(data.cues.map((c) => [c.id, c]));
    state.fallbackDur = data.cues.reduce((m, c) => Math.max(m, c.end), 0);
    els.fileName.textContent = data.title || "";
    document.title = "자막 검수 · " + (data.title || "");
    els.srtLink.setAttribute("download", (data.files && data.files.srt) || "");
    els.countSuspect.textContent = String(data.cues.filter((c) => c.suspect).length);
    els.countWide.textContent = String(data.cues.filter((c) => c.wide).length);
    els.countAll.textContent = String(data.cues.length);
    setProgress(data.progress);
    setSave("", data.progress.done > 0 ? "이어서 검수합니다. 확인할 때마다 자동 저장" : "확인할 때마다 자동 저장");

    video.src = data.video;
    applyRate();
    renderList();
    renderStrip();
    const first = nextTarget(null) || state.cues.find((c) => c.suspect) || state.cues[0];
    if (first) select(first.id, { play: false });
    if (!nextTarget(null) && data.progress.total > 0) setSave("", "의심 자막을 모두 확인했습니다. SRT 받기를 누르세요.");
  }

  start();
})();
