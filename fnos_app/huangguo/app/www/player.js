"use strict";
function mountPlayer(m, api, base, autoplay, onEpisode, startEpisode, onProgress) {
  const el = id => document.getElementById(id);
  const post = Number.isInteger(m.postIndex);
  const picker = el("episodes"), hint = el("play-hint");
  const iphone = /iPhone|iPod/.test(navigator.userAgent);
  const limitation = iphone ? (typeof InlineMovie === "undefined" ?
    "播放器未加载，请刷新页面或点右下角全屏。" : InlineMovie.limitation()) : "";
  const inline = iphone && !limitation;
  const video = inline ? new InlineMovie(el("screen")) : el("screen");
  const line = el("play-line");
  const next = el("auto-next");
  if (iphone && next) next.checked = false;
  video.playsInline = true;
  video.controls = false;
  let metadataReady = false;
  let generation = 0, hls, source, lastSave = 0;
  const controls = mountTransport(video, toggle, () => !!source, save, post);

  function toggle() {
    if (!source) return play(ep);
    if (video.paused || video.ended) beginPlayback();
    else video.pause();
  }
  function beginPlayback() {
    if (limitation) {
      controls.fullOnly(limitation);
      return;
    }
    const request = generation;
    hint.hidden = true;
    controls.ready();
    video.play().catch(err => {
      if (request !== generation || err.name === "AbortError") return;
      // iOS may require a fresh tap after the asynchronous URL lookup.
      if (err.name === "NotAllowedError") controls.ready();
      else if (!video.error) notice("播放中断，点按重试", true);
    });
  }
  const storagePrefix = globalThis.hgStoragePrefix || "";
  const rate = el("play-rate");
  try { rate.value = localStorage.getItem(storagePrefix + "hg.rate") || "1"; } catch {}
  if (![.5,.75,1,1.25,1.5,1.75,2,2.5,3].includes(Number(rate.value))) rate.value = "1";
  function updateRate() {
    video.defaultPlaybackRate = video.playbackRate = Number(rate.value);
  }
  rate.onchange = () => {
    updateRate();
    try { localStorage.setItem(storagePrefix + "hg.rate", rate.value); } catch {}
  };
  updateRate();
  const local = new Set(m.local || []);
  const available = m.episodes?.length ? m.episodes : Array.from({length: Math.min(m.total || 1, 5000)}, (_, i) => i+1);
  const eps = [...new Set([...available, ...local])].filter(n => Number.isInteger(n) && n > 0).sort((a,b)=>a-b);
  if (!eps.length) eps.push(1);
  const resume = m.personal?.resume || {};
  let saved = post ? (resume.ep === m.postIndex + 1 ? {...resume,ep:1} : {}) : resume;
  let lastProgress = "";
  let ep = eps.includes(startEpisode) ? startEpisode : eps.includes(saved.ep) ? saved.ep : eps[0];
  const fragment = !post && document.createDocumentFragment ? document.createDocumentFragment() : null;
  const buttons = post ? [] : eps.map(n => {
    const btn = document.createElement("button");
    btn.textContent = String(n).padStart(2,"0");
    btn.title = "第 " + n + " 集" + (local.has(n) ? " · 已下载" : "");
    btn.classList.toggle("on-disk", local.has(n));
    btn.onclick = () => play(n);
    (fragment || picker).appendChild(btn);
    return btn;
  });
  if (fragment) picker.appendChild(fragment);
  const knownLines = new Map();
  function updateOptions() {
    const lines = knownLines.get(ep);
    for (const choice of line.options) {
      if (choice.value === "hevc" || choice.value === "main") {
        choice.disabled = !!lines && !lines.includes(choice.value);
      }
    }
    if (line.selectedOptions[0]?.disabled) line.value = "auto";
  }
  function mark() {
    if (post) return;
    const i = eps.indexOf(ep);
    el("local-line").disabled = !local.has(ep);
    el("local-line").textContent = local.has(ep) ? "本地 MP4" : "本地 · 未下载";
    updateOptions();
    buttons.forEach((b,j) => b.setAttribute("aria-pressed", String(i === j)));
    picker.scrollTop = Math.max(0, buttons[i].offsetTop - picker.clientHeight/2);
    el("playing-ep").textContent = "第 " + ep + " 集";
    onEpisode?.(ep);
    el("wide-ep").textContent = el("playing-ep").textContent;
    el("prev-ep").disabled = i === 0;
    el("next-ep").disabled = i === eps.length-1;
    el("art-next").disabled = el("next-ep").disabled;
    el("source").textContent = local.has(ep) ? "本地优先" : "在线";
  }
  function save() {
    if (!source || !metadataReady || !Number.isFinite(video.duration)) return;
    if (!Number.isFinite(video.currentTime) || video.duration <= 0) return;
    saved = {ep, time: video.ended ? 0 : Math.max(0, Math.floor(video.currentTime))};
    const progress = {...saved, ep:post ? m.postIndex + 1 : ep,
      duration:Math.floor(video.duration), finished:!!video.ended};
    const signature = JSON.stringify(progress);
    if (signature === lastProgress) return;
    lastProgress = signature;
    onProgress?.(progress);
  }
  function release(s) {
    if (s) api("/release", {method:"POST",body:{path:s.path},keepalive:true}).catch(()=>{});
  }
  function stop() {
    generation++;
    save();
    metadataReady = false;
    controls.reset();
    video.onloadedmetadata = video.onerror = video.onplaying = video.onended = null;
    if (hls) hls.destroy();
    hls = null;
    release(source);
    source = null;
    video.pause();
    if (inline) video.clear();
    else {
      video.disableRemotePlayback = false;
      video.removeAttribute("src");
      video.load();
    }
  }
  function notice(msg, retry=false) {
    hint.hidden = false;
    el("play-message").textContent = msg;
    controls.message(retry);
  }
  async function play(n, retry=false, paused=false) {
    if (!eps.includes(n)) return;
    const position = source && n === ep && !video.ended && video.currentTime > 0 ? video.currentTime : 0;
    stop();
    const request = generation;
    ep = n;
    mark();
    const selected = post ? "auto" : line.value;
    function start() {
      if (!paused) return beginPlayback();
      hint.hidden = true;
      controls.ready();
    }
    notice(post ? "正在加载视频…" : "正在获取第 " + ep + " 集…");
    function fail() {
      if (request !== generation) return;
      const disk = source?.kind === "local";
      if (!disk && !retry && source?.kind === "hls") {
        if (!post && source.line === "hevc") line.value = "main";
        return play(ep, true, paused);
      }
      stop();
      notice(disk ? "本地文件无法播放，请选择在线主线" : "在线源暂不可用，请检查网络或稍后重试", true);
    }
    try {
      const result = post
        ? await api("/post-play", {method:"POST",body:{id:m.id,index:m.postIndex}})
        : await api("/play",{method:"POST",body:{id:m.id, ep, online:selected === "main" || selected === "hevc", line:selected}});
      if (request !== generation) return release(result);
      source = result;
      if (!post && result.available) {
        knownLines.set(ep, result.available);
        updateOptions();
      }
      const url = base + result.path;
      if (!post) el("source").textContent = result.kind === "local" ? "本地 MP4" :
        result.line === "hevc" ? "在线 HEVC" : result.line === "preview" ? "在线预览" : "在线 HLS";
      video.onerror = fail;
      video.onplaying = () => {
        if (controls.checkPresentation()) return;
        hint.hidden = true;
        controls.ready();
      };
      video.onended = () => {
        save();
        if (!post && next.checked && !document.hidden && !el("next-ep").disabled) play(eps[eps.indexOf(ep)+1]);
      };
      video.onloadedmetadata = () => {
        if (request !== generation) return;
        updateRate();
        if (position && position < video.duration) video.currentTime = position;
        else if (saved.ep === ep && saved.time > 2 && saved.time < video.duration - 3) video.currentTime = saved.time;
        metadataReady = true;
        controls.progress();
      };
      if (inline) {
        try {
          await video.open(url, result.kind === "hls");
        } catch (error) {
          if (request !== generation) return;
          if (result.kind === "hls" && !retry) {
            if ([403, 410].includes(error?.status)) return play(ep, true, paused);
            if (!post && result.line === "hevc") {
              line.value = "main";
              return play(ep, true, paused);
            }
          }
          if (error instanceof InlinePlaybackError) throw error;
          throw Error("视频加载失败，请点按重试");
        }
        if (request !== generation) return;
        start();
        return;
      }
      const localFile = result.kind === "local";
      const nativeHls = !localFile && !!video.canPlayType("application/vnd.apple.mpegurl");
      // Retry native HLS failures via the bundled engine where available.
      if (localFile || (nativeHls && !(retry && window.Hls?.isSupported()))) {
        video.src = url;
      } else if (window.Hls?.isSupported()) {
        video.disableRemotePlayback = true;
        hls = new Hls({maxBufferLength:25, maxMaxBufferLength:45});
        hls.on(Hls.Events.ERROR, (_,d)=>{ if (d.fatal) fail(); });
        hls.loadSource(url);
        hls.attachMedia(video);
      } else return fail();
      start();
    } catch (err) {
      if (request === generation) {
        stop();
        const message = String(err?.message || "");
        notice(!message || /https?:\/\/|\/api\/(hls|media)\//i.test(message)
          ? "视频加载失败，请点按重试" : message.slice(0,100), true);
      }
    }
  }
  video.ontimeupdate = () => {
    controls.progress();
    if (Date.now()-lastSave > 5000) {save(); lastSave=Date.now();}
  };
  video.onpause = save;
  globalThis.addEventListener?.("pagehide", save);
  if (!post) {
    el("prev-ep").onclick = () => play(eps[eps.indexOf(ep)-1]);
    el("next-ep").onclick = () => play(eps[eps.indexOf(ep)+1]);
    line.onchange = () => play(ep, false, !!source && video.paused && !video.ended);
  }
  mark();
  notice("", true);
  if (autoplay) play(ep);
  return () => {
    globalThis.removeEventListener?.("pagehide", save);
    video.ontimeupdate = video.onpause = null;
    stop();
    controls.dispose();
    if (inline) video.ctx.suspend().catch(()=>{});
  };
}

