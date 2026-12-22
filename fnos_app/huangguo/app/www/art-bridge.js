/* ArtPlayer 5.4 renders one control surface for native media and InlineMovie.
   Keep the NAS session and decoder lifecycle in mountPlayer. */
"use strict";
Artplayer.LOG_VERSION = false;
Artplayer.CONTEXTMENU = false;
Artplayer.REMOVE_SRC_WHEN_DESTROY = false;
Artplayer.RECONNECT_TIME_MAX = 0; // signed media URLs are renewed by the application
Artplayer.CONTROL_HIDE_TIME = Infinity; // one hide timer shared with touch, menus and lock

function connectCanvas(movie) {
  const canvas = movie.canvas;
  for (const key of ["currentTime","muted","volume","playbackRate"]) {
    Object.defineProperty(canvas, key, {get:()=>movie[key], set:value=>{ movie[key] = value; }});
  }
  for (const key of ["duration","paused","ended","videoWidth","videoHeight"]) {
    Object.defineProperty(canvas, key, {get:()=>movie[key]});
  }
  Object.defineProperty(canvas,"playing",{get:()=>!movie.paused && !movie.ended && !movie.stalled});
  canvas.play = () => movie.play();
  canvas.pause = () => movie.pause();
  canvas.buffered = {length:0};
  // Forward DOM events, never start an additional hidden video or audio stream.
  const bindings = [];
  for (const type of ["loadedmetadata","durationchange","playing","waiting","play","timeupdate","ratechange","volumechange","ended","pause"]) {
    const handler = () => {
      if (type === "playing") canvas.dispatchEvent(new Event("canplay"));
      canvas.dispatchEvent(new Event(type));
    };
    movie.addEventListener(type, handler);
    bindings.push(()=>movie.removeEventListener(type, handler));
  }
  return () => bindings.forEach(remove=>remove());
}