function mountTransport(video, toggle, hasSource, save, post) {
  const el = id => document.getElementById(id);
  const stage = el("stage"), surface = el("play-start");
  const ui = mountArt(video, post, reveal);
  const bar = el("inline-bar");
  const seek = el("inline-seek"), note = el("gesture-note"), full = el("inline-full");
  const playButton = el("inline-toggle"), sound = el("sound"), time = el("inline-time");
  let fade, press, hold, suppressTap, dragging, blocked = false, nativeFull = false;
  const listeners = [];
  let direction, leaveDialog, lastTap, disposed = false;
  function on(target, event, fn) {
    target.addEventListener(event, fn);
    listeners.push(() => target.removeEventListener(event, fn));
  }
  function clock(seconds) {
    const t = Math.floor(seconds || 0);
    const pad = n => String(n).padStart(2,"0");
    return (t >= 3600 ? pad(Math.floor(t/3600)) + ":" : "") + pad(Math.floor(t/60)%60) + ":" + pad(t%60);
  }
  function preview(target, length) {
    seek.value = target;
    ui.preview(target / length);
    time.dataset.preview = "1";
    time.textContent = clock(target) + " / " + clock(length);
  }
  let lastLength = -1, lastWidth = 0, lastHeight = 0;
  function progress() {
    const length = Number.isFinite(video.duration) ? video.duration : 0;
    const t = video.currentTime || 0;
    if (length !== lastLength) {
      lastLength = length;
      seek.disabled = !length;
      seek.max = length || 1;
    }
    const target = dragging?.target ?? press?.target;
    if (length && target != null) preview(target, length);
    else {
      seek.value = t;
      if (time.dataset.preview) {
        delete time.dataset.preview;
        ui.preview(length ? t / length : 0);
        time.textContent = clock(t) + " / " + clock(length);
      }
    }
    // Letterbox size only affects control placement, never device orientation.
    if (video.videoWidth !== lastWidth || video.videoHeight !== lastHeight) {
      lastWidth = video.videoWidth || 0;
      lastHeight = video.videoHeight || 0;
      if (lastWidth && lastHeight) {
        stage.style.setProperty("--frame-half", (50 * lastHeight / lastWidth) + "vw");
      }
      if (lastHeight) stage.classList.toggle("portrait", lastHeight > lastWidth);
    }
  }
  function reveal() {
    clearTimeout(fade);
    stage.classList.remove("quiet");
    ui.show(true);
    if (!video.paused && !press && !dragging && !blocked && !direction?.menuOpen && !ui.choosing) {
      fade = setTimeout(() => {
        stage.classList.add("quiet");
        ui.show(false);
      }, 2700);
    }
  }
  function state() {
    const paused = video.paused || video.ended;
    if (paused) cancel();
    stage.classList.toggle("paused", paused);
    for (const button of [surface, playButton]) button.setAttribute("aria-label", paused ? "播放" : "暂停");

    reveal();
  }
  function ready() {
    if (blocked && !nativeFull) return;
    surface.hidden = false;
    bar.hidden = false;
    state();
    progress();
  }
  function message(retry) {
    surface.hidden = !retry;
    bar.hidden = true;
    stage.classList.toggle("paused", !!retry);
    reveal();
  }
  function cancel() {
    clearTimeout(lastTap?.timer);
    lastTap = null;
    clearTimeout(hold);
    if (press?.boost) {
      stage.classList.remove("boosting");
      video.playbackRate = press.rate;
    }
    press = dragging = null;
    if (time.dataset.preview) progress();
    note.hidden = true;
  }
  // Map the visible screen back to the player's horizontal axis, including
  // manual left/right rotation in a portrait WebView.
  function along(e, rect, turn) {
    if (turn === 90) return (e.clientY - rect.top) / rect.height;
    if (turn === -90) return (rect.bottom - e.clientY) / rect.height;
    return (e.clientX - rect.left) / rect.width;
  }
  function capture(node, e) {
    if (e.pointerId == null) return;
    try { node.setPointerCapture?.(e.pointerId); } catch { /* the WebView already released it */ }
  }
  function down(e) {
    if (ui.locked || ui.choosing || dragging || !e.isPrimary || e.button !== 0) return;
    const previous = lastTap;
    cancel();
    // Focus and pointerup reveal the bar before click. Remember the initial state.
    suppressTap = stage.classList.contains("quiet");
    clearTimeout(fade);
    const rect = surface.getBoundingClientRect();
    const turn = direction?.angle || 0;
    const width = turn ? rect.height : rect.width;
    const x = along(e, rect, turn);
    const edge = x < .32 ? -1 : x > .68 ? 1 : 0;
    const side = e.pointerType === "touch" && hasSource() ? edge : 0;
    press = {id:e.pointerId, x:e.clientX, y:e.clientY, width, turn, time:video.currentTime,
      side, second:side && previous?.side === side, quiet:suppressTap};
    capture(surface, e);
    if (!hasSource() || video.paused) return;
    hold = setTimeout(() => {
      if (!press || press.scrub || video.paused || ui.locked || ui.choosing) return;
      press.boost = suppressTap = true;
      press.rate = video.playbackRate;
      video.playbackRate = press.rate >= 2 ? 3 : 2;
      el("boost-rate").textContent = video.playbackRate.toFixed(1) + "X";
      stage.classList.add("boosting");
      reveal();
    }, 400);
  }
  function move(e) {
    if (!press || press.id !== e.pointerId || press.boost) return;
    const horizontal = e.clientX - press.x, vertical = e.clientY - press.y;
    const dx = press.turn ? Math.sign(press.turn) * vertical : horizontal;
    const dy = press.turn ? horizontal : vertical;
    if (!press.scrub && Math.max(Math.abs(dx), Math.abs(dy)) < 9) return;
    clearTimeout(hold);
    suppressTap = true;
    if (!hasSource() || !Number.isFinite(video.duration) || video.duration <= 0 ||
        (!press.scrub && Math.abs(dy) > Math.abs(dx))) { cancel(); reveal(); return; }
    press.scrub = true;
    press.target = Math.min(video.duration, Math.max(0, press.time + dx/press.width*Math.min(120,video.duration)));
    preview(press.target,video.duration);
    note.textContent = clock(press.target) + " / " + clock(video.duration);
    note.hidden = false;
    reveal();
  }
  function up(e) {
    if (!press || press.id !== e.pointerId) return;
    // A fast flick may be delivered as just a down and an up.
    if (!press.scrub && !press.boost) move(e);
    if (!press) return;
    if (press.scrub) { video.currentTime = press.target; save(); }
    else if (press.side && !press.boost && Number.isFinite(video.duration)) {
      // The first touch wakes hidden controls. A second on the same side
      // seeks without briefly pausing or starting the video.
      const {side, second, quiet} = press;
      cancel();
      suppressTap = true;
      if (second) return jump(side * 10);
      lastTap = {side, timer:setTimeout(() => {
        lastTap = null;
        if (!quiet && hasSource()) toggle();
      }, 280)};
      return reveal();
    }
    cancel();
    reveal();
  }
  surface.onpointerdown = down;
  surface.onpointermove = move;
  surface.onpointerup = up;
  surface.onpointercancel = surface.onlostpointercapture = e => {
    if (press && (!e || press.id === e.pointerId)) { suppressTap = true; cancel(); reveal(); }
  };
  surface.oncontextmenu = e => e.preventDefault();
  surface.onclick = e => {
    if (ui.locked) return reveal();
    if (suppressTap && e?.detail !== 0) { suppressTap = false; return; }
    if (stage.classList.contains("quiet") && e?.detail !== 0) return reveal();
    toggle();
  };
  playButton.onclick = event => {
    // ArtPlayer handles its own icons. The wrapper also accepts keyboard input.
    if (event.target === playButton && !blocked) toggle();
  };
  sound.onclick = event => {
    if (!event || event.target === sound) video.muted = !video.muted;
  };
  on(video,"volumechange", () => {
    sound.setAttribute("aria-label",video.muted ? "取消静音" : "静音");
    sound.classList.toggle("muted", video.muted);
    reveal();
  });
  // Do not delegate a rotated range to the browser. Some WebViews interpret
  // the drag along the unrotated viewport and only apply the initial touch.
  function seekMove(e) {
    if (!dragging || e.pointerId !== dragging.id) return;
    const fraction = along(e, dragging.rect, dragging.turn);
    if (!Number.isFinite(fraction) || !Number.isFinite(video.duration)) return;
    dragging.target = Math.min(1, Math.max(0, fraction)) * video.duration;
    preview(dragging.target, video.duration);
  }
  function commitSeek(target) {
    dragging = null;
    if (hasSource() && Number.isFinite(video.duration) && Math.abs(video.currentTime-target) > .01) video.currentTime = target;
    progress();
    save();
    reveal();
  }
  seek.onpointerdown = e => {
    if (!e.isPrimary || e.button !== 0 || !hasSource() || seek.disabled || ui.locked || ui.choosing) return;
    e.preventDefault();
    cancel();
    dragging = {id:e.pointerId, rect:seek.getBoundingClientRect(), turn:direction?.angle || 0, target:video.currentTime};
    capture(seek, e);
    seekMove(e);
    reveal();
  };
  seek.onpointermove = seekMove;
  seek.onpointerup = e => {
    if (!dragging || dragging.id !== e.pointerId) return;
    seekMove(e);
    commitSeek(dragging.target);
  };
  seek.onlostpointercapture = seek.onpointercancel = e => {
    if (dragging && dragging.id === e.pointerId) { cancel(); reveal(); }
  };
  seek.oninput = () => { if (!dragging) commitSeek(Number(seek.value)); };
  on(video,"pause",state);
  on(video,"ended",state);
  on(video,"play",state);
  on(video,"durationchange",progress);
  on(video,"waiting", () => stage.classList.toggle("buffering", !video.paused));
  for (const name of ["playing","canplay","pause","error"]) on(video,name,()=>stage.classList.remove("buffering"));
  on(stage,"pointermove", e => { if (e.pointerType === "mouse") reveal(); });
  on(stage,"focusin",reveal);
  on(stage,"keydown", e => {
    if (ui.choosing && e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      return ui.dismiss();
    }
    if (ui.locked || ui.choosing) return;
    if (!hasSource() || e.altKey || e.ctrlKey || e.metaKey || e.target === seek || e.target.tagName === "SELECT") return;
    const key = e.key.toLowerCase();
    if (["k","m","f","j","l"].includes(key)) {
      e.preventDefault();
      if (key === "j" || key === "l") jump(key === "j" ? -10 : 10);
      else if (!e.repeat) {
        if (key === "k") toggle();
        if (key === "m") sound.onclick();
        if (key === "f") full.onclick();
      }
      return;
    }
    if (["ArrowLeft","ArrowRight"].includes(e.key) && Number.isFinite(video.duration)) {
      e.preventDefault();
      jump(e.key === "ArrowLeft" ? -10 : 10);
      reveal();
    }
  });

  function jump(seconds) {
    if (!Number.isFinite(video.duration)) return;
    cancel();
    video.currentTime = Math.max(0,Math.min(video.duration,video.currentTime + seconds));
    progress();
    save();
    note.textContent = (seconds > 0 ? "快进 " : "快退 ") + Math.abs(seconds) + " 秒";
    note.hidden = false;
    hold = setTimeout(cancel, 800);
    reveal();
  }
  function checkPresentation(event) {
    if (nativeFull || !hasSource() || document.fullscreenElement === stage) return false;
    if (event?.type !== "webkitbeginfullscreen" && !video.webkitDisplayingFullscreen &&
        video.webkitPresentationMode !== "fullscreen") return blocked;
    video.pause();
    if (!blocked) {
      blocked = true;
      try {
        if (video.webkitExitFullscreen) video.webkitExitFullscreen();
        else video.webkitSetPresentationMode?.("inline");
      } catch {}
    }
    fullOnly("客户端限制了页内播放，请点右下角全屏。");
    return true;
  }
  function fullOnly(text) {
    blocked = true;
    el("play-hint").hidden = false;
    el("play-message").textContent = text;
    stage.classList.add("full-only");
    bar.hidden = false;
    surface.hidden = true;
    reveal();
  }
  on(video,"webkitbeginfullscreen",checkPresentation);
  on(video,"webkitpresentationmodechanged",checkPresentation);
  on(video,"webkitendfullscreen", () => {
    if (!nativeFull) return;
    nativeFull = false;
    video.controls = false;
    if (blocked) { video.pause(); el("play-hint").hidden = false; surface.hidden = true; }
    state();
  });
  on(document,"fullscreenchange", () => {
    if (leaveDialog) return;
    if (document.fullscreenElement !== stage) ui.reset();
    full.setAttribute("aria-label",document.fullscreenElement === stage ? "退出全屏" : "全屏");
    reveal();
  });
  function layoutChanged() {
    if (press) suppressTap = true;
    cancel();
    reveal();
  }
  function enterWindowFullscreen(host) {
    host.id = "wide-player";
    host.setAttribute("aria-label","全屏播放");
    // Keep the exact position and scroll height in both episode and article views.
    const slot = document.createElement("div");
    slot.style.height = stage.getBoundingClientRect().height + "px";
    slot.setAttribute("aria-hidden","true");
    document.body.appendChild(host);
    leaveDialog = () => {
      host.onclose = host.oncancel = null;
      ui.reset();
      direction?.dispose();
      direction = leaveDialog = null;
      if (host.open) host.close();
      slot.replaceWith(stage);
      host.remove();
      full.setAttribute("aria-label","全屏");
      layoutChanged();
    };
    host.onclose = leaveDialog;
    host.oncancel = event => {
      if (ui.choosing) { event.preventDefault(); ui.dismiss(); }
      else if (direction?.menuOpen) { event.preventDefault(); direction.closeMenu(); }
    };
    host.showModal();
    stage.replaceWith(slot);
    host.appendChild(stage);
    if (video.canvas && typeof watchPlayerDirection === "function") {
      direction = watchPlayerDirection(stage, layoutChanged);
    } else {
      el("wide-rotate").hidden = true;
    }
    layoutChanged();
    full.setAttribute("aria-label","退出全屏");
  }
  full.onclick = async () => {
    cancel();
    try {
      // Returning must still work during an episode switch or after an error.
      if (document.fullscreenElement === stage) return await document.exitFullscreen();
      if (leaveDialog) return leaveDialog();
      if (!hasSource()) return;
      if (!blocked && !video.canvas && stage.requestFullscreen && document.fullscreenEnabled) {
        try {
          await stage.requestFullscreen();
          return;
        } catch {
          // Embedded fnOS windows can deny the request even when the API exists.
          if (disposed || leaveDialog || !hasSource() || document.fullscreenElement === stage) return;
        }
      }
      const host = !blocked && document.createElement("dialog");
      if (host && typeof host.showModal === "function") {
        enterWindowFullscreen(host);
      } else if (video.webkitEnterFullscreen) {
        nativeFull = true;
        video.controls = true;
        video.webkitEnterFullscreen();
        if (video.paused) await video.play();
      } else throw Error();
    } catch {
      leaveDialog?.();
      nativeFull = video.controls = false;
      note.textContent = "全屏暂不可用";
      note.hidden = false;
      hold = setTimeout(cancel, 1700);
    }
  };
  const back = el("wide-back");
  if (back) back.onclick = () => full.click();
  on(window,"resize", () => {
    if (leaveDialog || document.fullscreenElement === stage) layoutChanged();
  });
  function interrupt(event) {
    cancel();
    if (video.canvas && (event.type === "pagehide" || document.visibilityState === "hidden")) video.pause();
    reveal();
    save();
  }
  on(window,"blur",interrupt);
  on(window,"pagehide",interrupt);
  on(document,"visibilitychange",interrupt);
  function reset() {
    ui.reset();
    cancel();
    clearTimeout(fade);
    blocked = nativeFull = suppressTap = video.controls = false;
    bar.hidden = true;
    for (const cls of ["portrait","quiet","buffering","full-only"]) stage.classList.remove(cls);
  }
  return {ready,progress,message,checkPresentation,fullOnly,reset,dispose() {
    disposed = true;
    leaveDialog?.();
    for (const remove of listeners) remove();
    reset();
    ui.destroy();
  }};
}