function mountArt(video, single, reveal) {
  const el = id => document.getElementById(id);
  const stage = el("stage"), rate = el("play-rate"), drawer = el("art-drawer");
  const lock = el("art-lock"), fit = el("art-fit");
  const detach = video.canvas ? connectCanvas(video) : null;
  const art = new Artplayer({
    container: el("art-host"), url:"", proxy:()=>video.canvas || video,
    theme:"#ffda50", playsInline:true, volume:1, lang:"zh-cn",
    gesture:false, hotkey:false, autoOrientation:false, backdrop:false,
    moreVideoAttr:{preload:"metadata","webkit-playsinline":true}
  });
  // Avoid sharing ArtPlayer volume writes with other apps on the same NAS.
  art.storage.name = (globalThis.hgStoragePrefix || "") + "hg.art.volume";
  const initial = art.storage.get("volume");
  art.video.volume = typeof initial === "number" && initial>=0 && initial<=1 ? initial : 1;
  const {$player, $bottom, $progress} = art.template;
  $bottom.id = "inline-bar";
  for (const id of ["play-hint","play-start"]) $player.insertBefore(el(id), $bottom);
  const play = art.controls.playAndPause, sound = art.controls.volume;
  play.id = "inline-toggle";
  sound.id = "sound";
  art.controls.time.id = "inline-time";
  for (const node of [play,sound]) {
    node.tabIndex=0;
    node.setAttribute("role","button");
    node.onkeydown = e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        node.click();
      }
    };
  }
  sound.setAttribute("aria-label","静音");
  function control(name, index, button) {
    art.controls.add({name,position:"right",index,html:button});
  }
  control("speed", 10, rate);
  control("fit", 20, fit);
  if (!single) {
    control("episodes", 30, el("art-episodes"));
    art.controls.add({
      name:"nextEpisode", position:"left", index:15,
      html:'<button type="button" id="art-next" aria-label="下一集"><svg viewBox="0 0 24 24"><path d="M5 5v14l11-7z" fill="currentColor" stroke="none"/><path d="M18 5v14"/></svg></button>',
      click:()=>el("next-ep").click()
    });
  }
  control("expand", 40, el("inline-full"));
  // A range above the painted timeline handles both directions of rotation.
  // On desktop the standard ArtPlayer hover and scrubbing remain available.
  $bottom.insertBefore(el("inline-seek"), $progress);
  const grid = drawer.querySelector(".drawer-options");
  function dismiss() {
    const opener = drawer.dataset.kind === "rate" ? rate : el("art-episodes");
    drawer.hidden = true;
    stage.classList.remove("choosing");
    grid.replaceChildren();
    reveal();
    opener?.focus({preventScroll:true});
  }
  function choose(kind, title, entries) {
    drawer.dataset.kind = kind;
    drawer.querySelector("strong").textContent = title;
    grid.replaceChildren();
    let active;
    for (const entry of entries) {
      const item = document.createElement("button");
      item.type = "button";
      item.textContent = entry.text;
      item.setAttribute("aria-pressed",String(entry.current));
      if (entry.local) item.className = "cached";
      item.onclick = () => { dismiss(); entry.select(); };
      grid.append(item);
      if (entry.current) active = item;
    }
    stage.classList.add("choosing");
    drawer.hidden = false;
    grid.scrollTop = active ? active.offsetTop - (grid.clientHeight-active.clientHeight)/2 : 0;
    reveal();
    // Hiding the controls removes focus from the trigger. Keep Escape and
    // keyboard navigation inside the player while the drawer is open.
    (active || drawer.querySelector("header button")).focus({preventScroll:true});
  }
  drawer.querySelector("header button").onclick = dismiss;
  drawer.onclick = e => { if(e.target === drawer) dismiss(); };
  function rateLabel() {
    const speed = video.playbackRate || Number(rate.value) || 1;
    rate.textContent = speed === 1 ? "倍速" : speed + "×";
    rate.setAttribute("aria-label","播放倍速，当前 " + speed + " 倍");
  }
  rate.onclick = () => choose("rate","播放速度",[.5,.75,1,1.25,1.5,1.75,2,2.5,3].map(value=>({
    text:value+"×", current:value === Number(rate.value),
    select() { rate.value = String(value); rate.onchange(); rateLabel(); }
  })));
  fit.onclick = () => {
    const crop = stage.classList.toggle("crop");
    fit.textContent = crop ? "填充" : "适应";
    fit.setAttribute("aria-pressed",String(crop));
    reveal();
  };
  if (!single) el("art-episodes").onclick = () => {
    const list = Array.from(el("episodes").children);
    choose("episodes","选集 · 共 " + list.length + " 集",list.map(btn=>({
      text:btn.textContent, current:btn.getAttribute("aria-pressed")==="true",
      local:btn.classList.contains("on-disk"), select() { btn.click(); }
    })));
  };
  function setLock(value) {
    stage.classList.toggle("screen-locked",value);
    lock.setAttribute("aria-pressed",String(value));
    lock.setAttribute("aria-label",value?"解除锁定":"锁定控件");
    art.isLock = value;
    $bottom.inert = value;
    reveal();
  }
  lock.onclick = () => setLock(!art.isLock);
  art.on("video:play",rateLabel);
  art.on("video:ratechange",rateLabel);
  art.on("video:loadedmetadata",rateLabel);
  art.on("video:ended",()=>setLock(false));
  art.on("video:playing",()=>art.template.$player.classList.remove("art-error"));
  return {
    art,
    get locked() { return art.isLock; },
    get choosing() { return !drawer.hidden; },
    show(value) { art.controls.show = value; },
    preview(value) { art.emit("setBar","played",value); },
    dismiss,
    reset() {
      if (art.isLock) setLock(false);
      if (!drawer.hidden) dismiss();
      stage.classList.remove("crop");
      fit.textContent = "适应";
      fit.setAttribute("aria-pressed","false");
    },
    destroy() { detach?.(); art.destroy(); }
  };
}
