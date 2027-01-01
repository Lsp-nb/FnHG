(() => {
  "use strict";

  const ROOT = location.pathname.replace(/[/]+$/, "").replace(/[/]index[.]html$/i, "");
  const API = ROOT + "/api";
  const state = createPageState();
  const isAdmin = document.documentElement.getAttribute("data-role") !== "viewer";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const storagePrefix = globalThis.hgStoragePrefix || "";
  const THEME_KEY = storagePrefix + "hg-theme";
  const HOME_CACHE_KEY = storagePrefix + "hg.home.cache";

  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", next);
    const btn = $("#theme-toggle");
    if (btn) {
      const use = btn.querySelector("use");
      if (use) use.setAttribute("href", next === "dark" ? "#i-sun" : "#i-moon");
      btn.querySelector("span").textContent = next === "dark" ? "切换浅色" : "切换深色";
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", next === "dark" ? "#0b0b0d" : "#f5f5f7");
    try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function posterUrl(item) {
    if (!isAdmin || !item.cover_folder) return imgUrl(item.cover);
    return API + "/local-cover?id=" + encodeURIComponent(item.id) +
      "&folder=" + encodeURIComponent(item.cover_folder);
  }

  function imgUrl(url) {
    return url ? API + "/image?url=" + encodeURIComponent(url) : "";
  }

  async function api(path, options = {}) {
    const opts = Object.assign({ headers: {} }, options);
    const timeout = opts.timeout === undefined ? 30000 : opts.timeout;
    delete opts.timeout;
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let controller, timer;
    if (!opts.signal && !opts.keepalive && timeout > 0 && typeof AbortController !== "undefined") {
      controller = new AbortController();
      opts.signal = controller.signal;
      timer = setTimeout(() => controller.abort(), timeout);
    }
    let res;
    try {
      res = await fetch(API + path, opts);
    } catch (e) {
      if (controller && controller.signal.aborted) {
        const err = new Error("请求超时，请稍后重试");
        err.name = "AbortError";
        throw err;
      }
      throw e;
    } finally {
      if (timer) clearTimeout(timer);
    }
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      throw Object.assign(new Error("响应解析失败 (HTTP " + res.status + ")"), {status:res.status});
    }
    if (!res.ok || !data || data.ok === false) {
      const err = new Error((data && data.error) || ("HTTP " + res.status));
      err.status = res.status;
      throw err;
    }
    if (Array.isArray(data.data) && data.pagination) data.data.pagination = data.pagination;
    return data.data;
  }

  function toast(msg, isError = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast" + (isError ? " error" : "");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  let disposePlayer, returnFocus;
  function resetPlayer() {
    if (disposePlayer) {
      disposePlayer();
      renderContinue();
      $$(".drama").forEach(updateResume);
    }
    disposePlayer = null;
    $(".modal-card").classList.remove("theater");
    $(".modal-card").setAttribute("aria-modal","true");
    $(".content").inert = false;
  }
  function showModal(html) {
    if (state.tab === "reels") {
      $("#site-head").classList.remove("reel-head");
      reels.stop();
    }
    resetPlayer();
    $(".modal-card").classList.remove("reading");
    if (!returnFocus && document.activeElement) returnFocus = document.activeElement;
    $("#modal-body").innerHTML = html;
    $("#modal").classList.remove("hidden");
    $(".app-shell").inert = true;
    $("#modal-close").focus?.({preventScroll: true});
  }

  function closeModal() {
    modalRoute = null;
    resetPlayer();
    state.modalRequest++;
    $("#modal").classList.add("hidden");
    $(".modal-card").classList.remove("reading");
    $("#modal-body").innerHTML = "";
    $(".app-shell").inert = false;
    returnFocus?.focus?.({preventScroll:true});
    returnFocus = null;
  }

  let modalRoute = null, restoring = false, navigationId = 0;
  let renderedQuery, renderedHome;
  const navigation = createPageHistory(captureView, restoreView, visible => {
    $("#page-back").hidden = !visible;
    $("#reel-back").hidden = !visible;
  });
  function visit(...key) {
    if (restoring) return;
    ++navigationId;
    return navigation.push(...key);
  }
  function captureView() {
    if (modalRoute) {
      const video = $("#screen");
      const episode = Number($('#episodes [aria-pressed="true"]')?.textContent);
      const position = video && Number.isFinite(video.duration) ? {
        time:video.currentTime, paused:video.paused, muted:video.muted
      } : null;
      return {modal:{...modalRoute, position:position || modalRoute.position, episode:episode || modalRoute.episode,
        scroll:$(".modal-card").scrollTop, line:$("#play-line")?.value, autoNext:$("#auto-next")?.checked,
        episodesTop:$("#episodes")?.scrollTop, download:!!$(".watch-download")?.open,
        eps:$("#dl-eps")?.value, cover:$("#dl-cover")?.checked,
        postIndex:$("#stage")?.closest?.(".post-video")?.dataset.index}};
    }
    const {tab,browseMode,query,channel,channelView,modulePage,tagName,tagSlug,rankType,
      topicSlug,topicTitle,topicPage,jobFilter,recentLimit,libraryQuery} = state;
    return {
      page:{tab,browseMode,query,channel,channelView,modulePage,tagName,tagSlug,rankType,
        topicSlug,topicTitle,topicPage,jobFilter,recentLimit,libraryQuery},
      scroll:document.documentElement.scrollTop, tabs:$("#tabs").scrollLeft,
      shelf:$("#continue-list").scrollLeft, shelfHeight:$("#continue-section").offsetHeight,
      tags:$("#hot-tags").scrollLeft, feature:state.featureIndex,
      member:tab === "personal" ? personalPage.position() : null,
      reel:tab === "reels" ? reels.position() : null,
      home:tab === "search" && browseMode === "home" ? renderedHome : null,
      random:tab === "module" && channelView === "random" ? state.randomList : null
    };
  }

  function startModal(kind, id, options) {
    // A second selection during loading replaces the pending request. Once the
    // player is open, a link in its header is a new step in the same history.
    const base = modalRoute?.base || visit(kind,id);
    if (modalRoute && $(".modal-card").classList.contains("theater")) visit(kind,id);
    modalRoute = {kind,id,base,...options};
  }

  async function restoreView(saved) {
    const token = ++navigationId;
    const view = saved.modal?.base || saved;
    const {tab,topicSlug,topicTitle,browseMode,query} = view.page;
    const samePanel = modalRoute?.base === view;
    const retainedSearch = $("#panel-search").dataset.mode === browseMode && $("#search-results").dataset.loaded &&
      (browseMode !== "query" || renderedQuery === query) && (browseMode !== "home" || renderedHome === view.home);
    refreshing?.cancel();
    closeQuick(); closeBlog(); closeSearch(); expandChannels(false);
    if (modalRoute) closeModal();
    if (!samePanel) ++state.listRequest;
    Object.assign(state,view.page);
    updateTabs(tab);
    $$(".panel").forEach(p => p.classList.toggle("active",p.id === "panel-" + tab));
    if (tab === "personal") personalPage.restore(view.member);
    if (tab === "recent") $("#recent-limit").value = state.recentLimit;
    if (tab === "library") {
      [$("#lib-input").value,$("#lib-module").value,$("#lib-score").value] = state.libraryQuery;
    }
    if (tab === "search") $("#search-input").value = browseMode === "query" ? query[3] : "";
    let loading;
    restoring = true;
    try {
      if (tab === "reels") {
        if (!saved.modal) loading = reels.restore(view.reel);
      } else if (tab === "search" && !retainedSearch && view.home) {
        loading = browse(false,false,view.home);
      } else if (tab === "module" && view.random) {
        loading = loadModule(view.random);
      } else if ((!samePanel || tab === "personal") && !(tab === "search" && retainedSearch)) {
        loading = reloadPanel(tab,topicSlug ? {slug:topicSlug,title:topicTitle} : null);
      }
      if (saved.modal) {
        const m = modalRoute = saved.modal;
        const options = {restore:m.position,muted:m.position?.muted ?? m.muted,line:m.line,autoNext:m.autoNext};
        loading = Promise.all([loading,m.kind === "post" ? openPost(m.id,m) :
          openDetail(m.id,!!m.position || m.autoplay,m.download,m.disk,m.episode || m.startEpisode,options)]);
      }
    } finally { restoring = false; }
    await loading;
    if (token !== navigationId) return;
    if (tab === "search" && browseMode === "home") {
      if (state.featured.length && view.feature !== state.featureIndex) showFeature(view.feature);
      $("#hot-tags").scrollLeft = view.tags;
      $("#continue-list").scrollLeft = view.shelf;
    }
    $("#tabs").scrollLeft = view.tabs;
    // A first play (or clearing history) can add or remove a shelf above the saved row.
    const shift = tab === "search" && browseMode === "home" && view.scroll > $("#spotlight").offsetHeight
      ? $("#continue-section").offsetHeight - view.shelfHeight : 0;
    document.documentElement.scrollTop = view.scroll + shift;
    if (saved.modal) {
      const m = saved.modal;
      if ($("#episodes")) $("#episodes").scrollTop = m.episodesTop;
      if ($("#dl-eps") && m.eps != null) $("#dl-eps").value = m.eps;
      if ($("#dl-cover") && m.cover != null) $("#dl-cover").checked = m.cover;
      $(".modal-card").scrollTop = m.scroll;
    }
  }

  function setTab(tab, topic, changes = {}) {
    if (!isAdmin && ["library", "settings", "jobs"].includes(tab)) return;
    if (tab === "search") visit(tab,"home");
    else if (tab === "module") visit(tab,changes.channel,changes.channelView,changes.modulePage,changes.tagSlug);
    else if (tab === "rank") visit(tab,changes.rankType || state.rankType || "hot");
    else if (tab === "topics") visit(tab,topic?.slug || "",topic?.page || 1);
    else if (tab === "personal") {
      const {section,page,query} = personalPage.position();
      visit(tab,changes.section || section,changes.section ? 1 : page,changes.section ? "" : query);
    }
    else visit(tab);
    if (modalRoute) closeModal();
    if (tab === "personal" && changes.section) personalPage.choose(changes.section);
    if (tab === "module" || tab === "rank") Object.assign(state, changes);
    closeBlog();
    closeQuick();
    expandChannels(false);
    closeSearch();
    document.documentElement.scrollTop = 0;
    if (tab === "search" && (state.tab === tab || state.browseMode !== "home")) return browse(false);
    if (tab === "topics") state.topicPage = topic?.page || 1;
    if (state.tab !== tab) {
      if (refreshing) refreshing.cancel();
      state.listRequest++;
      closeModal();
    }
    state.tab = tab;
    updateTabs(tab);
    showPanel(tab, topic);
  }

  function updateTabs(tab) {
    $("#site-head").classList.toggle("reel-head",tab === "reels");
    $("#quick-search span").textContent = tab === "search" && state.browseMode === "query" ? state.query[3] || "搜索短剧、漫剧" : "搜索短剧、漫剧";
    if (tab !== "reels") reels.stop();
    $("#personal-button").setAttribute("aria-current",tab === "personal" ? "page" : "false");
    if (tab !== "personal") personalPage.leave();
    $$(".tab").forEach(b => {
      const active = b.dataset.tab === tab && (!b.dataset.channel || b.dataset.channel === state.channel);
      b.classList.toggle("active", active);
      b.setAttribute("aria-current", active ? "page" : "false");
    });
    const dock = tab === "reels" ? "reel-refresh" : tab === "rank" ? "reel-rank" :
      tab === "personal" ? "reel-mine" : "dock-home";
    for (const id of ["dock-home","reel-refresh","reel-rank","reel-mine"]) {
      $("#"+id).setAttribute("aria-current", id === dock ? "page" : "false");
    }
    $("#reel-refresh").setAttribute("aria-label",tab === "reels" ? "推荐，换一批" : "为你推荐");
    $("#tasks-link").classList.toggle("active",tab === "jobs");
    const nav = $("#tabs"), selected = $(".active",nav);
    if (selected && !mobileLayout?.matches && nav.scrollHeight > nav.clientHeight) {
      const top = selected.offsetTop, bottom = top + selected.offsetHeight;
      if (top < nav.scrollTop) nav.scrollTop = top;
      else if (bottom > nav.scrollTop + nav.clientHeight) nav.scrollTop = bottom - nav.clientHeight;
    }
    if (selected && nav.scrollWidth > nav.clientWidth) {
      const left = selected.getBoundingClientRect().left - nav.getBoundingClientRect().left;
      if (left < 0 || left + selected.offsetWidth > nav.clientWidth) {
        nav.scrollLeft += left - (nav.clientWidth - selected.offsetWidth) / 2;
      }
    }
  }

  function showPanel(tab, topic) {
    $$(".panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + tab));
    if (tab === "search" && $("#panel-search").dataset.mode === state.browseMode && $("#search-results").dataset.loaded) return;
    return reloadPanel(tab, topic);
  }

  function reloadPanel(tab, topic, manual = false) {
    switch (tab) {
      case "reels": return reels.open();
      case "search":
        if (state.browseMode === "query") return loadSearch(...state.query);
        return browse(state.browseMode === "disk", manual);
      case "rank": return loadRank();
      case "module": return loadModule();
      case "recent": return loadRecent();
      case "topics": return topic?.slug ? loadTopic(topic.slug, topic.title, state.topicPage) : loadTopics(state.topicPage);
      case "personal": return personalPage.load();
      case "library": return loadLibrary();
      case "jobs": return loadJobs();
      case "settings": return loadSettings(manual);
    }
  }

  let refreshing = null;
  async function refreshCurrent() {
    const tab = state.tab;
    if (refreshing?.tab === tab) return;
    const token = refreshing = {tab};
    function busy(value) {
      const button = $("#refresh-status");
      button.disabled = value;
      button.setAttribute("aria-busy", String(value));
    }
    token.cancel = () => { refreshing = null; busy(false); };
    busy(true);
    try {
      const topic = tab === "topics" && state.topicSlug ? {slug:state.topicSlug, title:state.topicTitle} : null;
      if (tab !== "settings") loadStatus();
      const result = await reloadPanel(tab, topic, true);
      if (refreshing !== token || state.tab !== tab || result == null) return;
      if (result === false) toast("刷新失败，请检查连接或目录授权", true);
      else if (result === "partial") toast("首页已更新，部分栏目加载失败", true);
      else toast(tab === "settings" && state.dirtySettings.size ? "已刷新，保留未保存的修改" : "已刷新");
    } catch (e) {
      if (refreshing === token && state.tab === tab) toast("刷新失败，" + e.message, true);
    } finally {
      if (refreshing === token) { refreshing = null; busy(false); }
    }
  }

  function renderEmpty(container, text) {
    container.innerHTML = '<div class="empty">' + esc(text) + "</div>";
  }

  function renderLoading(container) {
    container.innerHTML = '<div class="loading" role="status">加载中…</div>';
  }

  function fallbackArt(title) {
    const name = String(title || "黄果");
    let hash = 0;
    for (const ch of name) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
    hash = (hash ^ (hash >>> 16)) >>> 0;
    return `<div class="illustration art-${hash % 6}" aria-hidden="true">
      <svg viewBox="0 0 180 240" preserveAspectRatio="xMidYMid slice"><use href="#art-${hash % 3}"/></svg>
      <span>${esc(Array.from(name).slice(0, 8).join(""))}</span></div>`;
  }

  function coverHtml(url, title, cls = "", src = imgUrl(url), priority = "auto") {
    const loading = priority === "high" ? "eager" : "lazy";
    const backup = imgUrl(url);
    const alternate = backup && backup !== src ? ' data-backup="' + esc(backup) + '"' : "";
    const content = src
      ? '<img loading="' + loading + '" decoding="async" fetchpriority="' + priority + '"' + alternate +
        ' src="' + esc(src) + '" alt="' + esc(title) + '">'
      : fallbackArt(title);
    return '<div class="cover ' + cls + '">' + content + '</div>';
  }

  function attachCoverFallback(root) {
    if (!root) return;
    root.querySelectorAll("img").forEach((img) => {
      const src = img.getAttribute("src");
      if (!src) return;
      const delays = [350, 1200, 3000];
      let attempt = 0;
      let waiting = false;
      const fail = () => {
        if (waiting || img.naturalWidth) return;
        if (attempt >= delays.length) {
          img.removeEventListener("error", fail);
          img.style.opacity = "";
          const cover = img.closest(".cover");
          if (cover) cover.innerHTML = fallbackArt(img.alt);
          return;
        }
        waiting = true;
        const delay = delays[attempt++];
        img.style.opacity = "0";
        setTimeout(() => {
          if (!img.isConnected || img.naturalWidth) return;
          waiting = false;
          // Keep the signed URL inside the encoded parameter intact.
          const backup = img.dataset.backup;
          img.src = backup && attempt >= 2
            ? backup + (attempt === 2 ? "" : "&retry=1")
            : src + "&retry=" + attempt;
        }, delay);
      };
      img.addEventListener("error", fail);
      img.addEventListener("load", () => {
        img.style.opacity = "";
        img.removeEventListener("error", fail);
      }, {once:true});
      if (img.complete && img.currentSrc && !img.naturalWidth) fail();
    });
  }

  const recentKey = storagePrefix + "hg.watch.recent";
  function recentViews() {
    try {
      const data = JSON.parse(localStorage.getItem(recentKey));
      return Array.isArray(data) ? data.filter(x => x && Number.isInteger(x.id)).slice(0,20) : [];
    } catch { return []; }
  }
  function personal(path, body) {
    return api("/personal/" + path, body ? {method:"POST", body, keepalive:path === "progress"} : {});
  }

  function recordInfo(m, type, disk=false) {
    return {type, id:Number(m.id), title:m.title, cover:m.cover, cover_folder:m.cover_folder, disk};
  }

  const resumes = new Map();
  // Keep personal data out of the shared and persistent home feed cache.
  let continued = [];
  function renderContinue() {
    const list = $("#continue-list"), left = list.scrollLeft;
    list.innerHTML = "";
    let count = 0;
    for (const item of continued) {
      const id = String(item.id), saved = resumes.get(id);
      if (!saved?.time || saved.finished || !saved.ep) continue;
      const title = item.title || "ID " + id;
      const button = document.createElement("button");
      button.innerHTML = coverHtml(item.cover,title,"",posterUrl(item)) +
        '<span><b>' + esc(title) + '</b><small>第 ' + esc(saved.ep) + ' 集 · ' + clock(saved.time) +
        '</small></span><svg class="icon" aria-hidden="true"><use href="#i-play"/></svg>';
      button.onclick = () => openDetail(item.id,true,false,item.disk,saved.ep,{start:saved});
      list.appendChild(button);
      if (++count === 6) break;
    }
    $("#continue-section").hidden = !count;
    list.scrollLeft = left;
    attachCoverFallback(list);
  }
  const clock = n => Math.floor(n / 60) + ":" + String(Math.floor(n % 60)).padStart(2,"0");
  let historyWrite = Promise.resolve(), reactionWrite = Promise.resolve(), resumeRevision = 0;
  async function loadResumes() {
    const revision = ++resumeRevision;
    try {
      await historyWrite;
      const data = await personal("resumes");
      if (revision !== resumeRevision) return;
      resumes.clear();
      for (const row of data) resumes.set(String(row.id),row);
      $$(".drama").forEach(updateResume);
      continued = [];
      renderContinue();
      if (!resumes.size) return;
      const {items} = await personal("history?page=1");
      if (revision !== resumeRevision) return;
      continued = items.filter(item => item.type === "video" && resumes.has(String(item.id)));
      renderContinue();
    } catch {} // A temporarily unavailable history must not block the catalogue.
  }
  function rememberView(item) {
    let visit;
    const queue = run => {
      historyWrite = historyWrite.then(run).catch(() => toast("历史记录保存失败，请检查应用存储",true));
    };
    queue(async () => { visit = await personal("view",item); });
    return progress => {
      if (item.type === "video") {
        ++resumeRevision;
        const id = String(item.id);
        resumes.set(id,progress);
        if (continued[0] !== item) continued = [item,...continued.filter(row => String(row.id) !== id).slice(0,19)];
      }
      queue(() => visit && personal("progress",{type:item.type,id:item.id,visit,...progress}));
    };
  }

  const quickButton = $("#quick-menu");
  const quickPanel = $("#quick-panel");
  function closeQuick() {
    quickPanel.hidden = true;
    quickButton.setAttribute("aria-expanded", "false");
  }
  function toggleQuick() {
    if (!quickPanel.hidden) return closeQuick();
    closeBlog();
    closeSearch();
    expandChannels(false);
    const bounds = quickButton.getBoundingClientRect?.();
    if (bounds) quickPanel.style.setProperty("--pop-x", (bounds.left + bounds.width / 2) + "px");
    quickButton.setAttribute("aria-expanded", "true");
    quickPanel.hidden = false;
    quickPanel.scrollTop = 0;
    $(isAdmin ? "#quick-downloaded" : "#quick-history").focus?.({preventScroll:true});
  }
  function expandChannels(open) {
    $("#tabs").classList.toggle("expanded",open);
    $(".channel-toggle").setAttribute("aria-expanded", String(open));
    $(".channel-toggle").setAttribute("aria-label", open ? "收起频道" : "展开频道");
  }
  const historyKey = storagePrefix + "hg.search.history";
  let suggestions = {};
  function readSearchHistory() {
    try {
      const list = JSON.parse(localStorage.getItem(historyKey));
      return Array.isArray(list) ? list.filter(q => typeof q === "string").slice(0,12) : [];
    } catch { return []; }
  }
  function closeSearch() {
    $("#site-head").classList.remove("search-open");
    $("#quick-search").setAttribute("aria-expanded", "false");
    $("#suggestions").hidden = true;
    if (document.activeElement === $("#search-input")) $("#search-input").blur();
  }
  function closeBlog() {
    $("#blog-options").hidden = true;
    $("#blog-toggle").setAttribute("aria-expanded", "false");
  }
  function openBlog() {
    if (mobileLayout?.matches) return;
    closeQuick();
    closeSearch();
    const options = $("#blog-options");
    const link = $("#blog-link").getBoundingClientRect();
    options.style.top = Math.min(link.top,window.innerHeight - 110) + "px";
    options.hidden = false;
    $("#blog-toggle").setAttribute("aria-expanded","true");
  }
  function showSuggestions() {
    closeBlog();
    closeQuick();
    expandChannels(false);
    $("#site-head").classList.add("search-open");
    $("#quick-search").setAttribute("aria-expanded", "true");
    const history = $("#search-history");
    history.innerHTML = "";
    const list = readSearchHistory();
    if (!list.length) history.innerHTML = "<p>暂无搜索记录</p>";
    list.forEach(q => {
      const button = document.createElement("button");
      button.textContent = q;
      button.onclick = () => { $("#search-input").value = q; loadSearch(); };
      history.appendChild(button);
    });
    for (const key of ["hot", "guess"]) {
      const items = suggestions[key] || [];
      const section = $("#suggest-" + key);
      section.hidden = !items.length;
      const box = $("div", section);
      box.innerHTML = "";
      items.forEach((item, index) => {
        const b = document.createElement("button");
        b.innerHTML = (key === "hot" ? "<i>" + (index + 1) + "</i>" : coverHtml(item.cover, item.title)) +
          "<span>" + esc(item.title) + "</span>" + (key === "hot" ? "<small>" + esc(item.heat_label) + "</small>" : "");
        b.onclick = () => { closeSearch(); openDetail(item.id, true); };
        box.appendChild(b);
      });
      attachCoverFallback(box);
    }
    $("#suggestions").hidden = false;
  }
  function bindPersonal() {
    const list = $("#member-list"), error = $("#personal-error"), count = $("#member-count");
    const tabs = $$("#member-tabs button"), search = $("#member-query"), reset = $("#member-reset");
    const clear = $("#personal-clear"), migrate = $("#personal-import"), manage = $("#member-manage");
    const batch = $("#member-batch"), all = $("#member-all"), remove = $("#member-remove");
    const names = {history:"历史记录",likes:"我的喜欢",collects:"我的收藏"};
    const actions = {history:"删除",likes:"取消喜欢",collects:"取消收藏"};
    const selected = new Set();
    let section = "history", page = 1, query = "", sequence = 0, timer, rows = [];
    function forgetResume(items) {
      ++resumeRevision;
      if (!items) resumes.clear();
      else for (const item of items) if (item.type !== "post") resumes.delete(String(item.id));
      continued = continued.filter(row => resumes.has(String(row.id)));
      $$(".drama").forEach(updateResume);
      renderContinue();
    }
    function paintSelection() {
      all.textContent = selected.size === rows.length ? "取消全选" : "全选本页";
      remove.textContent = actions[section] + " (" + selected.size + ")";
      remove.disabled = !selected.size;
      rows.forEach(({item,button}) => button.setAttribute("aria-pressed",String(selected.has(item))));
    }
    function editing(on) {
      selected.clear();
      batch.hidden = !on;
      list.classList.toggle("selecting",on);
      manage.hidden = on;
      manage.setAttribute("aria-expanded",String(on));
      if (on) paintSelection();
    }
    function row(item) {
      const el = document.createElement("div"), main = document.createElement("button");
      el.className = "member-row";
      main.className = "member-main";
      const post = item.type === "post", title = item.title || String(item.id);
      const info = [post ? "图文" : item.disk ? "本地" : "短剧"];
      if (item.ep && post && section === "history") info.push("视频 " + item.ep);
      if (item.ep && !post) info.push("第 " + item.ep + " 集");
      if (section === "history") {
        if (item.finished) info.push("已看完");
        else if (item.time) info.push("看到 " + clock(item.time));
        else if (!item.ep && !post) info.push("已浏览");
      }
      const date = new Date(item.stamp).toLocaleString("zh-CN",{year:"numeric",month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
      main.title = title;
      main.innerHTML = coverHtml(item.cover, title, "", posterUrl(item)) +
        '<span class="member-copy"><b>' + esc(title) + '</b><small>' + esc(info.join(" · ")) + '</small><time>' + esc(date) + '</time></span>';
      if (item.duration) {
        const meter = document.createElement("progress");
        meter.max = item.duration; meter.value = item.finished ? item.duration : item.time;
        meter.setAttribute("aria-label","观看进度");
        main.querySelector(".member-copy").appendChild(meter);
      }
      const pick = document.createElement("button"), erase = document.createElement("button");
      pick.className = "member-pick";
      pick.setAttribute("aria-label","选择 " + title);
      pick.onclick = () => {
        if (selected.has(item)) selected.delete(item); else selected.add(item);
        paintSelection();
      };
      main.onclick = () => {
        if (!batch.hidden) return pick.onclick();
        if (post) openPost(item.id);
        else openDetail(item.id,true,false,item.disk,item.ep);
      };
      el.appendChild(main);
      attachCoverFallback(el);
      erase.className = "member-action";
      erase.title = actions[section];
      erase.setAttribute("aria-label",actions[section] + " " + title);
      const icon = {history:"trash",likes:"heart",collects:"star"}[section];
      erase.innerHTML = '<svg class="icon"><use href="#i-' + icon + '"/></svg>';
      erase.dataset.kind = section;
      erase.onclick = () => eraseItems([item],erase);
      el.appendChild(erase);
      el.appendChild(pick);
      rows.push({item,button:pick});
      return el;
    }
    async function eraseItems(items, button) {
      const current = section;
      if (!items.length) return;
      const first = items[0];
      const episode = current === "likes" && first.type === "video" ? "第 " + first.ep + " 集" : "";
      const target = button === remove ? "选中的 " + items.length + " 条记录" : "《" + (first.title || first.id) + "》" + episode;
      if (!confirm("确认" + actions[current] + target + "？" + (current === "history" ? "对应续播进度也会删除。" : ""))) return;
      button.disabled = true;
      try {
        await personal("batch-remove",{section:current,items:items.map(({type,id,ep}) => ({type,id,ep}))});
        if (current === "history") forgetResume(items);
        if (current === section && state.tab === "personal") await load();
      } catch (e) { toast(e.message,true); }
      finally { button.disabled = false; }
    }
    function go(n, next = section, term = query) {
      if (next !== section || n !== page || term !== query) visit("personal",next,n,term);
      if (next !== section) choose(next);
      page = n;
      search.value = query = term;
      reset.hidden = !term;
      document.documentElement.scrollTop = 0;
      return load(n);
    }
    async function load(n=page) {
      clearTimeout(timer);
      if (search.value.trim() !== query) { query = search.value.trim(); n = 1; }
      const request = ++sequence;
      const current = () => request === sequence && state.tab === "personal";
      editing(false);
      manage.disabled = true;
      error.textContent = "";
      count.textContent = "正在加载…";
      list.inert = true;
      list.setAttribute("aria-busy","true");
      clear.hidden = migrate.hidden = $("#member-pages").hidden = $("#member-bottom").hidden = true;
      search.placeholder = "搜索" + names[section];
      tabs.forEach(tab => tab.setAttribute("aria-pressed", String(tab.dataset.section === section)));
      try {
        await Promise.all([historyWrite,reactionWrite]);
        if (!current()) return;
        const data = await personal(section + "?page=" + n + (query ? "&q=" + encodeURIComponent(query) : ""));
        if (!current()) return;
        page = data.page;
        count.textContent = (query ? "找到 " : "共 ") + data.total + " 条";
        rows = [];
        list.innerHTML = "";
        for (const item of data.items) list.appendChild(row(item));
        if (!data.items.length) list.innerHTML = '<div class="member-empty">' + (query ? "没有匹配的记录，试试其他关键词" :
          {collects:"还没有收藏的作品",likes:"还没有喜欢的作品",history:"暂无浏览和观看记录"}[section]) + '</div>';
        manage.disabled = !data.total;
        clear.hidden = section !== "history" || !!query || !data.total;
        migrate.hidden = section !== "history" || !!query || !recentViews().length;
        $("#member-pages").hidden = $("#member-bottom").hidden = data.pages <= 1;
        $("#member-page").value = page;
        $("#member-page").max = data.pages;
        $("#member-total").textContent = "/ " + data.pages;
        $("#member-prev").disabled = page <= 1;
        $("#member-next").disabled = page >= data.pages;
        $("#member-target").max = data.pages;
        $("#member-target").value = page;
        pageButtons($("#member-numbers"),page,data.pages,go);
        return true;
      } catch (e) {
        if (!current()) return;
        rows = [];
        list.innerHTML = "";
        count.textContent = "加载失败，请刷新重试";
        error.textContent = e.message;
        return false;
      } finally {
        if (current()) {
          list.inert = false;
          list.setAttribute("aria-busy","false");
        }
      }
    }
    clear.onclick = async () => {
      if (!confirm("清空当前飞牛用户的全部历史记录和续播进度？喜欢、收藏和下载文件会保留。")) return;
      try {
        await personal("clear",{confirm:true});
        forgetResume();
        if (section === "history" && state.tab === "personal") go(1);
      } catch (e) { error.textContent = e.message; }
    };
    migrate.onclick = async () => {
      const items = recentViews().map(item => {
        let saved;
        try { saved = JSON.parse(localStorage.getItem(storagePrefix+"hg.watch."+item.id)); } catch {}
        return {...recordInfo(item,"video",item.disk),ep:saved?.ep || 0,time:Math.floor(saved?.time || 0)};
      });
      if (!confirm("将此浏览器的 " + items.length + " 条旧记录导入当前飞牛用户？已有记录会保留。")) return;
      try {
        await personal("import",{items});
        loadResumes();
        localStorage.removeItem(recentKey);
        if (section === "history" && state.tab === "personal") go(1);
      } catch (e) { error.textContent = e.message; }
    };
    function choose(next) {
      section = next;
      page = 1;
      search.value = query = "";
      reset.hidden = true;
    }
    function find() {
      if (state.tab !== "personal") return;
      reset.hidden = !search.value;
      go(1,section,search.value.trim());
    }
    search.addEventListener("input",e => {
      clearTimeout(timer);
      reset.hidden = !search.value;
      if (!e.isComposing) timer = setTimeout(find,250);
    });
    search.addEventListener("compositionend",() => { clearTimeout(timer); timer = setTimeout(find,250); });
    $("#member-search").addEventListener("submit",e => { e.preventDefault(); search.blur?.(); find(); });
    reset.addEventListener("click",() => { search.value = ""; find(); });
    for (const [form,input] of [[$("#member-jump"),$("#member-target")],[$("#member-top-jump"),$("#member-page")]]) {
      input.addEventListener("focus", () => input.select?.());
      form.addEventListener("submit", e => {
        e.preventDefault();
        const n = Number(input.value);
        if (Number.isInteger(n) && n >= 1 && n <= Number(input.max)) { input.blur?.(); go(n); }
      });
    }
    tabs.forEach(tab => tab.addEventListener("click", () => go(1,tab.dataset.section,"")));
    $("#member-prev").addEventListener("click", () => go(page-1));
    $("#member-next").addEventListener("click", () => go(page+1));
    manage.addEventListener("click",() => editing(batch.hidden));
    $("#member-cancel").addEventListener("click",() => editing(false));
    all.addEventListener("click",() => {
      if (selected.size === rows.length) selected.clear();
      else rows.forEach(({item}) => selected.add(item));
      paintSelection();
    });
    remove.addEventListener("click",() => eraseItems([...selected],remove));
    for (const id of ["personal-button","reel-mine","recently-seen","quick-history","all-history","head-collects","quick-collects"]) {
      $("#"+id).addEventListener("click", () => {
        const section = id.endsWith("-collects") ? "collects" : id === "recently-seen" || id.endsWith("-history") ? "history" : "";
        setTab("personal",null,section ? {section} : {});
      });
    }
    return {load, choose, position:() => ({section,page,query}),
      restore(saved) {
        ({section,page,query} = saved);
        search.value = query;
        reset.hidden = !query;
      },
      leave() { ++sequence; clearTimeout(timer); search.value = query; reset.hidden = !query; }};
  }

  function bindCatalog() {
    const blog = $("#blog-options");
    let hideBlog;
    for (const node of [$("#blog-link"),$("#blog-toggle"),blog]) {
      node.addEventListener("mouseenter", () => {
        clearTimeout(hideBlog);
        if (node.id === "blog-link") openBlog();
      });
      node.addEventListener("mouseleave", () => { hideBlog = setTimeout(closeBlog,180); });
    }
    $("#blog-toggle").addEventListener("click", () => { if (blog.hidden) openBlog(); else closeBlog(); });
    $$("button",blog).forEach(b => b.onclick = () => channel("chigua",b.dataset.view));
    quickButton.addEventListener("click", toggleQuick);
    $(".channel-toggle").addEventListener("click", () => {
      closeQuick();
      expandChannels(!$("#tabs").classList.contains("expanded"));
    });
    $("#brand-home").addEventListener("click", () => setTab("search"));
    $$(".go-home").forEach(b => b.onclick = () => setTab("search"));
    $("#tasks-link").addEventListener("click", () => setTab("jobs"));
    $("#quick-downloaded").addEventListener("click", () => browse(true));
    $("#quick-search").addEventListener("click", () => {
      showSuggestions();
      $("#search-input").focus?.({preventScroll:true});
    });
    $("#search-input").addEventListener("focus", showSuggestions);
    $("#search-input").addEventListener("click", () => { if ($("#suggestions").hidden) showSuggestions(); });
    $("#clear-search").addEventListener("click", () => {
      try { localStorage.removeItem(historyKey); } catch {}
      showSuggestions();
    });
    for (const id of ["dismiss-search", "search-close"]) $("#" + id).addEventListener("click", closeSearch);
    $("#to-top").addEventListener("click", () => {
      const target = document.scrollingElement || document.documentElement;
      target.scrollTo({top:0, behavior:reducedMotion?.matches ? "instant" : "smooth"});
    });
    document.addEventListener("pointerdown", e => {
      if (!blog.contains(e.target) && !$("#blog-toggle").contains(e.target)) closeBlog();
      if (!quickPanel.hidden && !quickButton.contains(e.target) && !quickPanel.contains(e.target)) closeQuick();
      if (!$("#site-search").contains(e.target) && !$("#quick-search").contains(e.target)) closeSearch();
      if (!$("#site-head").contains(e.target)) expandChannels(false);
    });
    document.addEventListener("keydown", e => {
      if (e.key === "/" && !mobileLayout?.matches && !e.ctrlKey && !e.altKey && !e.metaKey &&
          !e.isComposing && !e.target.isContentEditable && !e.target.closest("input,textarea,select,dialog") &&
          !document.fullscreenElement && !$("#wide-player") && !$(".app-shell").inert) {
        e.preventDefault();
        $("#search-input").focus({preventScroll:true});
        $("#search-input").select();
        return;
      }
      if (e.key !== "Escape") return;
      const hadMenu = !blog.hidden || !quickPanel.hidden || $("#tabs").classList.contains("expanded")
        || $("#site-head").classList.contains("search-open") || !$("#suggestions").hidden;
      closeBlog();
      if (!quickPanel.hidden) quickButton.focus({preventScroll:true});
      closeQuick();
      expandChannels(false);
      closeSearch();
      if (!hadMenu && !$("#modal").classList.contains("hidden") && !document.fullscreenElement && !$("#wide-player")) {
        navigation.back();
      }
    });
    globalThis.addEventListener?.("resize", () => { closeQuick(); closeBlog(); });
    $("#tabs").addEventListener("scroll",closeBlog,{passive:true});
    const siteHead = $("#site-head");
    globalThis.addEventListener?.("scroll", () => siteHead.classList.toggle("scrolled", globalThis.scrollY > globalThis.innerHeight), {passive:true});
    mobileLayout?.addEventListener?.("change", () => {
      closeBlog();
      closeSearch();
      expandChannels(false);
      if (state.browseMode === "home") setFeatured(desktopPicks, mobilePicks);
    });
    for (const row of [$("#hot-tags"),$("#continue-list")]) {
      row.addEventListener("wheel", e => {
        if (e.deltaX || !e.deltaY || e.ctrlKey) return;
        const left = row.scrollLeft;
        row.scrollLeft += e.deltaY;
        if (left !== row.scrollLeft) e.preventDefault();
      }, {passive:false});
    }
  }

  const mobileLayout = globalThis.matchMedia?.("(max-width: 1023px)");
  const reducedMotion = globalThis.matchMedia?.("(prefers-reduced-motion: reduce)");
  let desktopPicks = [], mobilePicks = [], slideTimer, suppressPlayUntil = 0;
  function scheduleFeature() {
    clearTimeout(slideTimer);
    if (state.featured.length < 2 || reducedMotion?.matches) return;
    slideTimer = setTimeout(() => {
      const hero = $("#spotlight");
      if (state.tab === "search" && !disposePlayer && quickPanel.hidden && $("#suggestions").hidden &&
          document.visibilityState === "visible" && !hero.matches(":focus-within") &&
          !(globalThis.matchMedia?.("(hover: hover)").matches && hero.matches(":hover")) &&
          hero.getBoundingClientRect().bottom > 0) {
        showFeature(state.featureIndex + 1);
      } else scheduleFeature();
    }, 7000);
  }

  function showFeature(index) {
    const picks = state.featured;
    const section = $("#spotlight");
    section.hidden = !picks.length;
    if (!picks.length) {
      clearTimeout(slideTimer);
      $("#feature-cover").innerHTML = "";
      $("#feature-art").innerHTML = "";
      return;
    }
    const at = n => (n + picks.length) % picks.length;
    const mobile = mobileLayout?.matches;
    const direction = Math.sign(index - state.featureIndex);
    state.featureIndex = at(index);
    const item = picks[state.featureIndex];
    const title = item.title || ("ID " + item.id);
    const art = $("#feature-art");
    const main = $("#feature-cover");
    const image = it => (mobile && it.mobile_banner) || it.banner || it.cover;
    main.innerHTML = coverHtml(item.cover, title, "", imgUrl(image(item)), "high");
    attachCoverFallback(main);
    art.innerHTML = !mobile || picks.length < 2 ? "" : [-1,1].map(offset => {
      const pick = picks[at(state.featureIndex + offset)];
      return coverHtml(pick.cover, pick.title, "offset-" + offset, imgUrl(image(pick)), "low");
    }).join("");
    attachCoverFallback(art);
    $("#feature-title").textContent = title;
    $("#feature-rank").textContent = item.kicker || "精选推荐";
    const tags = tagsOf(item).slice(0,2);
    $("#feature-meta").textContent = item.subtitle || [...tags, episodeText(item)].filter(Boolean).join(" · ");
    $("#feature-stats").innerHTML = (Number(item.score) > 0 ? "<b>★ " + Number(item.score).toFixed(1) + "</b>" : "") +
      esc(episodeText(item)) + (tags.length ? "<i></i>" + esc(tags.join(" · ")) : "");
    $("#feature-desc").textContent = item.desc || "";
    const play = $("#feature-play");
    if (direction && !reducedMotion?.matches) {
      play.animate?.([{opacity:.6,transform:"translateX(" + direction * (mobile ? 30 : 60) + "px)"}, {opacity:1,transform:"none"}], {duration:320,easing:"ease-out"});
    }
    play.setAttribute("aria-label", "播放 " + title);
    play.onclick = () => { if (Date.now() >= suppressPlayUntil) openDetail(item.id,true); };
    $(".feature-nav").hidden = picks.length < 2;
    const dots = $("#feature-dots");
    Array.from(dots.children).forEach((dot, n) => {
      const active = n === state.featureIndex;
      dot.setAttribute("aria-pressed", String(active));
      if (active && dots.clientWidth) {
        const left = dot.offsetLeft;
        if (left < dots.scrollLeft + 3 || left + dot.offsetWidth > dots.scrollLeft + dots.clientWidth - 3) {
          dots.scrollTo({left:left - (dots.clientWidth - dot.offsetWidth) / 2, behavior:reducedMotion?.matches ? "instant" : "smooth"});
        }
      }
    });
    scheduleFeature();
  }

  function setFeatured(items, phone = []) {
    desktopPicks = items;
    mobilePicks = phone;
    const mobile = mobileLayout?.matches;
    state.featured = (mobile && phone.length ? phone : items).slice(0,20);
    state.featureIndex = 0;
    const dots = $("#feature-dots");
    dots.innerHTML = "";
    state.featured.forEach((item, i) => {
      const dot = document.createElement("button");
      dot.setAttribute("aria-label", "查看推荐 " + (i + 1) + " " + (item.title || ""));
      if (!mobile) dot.innerHTML = coverHtml(item.cover || item.banner,item.title,"",undefined,"low");
      dot.addEventListener("click", () => showFeature(i));
      dots.appendChild(dot);
    });
    attachCoverFallback(dots);
    showFeature(0);
  }

  function updateResume(card) {
    try {
      const saved = resumes.get(String(card.dataset.series));
      const resume = saved?.time > 0 && saved.ep > 0 && !saved.finished;
      card.querySelector(".resume").textContent = resume ? "看到 " + saved.ep + " 集" : "";
      const play = card.querySelector(".detail-btn");
      if (play) play.textContent = resume ? "续播" : "播放";
    } catch {}
  }

  function tagsOf(item) {
    return Array.isArray(item.tags) ? item.tags.map(t => typeof t === "string" ? t : t?.name).filter(Boolean) : [];
  }
  function episodeText(item) {
    return item.episode_label || (item.ep_count ? "更新至" + item.ep_count + "集" : "");
  }
  function catalogCard(item, target) {
    const el = document.createElement("div");
    el.className = "card drama catalog-card";
    if (item.visibility) el.dataset.visibility = item.visibility;
    el.dataset.series = item.id;
    const flags = [];
    if (item.is_original ?? (target === "original")) flags.push('<span class="flag-original">原创</span>');
    if (item.is_new ?? (target === "latest")) flags.push('<span class="flag-new">新片</span>');
    else if (item.is_hot ?? (target === "hot")) flags.push('<span class="flag-hot">热播</span>');
    const rating = Number(item.score);
    const count = Number(item.heat || item.hot);
    const heat = item.heat_label || (count >= 10000 ? (count / 10000).toFixed(1) + "w" : count > 0 ? String(count) : "");
    const episode = episodeText(item);
    const name = item.title || "ID " + item.id;
    const tags = tagsOf(item).slice(0,4).map(tag => '<span class="tag">' + esc(tag) + '</span>').join("");
    el.innerHTML = '<div class="poster" tabindex="0" role="button" aria-label="立即播放 ' + esc(name) + '">' +
      coverHtml(item.cover, name, "", posterUrl(item)) +
      (flags.length ? '<span class="corner flags">'+flags.join("")+'</span>' : '') +
      (rating > 0 ? '<span class="corner points">'+rating.toFixed(1)+'分</span>' : '') +
      (heat ? '<span class="corner views"><svg aria-hidden="true"><use href="#i-flame"/></svg>'+esc(heat)+'</span>' : '') +
      (episode ? '<span class="corner episodes">'+esc(episode)+'</span>' : '') +
      '<span class="play-overlay"><svg class="icon"><use href="#i-play"/></svg>立即播放</span>' +
      '</div><div class="body"><div class="title" title="' + esc(name) + '">' + esc(name) + '</div>' +
      '<div class="meta"><span class="resume"></span>' + tags + '</div></div>';
    updateResume(el);
    attachCoverFallback(el);
    const detail = () => openDetail(item.id,true);
    el.addEventListener("click",detail);
    el.querySelector(".poster").addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); detail(); }
    });
    return el;
  }

  function videoCard(item, opts = {}) {
    const card = document.createElement("div");
    card.className = "card";
    const rank = opts.rank && item.rank ? '<span class="rank-badge' + (item.rank <= 3 ? ' top' : '') + '">' + esc(item.rank) + "</span>" : "";
    const score = Number(item.score) > 0 ? '<span class="rating">★ ' + Number(item.score).toFixed(1) + "</span>" : "";
    const ep = item.episode_label ? esc(item.episode_label) : item.ep_count ? esc(item.ep_count) + " 集" : "";
    const heat = Number(item.heat ?? item.hot);
    const metric = heat >= 10000 ? (heat / 10000).toFixed(1) + "万" : heat;
    const tags = tagsOf(item).slice(0, 2).join(" · ");
    card.className += " drama";
    card.innerHTML =
      '<div class="poster-wrap"><div class="poster">' + coverHtml(item.cover, item.title, "", posterUrl(item)) + rank +
        '<div class="poster-info"><span>' + ep + '</span></div></div>' +
        '<div class="actions">' +
          '<button class="mini detail-btn">播放</button>' +
          '<button class="dl-btn" title="下载到 NAS" aria-label="下载到 NAS"><svg class="icon" aria-hidden="true"><use href="#i-down"/></svg></button>' +
        "</div>" +
      "</div>" +
      '<div class="body">' +
        '<div class="title" title="' + esc(item.title) + '">' + esc(item.title || ("ID " + item.id)) + "</div>" +
        '<div class="meta"><span class="resume"></span>' + score + '<span>' + (item.disk ? "已下载" : heat > 0 ? "热度 " + metric : esc(tags)) + '</span></div>' +
      "</div>";
    card.dataset.series = item.id;
    updateResume(card);
    attachCoverFallback(card);
    card.querySelector(".detail-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      openDetail(item.id, true, false, item.disk);
    });
    card.querySelector(".dl-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      openDetail(item.id, false, true);
    });
    const detail = () => openDetail(item.id, false, false, item.disk);
    card.addEventListener("click", detail);
    const poster = card.querySelector(".poster");
    poster.tabIndex = 0;
    poster.setAttribute("role", "button");
    poster.setAttribute("aria-label", "查看详情 " + (item.title || item.id));
    poster.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      detail();
    });
    return card;
  }

  function postCard(item) {
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML =
      coverHtml(item.cover, item.title) +
      '<div class="body">' +
        '<div class="title">' + esc(item.title || ("ID " + item.id)) + "</div>" +
        (item.desc ? '<div class="post-excerpt">' + esc(item.desc) + '</div>' : "") +
        '<div class="meta"><span>' + esc(item.category || "图文") + '</span>' +
          (item.created_at ? "<span>" + esc(item.created_at.slice(0, 10)) + "</span>" : "") + "</div>" +
        '<div class="actions"><button class="primary">查看详情</button></div>' +
      "</div>";
    attachCoverFallback(card);
    card.addEventListener("click", () => openPost(item.id));
    return card;
  }

  function renderVideos(items, container, opts = {}) {
    container.innerHTML = "";
    if (!items || !items.length) {
      renderEmpty(container, opts.empty || "没有内容");
      return;
    }
    items.forEach((it) => container.appendChild(videoCard(it, opts)));
  }

  function renderPosts(items, container) {
    container.innerHTML = "";
    if (!items || !items.length) {
      renderEmpty(container, "没有内容");
      return;
    }
    items.forEach((it) => container.appendChild(postCard(it)));
  }

  function updateJobBadge(jobs) {
    const count = jobs.filter((j) => ["running", "queued", "cancelling"].includes(j.status)).length;
    const badge = $("#job-badge");
    quickButton.dataset.busy = String(count > 0);
    badge.textContent = count;
    badge.classList.toggle("hidden", count === 0);
  }

  let routeTimer;
  let routeRows = [];
  function updateRouteSelect() {
    const form = $("#settings-form");
    const selected = form.elements.base.value.trim().replace(/\/+$/, "");
    const options = $("#route-select");
    const markup = '<option value="">自动选择最快线路</option>' +
      routeRows.map(row => '<option value="' + esc(row.url) + '">' + esc(row.url.split("://").pop()) +
        (row.ms ? " · " + row.ms + " ms" : row.tested ? " · 未连通" : "") + "</option>").join("") +
      '<option value="custom">自定义地址</option>';
    if (options.innerHTML !== markup) options.innerHTML = markup;
    options.value = !selected || routeRows.some(r => r.url === selected) ? selected : "custom";
  }

  function renderRoutes(routes, site) {
    if (!routes) return;
    const {busy, checked, warning, video} = routes;
    const label = {reconnect:"正在重新连接站点",refresh:"正在获取线路并测速",speed:"正在测速",video:"正在检测视频分片"};
    routeRows = routes.sites || [];
    $("#route-current").textContent = "当前站点　" + (site || "尚未连接");
    const result = busy === "video" ? "正在检测…" :
      video?.at ? video.text + " · " + new Date(video.at * 1000).toLocaleTimeString() : "尚未检测";
    $("#route-video").textContent = "视频源　" + result;
    $("#route-note").textContent = busy ? label[busy] + "…" : warning ||
      (checked ? "上次测速　" + new Date(checked * 1000).toLocaleString() : "尚未测速");
    for (const id of ["refresh","speed","video-test"]) $("#route-" + id).disabled = !!busy;
    $("#settings-refresh").disabled = !!busy;
    $("#settings-refresh").textContent = busy === "reconnect" ? "连接中…" : "重新连接";
    const rowsHtml = [...routeRows].sort((a,b)=>(a.ms || Infinity)-(b.ms || Infinity)).map(row =>
      '<div><span>' + (row.url === site ? "✓ " : "") + esc(row.url.split("://").pop()) +
      '</span><b>' + (row.ms ? row.ms + " ms" : row.tested ? "未连通" : "未测") + "</b></div>").join("");
    const results = $("#route-results");
    if (rowsHtml !== results.innerHTML) results.innerHTML = rowsHtml;
    if (document.activeElement !== $("#route-select")) updateRouteSelect();
    clearTimeout(routeTimer);
    if (busy && state.tab === "settings") routeTimer = setTimeout(() => {
      if (document.visibilityState === "visible" && state.tab === "settings") loadStatus();
    }, 1800);
  }

  async function checkRoutes(action) {
    try {
      await api("/routes", {method:"POST",body:{action}});
      loadStatus();
    } catch (e) { toast(e.message, true); loadStatus(); }
  }

  // A restored WebView may become visible without reloading the document.
  let opened = false;
  async function checkOnOpen() {
    if (opened || document.visibilityState === "hidden") return;
    opened = true;
    try {
      await api("/open", {method:"POST",body:{},timeout:10000});
      if (isAdmin && state.tab === "settings") loadStatus();
    } catch {
      // Allow a later online event to retry without blocking the first video.
      opened = false;
    }
  }

  async function loadStatus() {
    const request = ++state.statusRequest;
    const jobsRequest = state.jobsRequest;
    try {
      const st = await api("/status");
      if (request !== state.statusRequest) return;
      if (!isAdmin || st.is_admin === false) return st;
      if (!setupChecked) {
        setupChecked = true;
        if (st.setup_storage) {
          $("#storage-welcome").hidden = false;
          if (state.tab === "search" && state.browseMode === "home" && !disposePlayer && !document.documentElement.scrollTop && $("#modal").classList.contains("hidden")) setTab("settings");
        }
      }
      $("#reel-setup").hidden = !st.setup_storage;
      renderRoutes(st.routes, st.site_error ? "" : st.site);
      const verEl = $("#app-version");
      if (verEl) verEl.textContent = st.version ? "v" + st.version : "";
      const fields = [
        ["当前站点", st.site || "未连接"],
        ["网络代理", st.proxy_count ? "已配置 " + st.proxy_count + " 条" : "直连"],
        ["最近浏览请求", st.last_browse || "暂无站点请求记录"],
        ["共享目录", st.download_dir || "未设置"],
        ["可访问目录", (st.allowed_roots || []).join("\n") || "无"],
        ["输出目录", st.output_dir || "未设置"],
        ["FFmpeg", st.ffmpeg || "未找到"]
      ];
      const warning = $("#output-error");
      $("#folder-warning").hidden = !st.output_error;
      warning.hidden = !st.output_error;
      warning.textContent = st.output_error || "";
      const status = $("#settings-status");
      const summary = fields.map(([label, value]) =>
        "<div><dt>" + label + "</dt><dd>" + esc(value) + "</dd></div>").join("") +
        (st.site_error ? '<div class="connection-error"><dt>连接状态</dt><dd>' + esc(st.site_error) + "</dd></div>" : "");
      if (status.innerHTML !== summary) status.innerHTML = summary;
      if (state.tab !== "jobs" && jobsRequest === state.jobsRequest) updateJobBadge(st.jobs || []);
      return st;
    } catch (e) {
      if (request !== state.statusRequest) return;
      $("#route-current").textContent = "读取站点状态失败，" + e.message;
    }
  }

  // Only public lists, in this tab. Keep the complete query including page and sort.
  const listCache = new Map();
  async function loadList(box, path, render) {
    const request = ++state.listRequest;
    const cacheable = /^\/(search|catalog|topics?)(\?|$)/.test(path) && !path.includes("&view=random");
    const entry = !refreshing && listCache.get(path);
    const hit = entry && Date.now() - entry.at < 120000;
    if (!hit) renderLoading(box);
    try {
      // Returning from a topic still checks the index for additions/removals.
      const recheck = hit && path.startsWith("/topics");
      if (recheck) render(entry.data);
      const data = hit && !recheck ? entry.data : await api(path);
      if (request !== state.listRequest) return;
      const result = await render(data);
      if (request !== state.listRequest) return;
      if (cacheable && (!hit || recheck)) {
        listCache.delete(path);
        listCache.set(path, {at:Date.now(), data});
        if (listCache.size > 32) listCache.delete(listCache.keys().next().value);
      }
      return result ?? true;
    } catch (e) {
      if (request !== state.listRequest) return;
      listCache.delete(path);
      renderEmpty(box, e.message);
      return false;
    }
  }

  function renderBrowse(items, options) {
    $("#browse-count").textContent = items?.length ? items.length + " 部" : "";
    renderVideos(items, $("#search-results"), options);
  }

  function clearHome() {
    renderedHome = null;
    $("#home-feed").hidden = true;
    $("#home-sections").innerHTML = "";
    $("#hot-tags").innerHTML = "";
    $("#hot-tags").hidden = true;
    setFeatured([]);
  }

  // Only retry the home GET. The service waits 10 s before probing a failed site again.
  let failedHome = 0;
  async function homeRequest(path) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 25000);
    const headers = refreshing ? {"Cache-Control":"no-cache"} : {};
    try { return await api(path, {signal:controller.signal, headers}); }
    finally { clearTimeout(timeout); }
  }

  async function loadHome(box) {
    const request = ++state.listRequest;
    const current = () => request === state.listRequest && state.tab === "search" && state.browseMode === "home";
    const delays = [750, 10250];
    failedHome = 0;
    let cachedShown = false;
    const cached = readHomeCache();
    if (cached) {
      try {
        await homeFeed(cached, {skipExtras:true});
        cachedShown = true;
      } catch { clearHomeCache(); }
      if (!current()) return;
    }
    if (!cachedShown) renderLoading(box);
    for (let attempt = 0; current(); attempt++) {
      try {
        const feed = await homeRequest("/home");
        if (!current()) return;
        if (cachedShown && feed.source === "site" && JSON.stringify(cached) === JSON.stringify(feed)) {
          writeHomeCache(feed);
          return true;
        }
        const result = await homeFeed(feed);
        if (current()) writeHomeCache(feed);
        return result;
      } catch (e) {
        if (!current()) return;
        const denied = e.status === 401 || e.status === 403;
        if (denied) {
          clearHomeCache();
          listCache.clear();
          delete box.dataset.loaded;
        }
        if (cachedShown && !denied) {
          failedHome = request;
          return false;
        }
        clearHome();
        box.hidden = false;
        if (!denied && attempt < delays.length) {
          box.innerHTML = '<div class="loading" role="status">正在连接站点，稍后自动重试…</div>';
          await new Promise(resolve => setTimeout(resolve, delays[attempt]));
          continue;
        }
        if (!denied) failedHome = request;
        const message = e.name === "AbortError" ? "连接超时" : e.message;
        box.innerHTML = '<div class="empty" role="alert">首页加载失败，' + esc(message) +
          '<button type="button" class="primary">重新加载</button></div>';
        $("button", box).onclick = () => refreshCurrent();
        return false;
      }
    }
  }

  function recoverHome() {
    if (failedHome && failedHome === state.listRequest && document.visibilityState === "visible" &&
        state.tab === "search" && state.browseMode === "home" && !disposePlayer) loadHome($("#search-results"));
  }

  function channel(key, view = "", page = 1, tag = {}) {
    const channelView = view || (["duanju","manju"].includes(key) ? "hot" : "");
    setTab("module",null,{channel:key,channelView,modulePage:page,...tag});
  }
  function ranking(type) {
    setTab("rank",null,{rankType:type});
  }
  function homeShelf({title, target, kind, items}) {
    if (!items?.length) return;
    const section = document.createElement("section");
    const head = document.createElement("div");
    head.className = "shelf-head";
    const label = document.createElement("h2");
    label.textContent = title;
    head.appendChild(label);
    const more = target === "latest" ? () => channel("newest") :
      target === "recommend" ? () => channel("recommend") :
      target === "topics" ? () => setTab("topics") :
      ["original", "duanju", "manju", "chigua"].includes(target) ? () => channel(target) :
      ["hot", "potential"].includes(target) ? () => ranking(target) : null;
    if (more) {
      const button = document.createElement("button");
      const caption = {original:"查看全部", recommend:"更多推荐", latest:"全部上新", hot:"更多热播"}[target] || "查看全部";
      button.innerHTML = caption + (target === "original" ? "" : '<i aria-hidden="true"></i>');
      button.setAttribute("aria-label", "更多" + title);
      button.onclick = more;
      head.appendChild(button);
    }
    section.appendChild(head);
    const grid = document.createElement("div");
    grid.className = "grid catalog-grid";
    if (kind === "topic") {
      grid.classList.add("topic-grid");
      for (const topic of items) grid.appendChild(topicCard(topic));
    } else if (kind === "image") {
      grid.classList.add("home-posts");
      renderPosts(items, grid);
    } else {
      for (const item of items) grid.appendChild(catalogCard(item,target));
    }
    section.appendChild(grid);
    $("#home-sections").appendChild(section);
    return section;
  }

  async function homeFeed(feed, {skipExtras = false} = {}) {
    const request = state.listRequest;
    const first = Array.isArray(feed?.sections) && feed.sections.find(s => s?.kind === "video" && s.items?.length);
    if (!first) throw Error("首页没有可显示的视频");
    renderedHome = feed;
    $("#home-sections").innerHTML = "";
    $("#hot-tags").innerHTML = "";
    const catalog = feed.source === "catalog";
    const box = $("#search-results");
    box.innerHTML = "";
    box.hidden = true;
    $("#home-feed").hidden = false;
    renderContinue();
    suggestions = feed.suggestions || {};
    if (!$("#suggestions").hidden) showSuggestions();
    setFeatured(feed.featured || [], feed.mobile_featured);
    const tags = $("#hot-tags");
    const names = catalog && !feed.tags?.length ? [...new Set(first.items.flatMap(tagsOf))].slice(0,12) : (feed.tags || []);
    $("#tag-strip").hidden = tags.hidden = !names.length;
    for (const name of names) {
      const button = document.createElement("button");
      button.textContent = name;
      button.onclick = () => {
        const slug = feed.tag_slugs?.[name];
        if (typeof slug === "string" && slug) {
          return channel("tag","",1,{tagSlug:slug,tagName:name});
        }
        $("#search-input").value = name;
        loadSearch();
      };
      tags.appendChild(button);
    }
    if (!catalog || skipExtras) {
      for (const section of feed.sections) homeShelf(section);
      box.dataset.loaded = "1";
      return true;
    }
    // Reserve the reference site's section order even if the responses race.
    const extra = [
      ["黄果原创", "original", "/module?key=original&page=1&sort=new"],
      ["精选推荐", "recommend", "/rank?type=recommend"],
      ["热播短剧", "hot", "/rank?type=hot"],
      ["专题推荐", "topics", "/topics"]
    ];
    const latestSection = {...first,title:"最近上新"};
    const sections = [null,null,latestSection];
    homeShelf(latestSection);
    const latest = $("#home-sections").children[0];
    const results = await Promise.allSettled(extra.map(async ([title,target,path],index) => {
      const data = await homeRequest(path);
      if (request !== state.listRequest) return;
      const list = Array.isArray(data) ? data : data?.items;
      if (!list?.length) return;
      const section = {title,target,kind:target === "topics" ? "topic" : "video",items:list.slice(0, target === "topics" ? 4 : 8)};
      sections[index < 2 ? index : index + 1] = section;
      const row = homeShelf(section);
      const parent = $("#home-sections");
      if (row && parent.insertBefore) {
        row.dataset.order = String(index);
        if (index < 2) parent.insertBefore(row, index === 0 ? parent.firstElementChild : latest);
        else if (index === 2) parent.insertBefore(row,parent.querySelector('[data-order="3"]'));
      }
    }));
    if (request !== state.listRequest) return;
    renderedHome = {...feed,sections:sections.filter(Boolean)};
    box.dataset.loaded = "1";
    return results.some(r => r.status === "rejected") ? "partial" : true;
  }

  function readHomeCache() {
    try {
      const cached = JSON.parse(localStorage.getItem(HOME_CACHE_KEY) || "null");
      if (!cached?.feed || !Number.isFinite(cached.at) || Date.now() - cached.at > 24 * 60 * 60 * 1000) return null;
      return cached.feed;
    } catch { return null; }
  }

  function writeHomeCache(feed) {
    try {
      localStorage.setItem(HOME_CACHE_KEY, JSON.stringify({at:Date.now(), feed}));
    } catch {}
  }

  function clearHomeCache() {
    try { localStorage.removeItem(HOME_CACHE_KEY); } catch {}
  }

  function switchBrowse(mode) {
    if (modalRoute) closeModal();
    closeQuick();
    closeSearch();
    expandChannels(false);
    document.documentElement.scrollTop = 0;
    if (state.tab !== "search") {
      if (refreshing) refreshing.cancel();
      closeModal();
      state.tab = "search";
      updateTabs("search");
      $$(".panel").forEach(p => p.classList.toggle("active", p.id === "panel-search"));
    }
    if (refreshing && state.browseMode !== mode) refreshing.cancel();
    state.browseMode = $("#panel-search").dataset.mode = mode;
    clearHome();
    $("#search-tabs").hidden = true;
    $("#search-pages").hidden = true;
    $("#search-results").className = "grid";
    $("#search-results").hidden = false;
    $("#browse-count").textContent = "";
    delete $("#search-results").dataset.loaded;
  }

  function browse(disk, manual = false, savedHome) {
    if (!manual) visit("search",disk ? "disk" : "home");
    switchBrowse(disk ? "disk" : "home");
    const box = $("#search-results");
    $("#quick-search span").textContent = "搜索短剧、漫剧";
    $("#browse-title").textContent = disk ? "已下载" : "首页";
    $("#disk-btn").textContent = disk ? "返回首页" : "已下载";
    if (!manual) $("#search-input").value = "";
    if (!disk) {
      if (savedHome) return homeFeed(savedHome,{skipExtras:true});
      return loadHome(box);
    }
    return loadList(box, "/downloaded", items => {
      box.dataset.loaded = "1";
      renderBrowse(items, {empty:"暂无已下载短剧"});
    });
  }

  function tabButtons(box, options, current, choose) {
    box.innerHTML = "";
    box.hidden = !options.length;
    options.forEach(([key, text]) => {
      const b = document.createElement("button");
      b.textContent = text;
      b.setAttribute("aria-pressed", String(key === current));
      b.onclick = () => { if (key !== current) choose(key); };
      box.appendChild(b);
    });
  }
  function pageButtons(box, page, pages, choose) {
    const total = Math.max(1, Number(pages) || 1);
    box.hidden = total <= 1;
    box.innerHTML = "";
    if (box.hidden) return;
    function button(n, label) {
      const b = document.createElement("button");
      b.textContent = label || String(n);
      b.disabled = n < 1 || n > total;
      b.setAttribute("aria-current", n === page ? "page" : "false");
      if (label) b.setAttribute("aria-label", n < page ? "上一页" : "下一页");
      b.onclick = () => { if (n !== page) choose(n); };
      box.appendChild(b);
    }
    button(page - 1,"‹");
    let last = 0;
    for (const n of new Set([1,...[page-1,page,page+1].filter(n => n>0 && n<=total),total])) {
      if (n > last + 1) {
        const dots = document.createElement("span");
        dots.textContent = "…";
        box.appendChild(dots);
      }
      button(n);
      last = n;
    }
    button(page + 1,"›");
  }

  function renderCatalog(items, box, kind = "video") {
    box.className = kind === "image" ? "blog-list" : "grid catalog-grid";
    box.innerHTML = "";
    if (!items?.length) return renderEmpty(box, "没有内容");
    for (const item of items) {
      box.appendChild(kind === "image" ? postCard(item) : catalogCard(item));
    }
  }

  function loadSearch(page = 1, type = "search", sort = "", keyword = $("#search-input").value.trim()) {
    visit("search","query",page,type,sort,keyword);
    switchBrowse("query");
    $("#quick-search span").textContent = keyword || "搜索短剧、漫剧";
    $("#browse-title").textContent = keyword ? "搜索“" + keyword + "”" : "搜索结果";
    $("#disk-btn").textContent = "已下载";
    const box = $("#search-results");
    state.query = renderedQuery = [page, type, sort, keyword];
    if (!keyword) {
      state.listRequest++;
      renderEmpty(box, "输入关键词开始搜索");
      toast("请先输入搜索关键词");
      return;
    }
    if (!restoring) {
      try { localStorage.setItem(historyKey, JSON.stringify([keyword,...readSearchHistory().filter(q => q !== keyword)].slice(0,12))); } catch {}
    }
    const tabs = $("#search-tabs");
    tabButtons(tabs, [["search","视频"],["post","帖子"]], type, t => loadSearch(1,t,"",keyword));
    const sorts = document.createElement("div");
    tabButtons(sorts, [["","综合"],["new","最新"],["hot","最热"]], sort, s => loadSearch(1,type,s,keyword));
    tabs.appendChild(sorts);
    const path = (type === "post" ? "/catalog?key=post&" : "/search?") + "q=" + encodeURIComponent(keyword) +
      "&page=" + page + (sort ? "&view=" + sort : "");
    return loadList(box, path, data => {
      box.dataset.loaded = "1";
      renderCatalog(data.items, box, type === "post" ? "image" : "video");
      if (!data.items.length) renderEmpty(box, "没有搜索结果");
      pageButtons($("#search-pages"), page, data.pagination?.pages, n => loadSearch(n,type,sort,keyword));
    });
  }

  function loadRank() {
    const type = state.rankType || "hot";
    const options = [["hot","热播榜"],["recommend","推荐榜"],["potential","潜力榜"]];
    $("#rank-title").textContent = options.find(([t]) => t === type)[1];
    $("#rank-note").textContent = ({hot:"按站内播放热度排序",recommend:"编辑精选推荐",potential:"近期人气上升"})[type] + "·每日更新·TOP20";
    tabButtons($("#rank-tabs"),options,type,ranking);
    const box = $("#rank-results");
    return loadList(box, "/catalog?key=rank&view=" + type, ({items}) => {
      box.innerHTML = "";
      if (!items.length) return renderEmpty(box,"暂无排名");
      items.forEach((item,i) => {
        const card = document.createElement("button");
        card.className = "rank-row";
        const number = item.rank || i + 1;
        card.innerHTML = '<div class="rank-art">' + coverHtml(item.cover,item.title) + '<span>' + esc(episodeText(item)) +
          '</span><b>' + (number <= 3 ? "<small>TOP</small>" : "") + esc(String(number).padStart(2,"0")) +
          '</b></div><div class="rank-info"><strong>' + esc(item.title) + '</strong><div>' +
          '<span>' + esc(tagsOf(item).join(" · ")) + '</span>' + (item.score ? '<em>★ ' + esc(item.score) + '分</em>' : '') +
          '</div><p>' + esc(item.desc) + '</p></div><div class="rank-heat">' +
          (item.heat_label || item.heat ? esc(item.heat_label || item.heat) + '<small>' + (type === "hot" ? "实时热度" : "热度") + '</small>' : '') + '</div>';
        attachCoverFallback(card);
        card.onclick = () => openDetail(item.id,true);
        box.appendChild(card);
      });
    });
  }

  const channelInfo = {
    original:["黄果原创",[["","全部原创"],["manju","原创漫剧"],["duanju","原创短剧"]]],
    duanju:["AI短剧"],
    manju:["AI漫剧"],
    chigua:["博客",[["","全部"],["gossip","黑料吃瓜"],["reviews","短剧剧评"]]],
    recommend:["精选推荐",[]],
    newest:["最近上新",[]],
    tag:["",[]]
  };
  function loadModule(saved) {
    const key = state.channel || "duanju";
    const page = state.modulePage;
    const view = state.channelView;
    const [title,options = [["latest","最新更新"],["hot","当前热播"],["random","精选推荐"]]] = channelInfo[key];
    $("#channel-name").textContent = key === "tag" ? state.tagName : title;
    $("#module-pages").hidden = true;
    tabButtons($("#channel-tabs"),options,view,v => channel(key,v));
    const box = $("#module-results");
    const path = "/catalog?key=" + key + "&page=" + page + (view ? "&view=" + view : "") +
      (key === "tag" ? "&slug=" + encodeURIComponent(state.tagSlug) : "");
    state.randomList = null;
    function render(data) {
      if (view === "random") state.randomList = data;
      renderCatalog(data.items,box,key === "chigua" ? "image" : "video");
      pageButtons($("#module-pages"), page, data.pagination?.pages, n =>
        channel(key,view,n,key === "tag" ? {tagSlug:state.tagSlug,tagName:state.tagName} : {}));
    }
    if (saved) return render(saved);
    return loadList(box, path, render);
  }

  function loadRecent() {
    const box = $("#recent-results");
    const limit = state.recentLimit = $("#recent-limit").value;
    return loadList(box, "/recent?limit=" + encodeURIComponent(limit), (items) => {
      const videos = items.filter((x) => x.type !== "image");
      const posts = items.filter((x) => x.type === "image");
      box.innerHTML = "";
      if (videos.length) {
        const h = document.createElement("div");
        h.className = "group-title";
        h.style.textAlign = "left";
        h.style.gridColumn = "1 / -1";
        h.textContent = "视频更新";
        box.appendChild(h);
        const sub = document.createElement("div");
        sub.className = "grid";
        sub.style.gridColumn = "1 / -1";
        renderVideos(videos, sub);
        box.appendChild(sub);
      }
      if (posts.length) {
        const h = document.createElement("div");
        h.className = "group-title";
        h.style.textAlign = "left";
        h.style.gridColumn = "1 / -1";
        h.textContent = "吃瓜更新";
        box.appendChild(h);
        const sub = document.createElement("div");
        sub.className = "grid";
        sub.style.gridColumn = "1 / -1";
        renderPosts(posts, sub);
        box.appendChild(sub);
      }
      if (!videos.length && !posts.length) renderEmpty(box, "没有内容");
    });
  }

  function topicCard(t) {
        const card = document.createElement("button");
        card.className = "card topic-card";
        card.innerHTML =
          coverHtml(t.cover, t.title) +
          '<div class="body">' +
            '<div class="title">' + esc(t.title) + "</div>" +
            '<div class="meta"><span>' + esc(t.count ?? "?") + "部剧集</span></div>" +
            '<div class="desc">' + esc(t.desc || "") + "</div>" +
          "</div>";
        attachCoverFallback(card);
        card.addEventListener("click", () => setTab("topics", {slug:t.slug,title:t.title}));
    return card;
  }

  function loadTopics(page = 1) {
    const box = $("#topics-results");
    box.className = "grid topic-grid";
    $("#topic-title").textContent = "AI成人短剧专题";
    $("#topic-summary").hidden = false;
    $("#topic-pages").hidden = true;
    state.topicSlug = "";
    state.topicPage = page;
    return loadList(box, "/topics" + (page > 1 ? "?page=" + page : ""), items => {
      box.innerHTML = "";
      items.forEach(t => box.appendChild(topicCard(t)));
      if (!items.length) renderEmpty(box, "没有专题");
      pageButtons($("#topic-pages"),page,items.pagination?.pages,n => setTab("topics",{page:n}));
    });
  }

  function loadTopic(slug, title, page = 1) {
    const box = $("#topics-results");
    state.topicSlug = slug;
    state.topicTitle = title;
    state.topicPage = page;
    $("#topic-title").textContent = title;
    $("#topic-summary").hidden = true;
    $("#topic-pages").hidden = true;
    return loadList(box, "/topic?slug=" + encodeURIComponent(slug) + "&page=" + page, items => {
      renderCatalog(items, box);
      pageButtons($("#topic-pages"),page,items.pagination?.pages,n => setTab("topics",{slug,title,page:n}));
    });
  }

  function loadLibrary() {
    const box = $("#lib-results");
    state.libraryQuery = [$("#lib-input").value,$("#lib-module").value,$("#lib-score").value];
    const q = encodeURIComponent($("#lib-input").value.trim());
    const module = encodeURIComponent($("#lib-module").value);
    const score = encodeURIComponent($("#lib-score").value || "0");
    const path = "/library?q=" + q + "&module=" + module + "&min_score=" + score + "&limit=100";
    return loadList(box, path, (data) => {
      const st = data.stats || {};
      $("#lib-stats").innerHTML =
        '<div class="stat"><b>' + esc(st.series_count || 0) + "</b>短剧</div>" +
        '<div class="stat"><b>' + esc(st.archives_count || 0) + "</b>吃瓜</div>" +
        '<div class="stat"><b>' + esc(st.max_series_id || 0) + "</b>最大短剧ID</div>" +
        '<div class="stat">上次同步<span>' + esc(st.last_sync_at || "尚未同步") + "</span></div>";
      renderVideos(data.items, box, { empty: st.series_count ? "没有匹配的内容，试试其他关键词或筛选条件" : "本地库为空，请先同步" });
    });
  }

  async function startSync(incremental, withDetail) {
    try {
      await api("/sync", {
        method: "POST",
        body: {
          incremental: !!incremental,
          with_detail: !!withDetail,
          detail_limit: withDetail ? 100 : 0,
        },
      });
      toast("已加入同步任务");
      setTab("jobs");
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function loadJobs(poll = false) {
    if (poll && state.jobsLoading) return;
    const request = ++state.jobsRequest;
    state.jobsLoading = true;
    try {
      const jobs = await api("/jobs");
      if (request !== state.jobsRequest) return;
      if (!poll || JSON.stringify(state.jobs) !== JSON.stringify(jobs)) {
        state.jobs = jobs;
        renderJobs();
      }
      for (const id of state.openLogs) {
        if (!jobs.some((job) => job.id === id)) {
          forgetLog(id);
        } else if (!poll || (!state.finalLogs.has(id) && !state.logRequests.has(id))) {
          loadJobLog(id);
        }
      }
      return true;
    } catch (e) {
      if (request !== state.jobsRequest) return;
      if (!state.jobs.length) renderEmpty($("#jobs-list"), e.message);
      else if (!poll) toast(e.message, true);
      return false;
    } finally {
      if (request === state.jobsRequest) state.jobsLoading = false;
    }
  }

  const finishedJob = job => ["done", "partial", "error", "cancelled", "interrupted"].includes(job.status);
  const jobFilters = {
    all: () => true,
    active: job => !finishedJob(job),
    done: job => job.status === "done",
    incomplete: job => finishedJob(job) && job.status !== "done"
  };
  function visibleJobs() {
    return state.jobs.filter(jobFilters[state.jobFilter]);
  }

  function askRemove(job) {
    if (state.removing || state.pendingActions.size) return;
    const ids = job ? [job.id] : visibleJobs().filter(finishedJob).map(j => j.id);
    if (!ids.length) return;
    const dialog = $("#history-dialog");
    $("#history-title").textContent = job ? "删除「" + job.title + "」的记录？" : "清空 " + ids.length + " 条已结束的任务记录？";
    $("#history-confirm").textContent = job ? "确认删除" : "确认清空";
    dialog.returnValue = "";
    dialog.onclose = async () => {
      if (dialog.returnValue !== "remove") return;
      state.removing = true;
      renderJobs();
      try {
        const result = await api("/jobs/remove", {method: "POST", body: {ids}});
        const removed = new Set(result.removed);
        state.jobs = state.jobs.filter(j => !removed.has(j.id));
        for (const id of removed) forgetLog(id);
        toast("已删除 " + removed.size + " 条记录" + (result.log_errors ? "，部分日志清理失败" : ""), !!result.log_errors);
      } catch (err) {
        toast(err.message, true);
      } finally {
        state.removing = false;
        renderJobs();
        loadJobs();
      }
    };
    dialog.showModal();
  }

  function forgetLog(id) {
    state.openLogs.delete(id);
    state.logRequests.delete(id);
    state.finalLogs.delete(id);
    delete state.jobLogs[id];
    delete state.logScroll[id];
  }

  function renderJobs() {
    const box = $("#jobs-list");
    const visible = visibleJobs();
    const clear = $("#clear-history");
    clear.textContent = state.jobFilter === "all" ? "清空记录" : "清空当前";
    clear.disabled = !!state.removing || !!state.pendingActions.size || !visible.some(finishedJob);
    const counts = { all: state.jobs.length, active: 0, done: 0, incomplete: 0 };
    for (const job of state.jobs) {
      if (!finishedJob(job)) counts.active++;
      else if (job.status === "done") counts.done++;
      else counts.incomplete++;
    }
    for (const key of Object.keys(jobFilters)) {
      $("#count-" + key).textContent = counts[key];
      $("#jobs-" + key).setAttribute("aria-pressed", String(key === state.jobFilter));
    }
    updateJobBadge(state.jobs);
    if (state.tab !== "jobs") return;
    $$(".job-log-panel", box).forEach((panel) => {
      state.logScroll[panel.dataset.jobId] = panel.scrollTop;
    });
    box.innerHTML = "";
    if (!visible.length) renderEmpty(box, state.jobs.length ? "当前筛选下没有任务" : "还没有任务");
    visible.forEach((job) => box.appendChild(renderJob(job)));
    $$(".job-log-panel", box).forEach((panel) => {
      panel.scrollTop = state.logScroll[panel.dataset.jobId] || 0;
    });
  }

  async function loadJobLog(id) {
    const request = {};
    state.logRequests.set(id, request);
    let logs;
    try {
      const data = await api("/jobs/" + encodeURIComponent(id));
      if (state.logRequests.get(id) !== request) return;
      if (["done", "partial", "cancelled", "error", "interrupted"].includes(data.status)) {
        state.finalLogs.add(id);
      }
      logs = data.logs || [];
    } catch (e) {
      logs = state.jobLogs[id] || ["日志加载失败: " + e.message];
    }
    if (state.logRequests.get(id) !== request) return;
    state.logRequests.delete(id);
    state.jobLogs[id] = logs;
    const panel = $$(".job-log-panel", $("#jobs-list")).find((el) => el.dataset.jobId === String(id));
    if (panel) {
      const top = panel.scrollTop;
      $("pre", panel).textContent = logs.length ? logs.join("\n") : "暂无日志";
      panel.scrollTop = top;
    }
  }

  function renderJob(job) {
    const el = document.createElement("div");
    el.className = "job";
    el.dataset.status = job.status;
    const total = job.progress && job.progress.total ? job.progress.total : 0;
    const done = job.progress && job.progress.done ? job.progress.done : 0;
    const pct = total > 0 ? Math.min(100, Math.round(done * 100 / total)) : (job.status === "done" ? 100 : 0);
    const created = job.created_at ? new Date(job.created_at * 1000).toLocaleString("zh-CN", {
      month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false
    }) : "";
    const statusText = {
      queued: "排队中", running: job.kind === "sync" ? "同步中" : "下载中", done: "已完成", error: "失败", cancelled: "已取消",
      partial: "部分完成", interrupted: "已中断", cancelling: "正在取消",
    }[job.status] || job.status;
    const isOpen = state.openLogs.has(job.id);
    const logs = state.jobLogs[job.id] || [];
    const logText = logs.length ? logs.join("\n") : "暂无日志";

    el.innerHTML =
      '<div class="job-head">' +
        '<div class="job-title-wrap">' +
          '<div class="job-title">' + esc(job.title) + "</div>" +
          '<div class="job-status ' + esc(job.status) + '">' + esc(statusText) + "</div>" +
          (created ? '<time class="job-time">' + esc(created) + '</time>' : '') +
          (job.error ? '<div class="job-error">' + esc(job.error) + "</div>" : "") +
        "</div>" +
        '<div class="job-actions"></div>' +
      "</div>" +
      '<div class="progress"><i style="width:' + pct + '%"></i></div>' +
      '<div class="job-meta"><span>' + (job.progress && job.progress.text ? esc(job.progress.text) : "") +
        "</span><span>" + (total ? done + "/" + total + " · " + pct + "%" : done ? "已处理 " + done : "") + "</span></div>" +
      '<div class="job-tools"><button class="log-toggle" aria-expanded="' + isOpen + '">' + (isOpen ? "收起日志" : "查看日志") + "</button>" +
      (finishedJob(job) ? '<button class="remove-job">删除记录</button>' : "") + "</div>" +
      (isOpen ? '<div class="job-log-panel" data-job-id="' + esc(job.id) + '"><pre>' +
        esc(logText) + "</pre></div>" : "");

    const actions = el.querySelector(".job-actions");
    function addAction(action, label) {
      const btn = document.createElement("button");
      btn.className = "ghost";
      btn.textContent = label;
      btn.disabled = state.pendingActions.has(job.id) || !!state.removing;
      btn.addEventListener("click", async () => {
        if (state.pendingActions.has(job.id)) return;
        state.pendingActions.add(job.id);
        renderJobs();
        try {
          const snapshot = await api("/jobs/" + encodeURIComponent(job.id) + "/" + action, { method: "POST", body: {} });
          if (action === "retry") {
            if (state.jobFilter === "incomplete") state.jobFilter = "active";
            state.jobs = [snapshot, ...state.jobs.filter((j) => j.id !== snapshot.id)];
            toast("已加入重试任务");
          } else {
            if (snapshot && snapshot.id === job.id) {
              state.jobs = state.jobs.map((j) => j.id === job.id ? snapshot : j);
            }
            toast("已请求取消");
          }
          loadJobs();
        } catch (e) {
          toast(e.message, true);
        } finally {
          state.pendingActions.delete(job.id);
          renderJobs();
        }
      });
      actions.appendChild(btn);
    }
    if (job.status === "running" || job.status === "queued") addAction("cancel", "取消");
    if (job.can_retry === true) addAction("retry", "重试");

    if (finishedJob(job)) {
      const remove = el.querySelector(".remove-job");
      remove.disabled = !!state.removing || !!state.pendingActions.size;
      remove.addEventListener("click", () => askRemove(job));
    }
    const logBtn = el.querySelector(".log-toggle");
    logBtn.addEventListener("click", () => {
      if (state.openLogs.has(job.id)) {
        state.openLogs.delete(job.id);
        state.finalLogs.delete(job.id);
        delete state.jobLogs[job.id];
        delete state.logScroll[job.id];
        state.logRequests.delete(job.id);
      } else {
        state.openLogs.add(job.id);
        loadJobLog(job.id);
      }
      renderJobs();
    });
    return el;
  }

  function playerMarkup(m) {
    return `
            <div class="screen-wrap" id="stage">
              <div id="art-host"></div>
              <video id="screen" playsinline webkit-playsinline="true" preload="metadata" poster="${esc(posterUrl(m))}"></video>
              <div id="play-hint">${posterUrl(m) ? '<img class="hint-cover" alt="" src="' + esc(posterUrl(m)) + '">' : fallbackArt(m.title)}<span id="play-message" role="status"></span></div>
              <button id="play-start" type="button" aria-label="播放"><svg viewBox="0 0 24 24"><use href="#i-play"/></svg></button>
              <button id="wide-back" type="button" aria-label="退出全屏"><svg viewBox="0 0 24 24"><path d="M15 4 7 12l8 8"/></svg></button>
              <button id="wide-rotate" type="button" aria-controls="rotation-panel" aria-expanded="false">
                <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="4" width="10" height="16" rx="2" transform="rotate(-35 12 12)"/><path d="M14 2a9 9 0 0 1 8 8m0-4v4h-4M10 22a9 9 0 0 1-8-8m0 4v-4h4"/></svg>旋转
              </button>
              <div id="rotation-panel" hidden>
                <div role="group" aria-label="播放方向">
                  <button type="button" data-mode="auto">自动感应</button>
                  <button type="button" data-mode="system">跟随窗口</button>
                  <button type="button" data-mode="left">向左横屏</button>
                  <button type="button" data-mode="right">向右横屏</button>
                  <span role="status"></span>
                </div>
              </div>
              <span id="gesture-note" hidden></span>
              <span id="boost-hint" role="status">
                <svg viewBox="0 0 20 12" fill="currentColor" aria-hidden="true">
                  <defs><path id="boost-triangle" d="M1 2.1Q1 .2 2.6 1.2L9 5.1Q10.4 6 9 6.9L2.6 10.8Q1 11.8 1 9.9Z"/></defs>
                  <use href="#boost-triangle"/>
                  <use href="#boost-triangle" x="10"/>
                </svg>
                <span id="boost-rate"></span>
                <span id="boost-action"></span>
              </span>
              <div id="film-heading"><b>${esc(m.title || "视频")}</b><span id="wide-ep"></span></div>
              <button id="art-lock" type="button" aria-label="锁定控件" aria-pressed="false">
                <svg viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="11" rx="3"/><path d="M12 14v3M8 10V7a4 4 0 0 1 8 0" /><path class="latch" d="M16 7v3"/></svg>
              </button>
              <div id="art-drawer" hidden><section role="group" aria-label="播放选项">
                <header><strong></strong><button type="button" aria-label="关闭选项"><svg viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18"/></svg></button></header>
                <div class="drawer-options"></div>
              </section></div>
              <div hidden>
                <input type="range" min="0" max="1" step="0.1" value="0" id="inline-seek" aria-label="播放进度">
                <button type="button" id="play-rate" aria-label="播放倍速" value="1">倍速</button>
                <button type="button" id="art-fit" aria-label="切换画面比例">适应</button>
                <button type="button" id="art-episodes">选集</button>
                <button id="inline-full" type="button" aria-label="全屏"><svg viewBox="0 0 24 24"><path class="expand" d="M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6"/><path class="shrink" d="M4 10h6V4m4 0v6h6m0 4h-6v6m-4 0v-6H4"/></svg></button>
              </div>
            </div>`;
  }

  function bindReels() {
    const view = $("#reel-view");
    $("#reel-refresh").onclick = () => state.tab === "reels" ? $("#refresh-status").click() : setTab("reels");
    $("#reel-rank").onclick = () => ranking("hot");
    let queue = [], index = -1, page = 1, muted = true;
    let generation = 0, dispose, start, wheelUntil = 0;

    function stop() {
      generation++;
      start = null;
      dispose?.();
      dispose = null;
      view.innerHTML = "";
    }
    async function batch(request) {
      let data;
      for (const mode of ["random", "hot"]) {
        try {
          data = await api("/catalog?key=duanju&page=" + page + "&view=" + mode);
          if (request !== generation) return;
          if (data.items?.length) break;
        } catch (error) {
          if (request !== generation) return;
          if (mode === "hot" || [401,403].includes(error.status)) throw error;
        }
      }
      const ids = [...new Set((data.items || []).map(item => Number(item.id))
        .filter(id => Number.isSafeInteger(id) && id > 0))];
      if (!ids.length) throw Error("暂无可播放的短剧");
      page = page < data.pagination?.pages ? page + 1 : 1;
      const recent = new Set(queue.slice(-40));
      let fresh = ids.filter(id => !recent.has(id));
      if (!fresh.length) fresh = ids.filter(id => id !== queue[index]);
      if (!fresh.length) fresh = ids;
      for (let i = fresh.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [fresh[i],fresh[j]] = [fresh[j],fresh[i]];
      }
      queue.push(...fresh);
    }
    function open() {
      queue = [];
      index = -1;
      page = 1;
      muted = true;
      return show(0);
    }
    function swipe(step) {
      if (index + step >= 0) return show(index + step);
    }
    function position() {
      const video = $("#screen");
      const desc = $("#reel-desc");
      return {queue:queue.slice(),index,page,muted,
        expanded:desc?.getAttribute("aria-expanded") === "true",descTop:desc?.scrollTop,
        time:video?.currentTime || 0, paused:!!video?.paused && Number.isFinite(video.duration)};
    }
    function restore(saved) {
      ({index,page,muted} = saved);
      queue = saved.queue.slice();
      return show(Math.max(0,index),saved);
    }
    async function show(target, saved) {
      stop();
      const request = generation;
      renderLoading(view);
      try {
        if (target >= queue.length) await batch(request);
        if (request !== generation) return;
        index = target;
        if (index > 100) {
          queue.splice(0, index - 100);
          index = 100;
        }
        const id = queue[index];
        const item = await api("/detail?id=" + id);
        if (await globalThis.hgPlayerReady === false) throw Error("播放器加载失败，请重新打开应用");
        if (request !== generation) return;
        render(item,saved);
        return true;
      } catch (error) {
        if (request !== generation) return;
        view.innerHTML = '<div class="empty" role="alert">' + esc(error.message) +
          '<div><button id="reel-retry">重新加载</button>' +
          (index >= 0 ? '<button id="reel-skip">下一部</button>' : '') + '</div></div>';
        const retryIndex = target >= queue.length ? queue.length : index;
        $("#reel-retry").onclick = () => show(retryIndex);
        if (index >= 0) $("#reel-skip").onclick = () => swipe(1);
        return false;
      }
    }

    function render(item, saved) {
      const total = item.total || item.episodes?.length;
      const facts = [item.author, ...tagsOf(item).slice(0,2)].filter(Boolean).join(" · ");
      view.innerHTML = `<canvas id="reel-light" width="16" height="16" aria-hidden="true"></canvas>
        <div class="reel-stage">${playerMarkup(item)}</div>
        <div class="reel-info">
          <button id="reel-expand"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5"/></svg>全屏观看</button>
          <h2>${esc(item.title)}</h2>
          <div class="reel-facts"><span>${esc(facts)}</span>
            ${item.personal?.resume?.ep ? '<small>看过</small>' : ''}
            ${item.score ? '<strong><svg class="icon" aria-hidden="true"><use href="#i-star"/></svg>' + esc(item.score) + '</strong>' : ''}
          </div>
          ${item.desc ? '<button id="reel-desc" aria-expanded="false"><span>' + esc(item.desc) + '</span><b>展开</b></button>' : ''}
        </div>
        <div class="reel-actions">
          <button id="reel-mute" aria-label="取消静音">
            <svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9h4l5-4v14l-5-4H3z" fill="currentColor"/>
              <path class="silent" d="m16 10 5 5m0-5-5 5"/><path class="audible" d="M16 9q3 3 0 6m3-9q6 6 0 12"/></svg><span>静音</span>
          </button>
          <button id="reel-collect"><svg class="icon" aria-hidden="true"><use href="#i-heart"/></svg><span></span></button>
          <button id="reel-detail"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v.5"/></svg>详情</button>
        </div>
        <div class="reel-footer">
          <button id="reel-watch"><svg class="icon" aria-hidden="true"><use href="#i-play"/></svg>观看完整作品${total ? '<span>共 ' + esc(total) + ' 集</span>' : ''}<svg class="icon" aria-hidden="true"><use href="#i-arrow"/></svg></button>
          <button id="reel-prev" aria-label="上一部"><svg class="icon"><use href="#i-arrow"/></svg></button>
          <button id="reel-next" aria-label="下一部"><svg class="icon"><use href="#i-arrow"/></svg></button>
          <input id="reel-progress" type="range" aria-label="预览进度" min="0" max="1" step="0.1" value="0" disabled>
        </div>`;
      $("#reel-prev").disabled = index === 0;
      $("#reel-prev").onclick = () => swipe(-1);
      $("#reel-next").onclick = () => swipe(1);
      $("#reel-expand").onclick = () => $("#inline-full").click();
      $("#reel-detail").onclick = () => openDetail(item.id,false,false,false,null,{muted});
      $("#reel-watch").onclick = () => {
        const start = {ep:item.episodes?.[0] || 1, time:$("#screen").currentTime};
        openDetail(item.id,true,false,false,null,{muted,start});
      };
      const desc = $("#reel-desc");
      if (desc) desc.onclick = () => {
        const expanded = desc.getAttribute("aria-expanded") !== "true";
        desc.setAttribute("aria-expanded",String(expanded));
        $("b",desc).textContent = expanded ? "收起" : "展开";
      };
      const collect = $("#reel-collect");
      let collected = !!item.personal?.collect;
      function paintCollect() {
        collect.setAttribute("aria-pressed",String(collected));
        $("span",collect).textContent = collected ? "已收藏" : "收藏";
      }
      paintCollect();
      collect.onclick = async () => {
        collect.disabled = true;
        try {
          await setReaction("collect",recordInfo(item,"video"),1,!collected);
          collected = !collected;
          paintCollect();
        } catch (e) { toast(e.message,true); }
        finally { collect.disabled = false; }
      };
      if (desc && saved?.expanded) {
        desc.onclick();
        desc.scrollTop = saved.descTop;
      }
      const resume = saved && {time:saved.time,paused:saved.paused};
      dispose = mountPlayer(item,api,API,true,null,null,null,{muted,restore:resume,preview:{swipe,bind:bindPreview}});
    }

    function bindPreview(video) {
      const button = $("#reel-mute"), progress = $("#reel-progress");
      // A tiny, infrequently sampled frame fills the letterbox without a second decoder.
      const light = $("#reel-light").getContext?.("2d");
      let lastFrame = -Infinity;
      function sound() {
        muted = video.muted;
        button.setAttribute("aria-pressed",String(muted));
        button.setAttribute("aria-label",muted ? "取消静音" : "静音");
        $("span",button).textContent = muted ? "静音" : "有声";
      }
      sound();
      button.onclick = () => {
        if (video.muted && !video.volume) video.volume = 1;
        video.muted = !video.muted;
        sound();
      };
      video.addEventListener("volumechange",sound);
      function updateProgress() {
        if (!Number.isFinite(video.duration) || video.duration <= 0) return;
        progress.disabled = false;
        progress.max = video.duration;
        progress.value = video.currentTime;
        progress.style.setProperty("--played",100 * video.currentTime / video.duration + "%");
        const canDraw = video.videoWidth > 1 && (video.canvas || video.readyState >= 2);
        if (light && canDraw && Math.abs(video.currentTime - lastFrame) >= 5) {
          lastFrame = video.currentTime;
          light.drawImage(video.canvas || video,0,0,16,16);
        }
      }
      video.addEventListener("timeupdate",updateProgress);
      progress.oninput = () => { video.currentTime = Number(progress.value); };
      return () => {
        video.removeEventListener("timeupdate",updateProgress);
        video.removeEventListener("volumechange",sound);
      };
    }

    view.addEventListener("pointerdown", e => {
      start = null;
      if (!e.isPrimary || e.button !== 0 || e.target.closest("button,input,#inline-bar,#art-drawer") || document.fullscreenElement) return;
      start = e;
      view.setPointerCapture(e.pointerId);
    });
    view.addEventListener("pointerup", e => {
      if (start?.pointerId !== e.pointerId) return;
      const dx = e.clientX - start.clientX, dy = e.clientY - start.clientY;
      start = null;
      if (Math.abs(dy) > Math.max(48,Math.abs(dx))) swipe(-Math.sign(dy));
    });
    view.addEventListener("pointercancel", () => { start = null; });
    view.addEventListener("wheel", e => {
      if (e.ctrlKey || !e.deltaY || e.target.closest('#art-drawer,#reel-desc[aria-expanded="true"]') || document.fullscreenElement) return;
      e.preventDefault();
      if (Date.now() < wheelUntil || Math.abs(e.deltaY) < 4) return;
      wheelUntil = Date.now() + 650;
      swipe(Math.sign(e.deltaY));
    }, {passive:false});
    return {open,stop,position,restore};
  }

  function setReaction(key, record, ep, enabled) {
    const write = reactionWrite.then(() => personal(key, {...record,ep,enabled}));
    reactionWrite = write.catch(() => {});
    return write;
  }

  function bindReactions(item, record) {
    const bar = $("#reactions");
    if (!bar) return;
    const likes = new Set(item.personal?.episodes || []);
    let ep = 1, collected = !!item.personal?.collect, busy = false;
    const like = document.createElement("button"), collect = document.createElement("button");
    like.dataset.reaction = "like";
    collect.dataset.reaction = "collect";
    bar.appendChild(like);
    bar.appendChild(collect);
    if (isAdmin && record.type === "video") {
      const download = document.createElement("button");
      download.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-down"/></svg>下载';
      download.setAttribute("aria-label","下载到 NAS");
      download.onclick = () => {
        $(".watch-download").open = true;
        $(".watch-download summary").focus({preventScroll:true});
        $(".watch-download").scrollIntoView({block:"center"});
      };
      bar.appendChild(download);
    }
    function paint() {
      const liked = likes.has(ep);
      like.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-heart"/></svg>' + (liked ? "已喜欢" : "喜欢");
      collect.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-star"/></svg>' + (collected ? "已收藏" : "收藏");
      like.setAttribute("aria-pressed", String(liked));
      collect.setAttribute("aria-pressed", String(collected));
      like.title = (liked ? "取消喜欢" : "喜欢") + (record.type === "video" ? "第 " + ep + " 集" : "");
      collect.title = (collected ? "取消收藏" : "收藏") + (record.type === "video" ? "整部剧" : "图文");
      like.setAttribute("aria-label",like.title);
      collect.setAttribute("aria-label",collect.title);
      like.disabled = collect.disabled = busy;
    }
    async function toggle(key) {
      if (busy) return;
      const episode = ep, enabled = key === "like" ? !likes.has(ep) : !collected;
      busy = true; paint();
      try {
        await setReaction(key,record,episode,enabled);
        if (key === "collect") collected = enabled;
        else if (enabled) likes.add(episode);
        else likes.delete(episode);
      } catch (e) { toast(e.message,true); }
      finally { busy = false; paint(); }
    }
    like.onclick = () => toggle("like");
    collect.onclick = () => toggle("collect");
    paint();
    return n => { ep = n; paint(); };
  }

  async function openDetail(id, autoplay=false, download=false, disk=false, startEpisode, options) {
    if (!isAdmin) { disk = false; download = false; }
    if (!restoring) startModal("detail",id,{autoplay,download,disk,startEpisode,muted:options?.muted});
    const iphone = typeof InlineMovie !== "undefined" && InlineMovie.enabled();
    if (iphone) InlineMovie.unlock();
    const request = ++state.modalRequest;
    showModal('<div class="loading">加载详情中…</div>');
    // Ask during the actual tap. WebKit can deny the first request after a slow fetch.
    const openingLock = iphone && autoplay && !options?.restore?.paused && globalThis.createPlaybackWakeLock?.();
    if (openingLock) {
      openingLock.prepare();
      disposePlayer = openingLock.release;
    }
    try {
      const m = await api("/detail?id=" + encodeURIComponent(id) + (disk ? "&disk=1" : ""));
      if (request !== state.modalRequest) return;
      if (await globalThis.hgPlayerReady === false) throw new Error("播放器加载失败，请重新打开应用");
      if (request !== state.modalRequest) return;
      const record = recordInfo(m, "video", disk);
      // Transfer the loading screen's lock to the player across showModal's reset.
      if (openingLock) disposePlayer = null;
      showModal(`
        <div class="watch-grid">
          <div class="watch-main">
            <div class="watch-title"><strong>${esc(m.title)}</strong><span id="playing-ep"></span></div>
            ${playerMarkup(m)}
            <button id="wake-retry" hidden>屏幕常亮未开启，点此重试</button>
            <div id="reactions" role="group" aria-label="播放页操作">
              <button id="back-list" aria-label="返回上一页" title="返回上一页"><svg class="icon" aria-hidden="true"><use href="#i-back"/></svg>返回</button>
            </div>
            <div class="watch-tools">
              <label class="quality"><span id="source"></span><svg viewBox="0 0 16 16"><path d="m4 6 4 4 4-4"/></svg>
                <select id="play-line" aria-label="播放来源" title="播放来源">
                  <option value="auto">自动 · 本地优先</option><option id="local-line" value="local">本地 MP4</option>
                  <option value="main">在线主线</option><option value="hevc">在线 HEVC</option>
                </select>
              </label>
              <label class="next-switch"><input type="checkbox" id="auto-next" checked>连播</label>
              <button id="prev-ep">上一集</button>
              <button id="next-ep">下一集<svg viewBox="0 0 24 24"><path fill="currentColor" d="M5 5v14l11-7zM17 5h2v14h-2z"/></svg></button>
            </div>
          </div>
          <aside class="episode-pane">
            <div class="episode-heading"><b>选集</b><small>${disk ? "仅显示本地剧集" : m.total ? "共 " + esc(m.total) + " 集" : ""}</small></div>
            <div id="episodes"></div>
            <small class="episode-note">${m.local?.length ? '<i></i> 已下载 ' + m.local.length + ' 集' : '点击集数播放'}</small>
          </aside>
        </div>
        <div class="watch-info">
          <div class="watch-facts"><b>剧情简介</b>
            ${m.score ? '<span>★ ' + esc(m.score) + '</span>' : ''}
            ${tagsOf(m).map(tag => '<em>' + esc(tag) + '</em>').join('')}
          </div>
          ${m.desc ? '<p>' + esc(m.desc) + '</p>' : ''}
          <small>${esc(["ID " + m.id, m.author, m.created_at].filter(Boolean).join(" · "))}</small>
        </div>
        <details class="watch-download" ${download ? "open" : ""}><summary>下载到 NAS</summary>
          <div class="row"><input id="dl-eps" aria-label="下载集数" type="text" value="all" placeholder="all / 1-5 / 1,3,5">
          <label><input id="dl-cover" type="checkbox" checked> 封面</label>
          <button id="dl-start" class="primary">开始下载</button><button id="dl-cancel" class="ghost">收起</button></div>
          <small>支持 all、1-5、1,3,5，自动跳过已下载集数。</small>
        </details>`);
      $(".modal-card").classList.add("theater");
      $(".modal-card").setAttribute("aria-modal","false");
      $(".app-shell").inert = false;
      $(".content").inert = true;
      $("#back-list").addEventListener("click",navigation.back);
      $(".modal-card").scrollTop = 0;
      disposePlayer = mountPlayer(m, api, API, autoplay, bindReactions(m, record), startEpisode, rememberView(record),
        openingLock ? {...options, wake:openingLock} : options);
      if (!isAdmin) {
        $("#local-line").hidden = true;
        $("#play-line").options[0].textContent = "自动选择在线线路";
      }
      if (download && !options?.restore) $("#dl-eps").focus({preventScroll:true});
      $("#dl-cancel").addEventListener("click", () => {
        $(".watch-download").open = false;
        $("#reactions button:last-child").focus({preventScroll:true});
        $(".modal-card").scrollTop = 0;
      });
      $("#dl-start").addEventListener("click", async () => {
        const eps = $("#dl-eps").value.trim() || "all";
        const coverWanted = $("#dl-cover").checked;
        $("#dl-start").disabled = true;
        try {
          await api("/download", { method: "POST", body: { id: m.id, eps, cover: coverWanted, download: true } });
          if (request !== state.modalRequest) return;
          toast("已加入下载任务");
          setTab("jobs");
        } catch (e) {
          if (request !== state.modalRequest) return;
          $("#dl-start").disabled = false;
          toast(e.message, true);
        }
      });
    } catch (e) {
      if (openingLock) openingLock.release();
      if (request === state.modalRequest) showModal('<div class="empty">' + esc(e.message) + "</div>");
    }
  }

  async function openPost(id, saved) {
    if (!restoring) startModal("post",id);
    const request = ++state.modalRequest;
    showModal('<div class="loading">加载详情中…</div>');
    try {
      const m = await api("/post?id=" + encodeURIComponent(id));
      if (request !== state.modalRequest) return;
      const blocks = m.blocks?.length ? m.blocks : (m.images || []).map(url => ({type:"image", url}));
      const videos = blocks.filter(b => b.type === "video");
      if (videos.length && await globalThis.hgPlayerReady === false) throw new Error("播放器加载失败，请重新打开应用");
      if (request !== state.modalRequest) return;
      const count = (m.images || []).length;
      const info = [m.author, m.created_at, count && count + " 张图片", videos.length && videos.length + " 段视频"].filter(Boolean);
      const summary = m.desc && !blocks.some(b => b.text?.includes(m.desc));
      const body = blocks.map(block => {
        if (block.type === "text") return "<p>" + esc(block.text) + "</p>";
        if (block.type === "image") return '<img loading="lazy" decoding="async" src="' + esc(imgUrl(block.url)) + '" alt="文章配图">';
        if (block.type === "video" && Number.isInteger(block.index)) {
          return '<div class="post-video" data-index="' + block.index + '"><button class="post-play"><svg class="icon"><use href="#i-play"/></svg>播放视频' +
            (videos.length > 1 ? " " + (videos.indexOf(block)+1) : "") + '</button></div>';
        }
        return "";
      }).join("");
      showModal(`<article class="post-reader">
        <h2>${esc(m.title)}</h2>
        <div class="post-info">${esc(info.join(" · "))}</div>
        <div id="reactions" aria-label="图文互动"></div>
        ${summary ? "<p>" + esc(m.desc) + "</p>" : ""}
        ${body || (summary ? "" : "<p>暂无正文</p>")}
        <footer><button id="post-dl" class="primary" ${count || videos.length ? "" : "hidden"}>下载${count ? "图片" : ""}${count && videos.length ? "和" : ""}${videos.length ? "视频" : ""}</button>
        <button id="post-cancel" class="ghost">关闭</button></footer>
      </article>`);
      $(".modal-card").classList.add("reading");
      attachCoverFallback($(".post-reader"));
      const record = recordInfo(m, "post");
      const progress = rememberView(record);
      bindReactions(m, record);
      $(".modal-card").scrollTop = 0;
      let active;
      $$(".post-video").forEach(slot => {
        const button = slot.querySelector("button");
        button.onclick = () => {
          if (active) {
            resetPlayer();
            active.querySelector("#stage")?.remove();
            active.querySelector("button").hidden = false;
          }
          if (typeof InlineMovie !== "undefined" && InlineMovie.enabled()) InlineMovie.unlock();
          active = slot;
          button.hidden = true;
          slot.insertAdjacentHTML("beforeend", playerMarkup(m));
          disposePlayer = mountPlayer({...m, postIndex:Number(slot.dataset.index)}, api, API, true, null, null, progress,
            {restore:saved?.position,muted:saved?.position?.muted});
          saved = null;
        };
        if (saved?.postIndex != null && saved.postIndex === slot.dataset.index) button.onclick();
      });
      $("#post-cancel").addEventListener("click", navigation.back);
      $("#post-dl").addEventListener("click", async () => {
        $("#post-dl").disabled = true;
        try {
          await api("/download_post", { method: "POST", body: { id: m.id, cover: false } });
          if (request !== state.modalRequest) return;
          toast("已加入下载任务");
          setTab("jobs");
        } catch (e) {
          if (request !== state.modalRequest) return;
          $("#post-dl").disabled = false;
          toast(e.message, true);
        }
      });
    } catch (e) {
      if (request === state.modalRequest) showModal('<div class="empty">' + esc(e.message) + "</div>");
    }
  }

  let storageBusy = false, setupChecked = false;
  const outputField = () => $("#settings-form").elements.output_dir;
  function storageNote(text, kind = "") {
    const note = $("#storage-note");
    note.textContent = text;
    note.dataset.kind = kind;
  }
  function highlightRoot() {
    const path = outputField().value.trim();
    $$("#allowed-roots .root-chip").forEach((b,i) => {
      b.setAttribute("aria-pressed", String(path ? path === b.textContent : i === 0));
    });
  }
  function selectRoot(path) {
    outputField().value = path;
    state.dirtySettings.add("output_dir");
    highlightRoot();
    storageNote(path ? "已填入所选目录，点击「保存目录」后生效。" : "将使用默认共享目录，点击「保存目录」后生效。");
  }
  function renderAllowedRoots(roots) {
    const box = $("#allowed-roots");
    box.innerHTML = "";
    for (const root of (roots || []).filter(Boolean)) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "root-chip";
      b.textContent = root;
      b.title = "使用该目录";
      b.addEventListener("click", () => selectRoot(root));
      box.appendChild(b);
    }
    highlightRoot();
  }
  function showStorage(data, refreshing = false) {
    const roots = data.allowed_roots || [data.download_dir];
    const version = data.system_version ? "fnOS " + data.system_version + " · " : "";
    const count = roots.length + " 个目录";
    renderAllowedRoots(roots);
    $("#storage-pick").hidden = data.picker_supported === false;
    if (data.picker_supported === false) {
      storageNote(version + "应用内授权需要 fnOS 1.2.0401 及以上。请在「飞牛应用设置 → 可访问文件」中添加读写目录，重启飞牛黄果后选择。");
    } else if (data.access_mode === "unavailable") {
      storageNote(version + "暂时无法查询飞牛授权，已保留原设置。请稍后点「刷新授权」再选择其他目录。", "error");
    } else if (data.access_mode === "startup") {
      storageNote(version + "启动时可用 " + count + "。应用未收到实时查询凭据。若新授权的目录未列出，请重启飞牛黄果后再选。");
    } else if (refreshing) {
      storageNote(version + "已刷新授权，共 " + count + "。选择目录后点击「保存目录」。", "success");
    } else {
      storageNote(version + "选择有读写权限的目录，或使用默认共享目录。更换目录不会移动已有文件。");
    }
  }
  function selectedRoots(data, selected) {
    // Only suggest paths within a server-confirmed root. Save rechecks resolved paths and write access.
    return selected.filter(path => path.startsWith("/") && !path.split("/").some(p => p === "." || p === "..") &&
      data.allowed_roots.some(root => path === root || path.startsWith(root + "/")));
  }
  async function storageTask(action) {
    if (state.savingSettings || storageBusy) return;
    if (!state.settingsLoaded && action !== "later") return toast("请等设置加载完成后再操作",true);
    storageBusy = true;
    const buttons = $$("#storage-section button, #settings-form button[type=submit]");
    buttons.forEach(b => b.disabled = true);
    const input = outputField(), previous = input.value;
    try {
      if (action === "later") {
        await api("/storage/dismiss", {method:"POST", body:{}});
        $("#storage-welcome").hidden = $("#reel-setup").hidden = true;
        if (state.tab === "settings") setTab("search");
        return;
      }
      if (action === "save") {
        storageNote("正在检查目录和写入权限…");
        const data = await api("/settings", {method:"POST", body:{output_dir:previous.trim()}});
        renderAllowedRoots(data.allowed_roots);
        if (data.warnings?.length) return storageNote(data.warnings.join("；"),"error");
        $("#storage-welcome").hidden = true;
        if (input.value === previous) {
          state.dirtySettings.delete("output_dir");
          storageNote("已保存下载目录。" + (data.output_dir || ""), "success");
        } else storageNote("上次提交的目录已保存。当前输入还有未保存的修改。");
        if (state.browseMode === "disk") delete $("#search-results").dataset.loaded;
        loadStatus();
        return;
      }
      let selected;
      if (action === "pick") {
        if (!globalThis.FnAccess) await globalThis.hgAccessReady;
        if (!globalThis.FnAccess) throw new Error("授权组件暂不可用，请刷新页面后重试。");
        storageNote("请在飞牛的目录选择器中确认授权…");
        selected = await FnAccess.pick();
        if (!selected.length) return storageNote("已取消选择，当前目录未更改。");
      }
      storageNote("正在向飞牛确认可访问目录…");
      let data = await api("/storage");
      if (selected && data.access_mode === "live" && !selectedRoots(data, selected).length) {
        // The picker may return just before the gateway publishes the new grant.
        await new Promise(resolve => setTimeout(resolve, 600));
        data = await api("/storage");
      }
      showStorage(data, true);
      if (!selected || data.access_mode === "unavailable" || data.picker_supported === false) return;
      const matches = selectedRoots(data, selected);
      if (!matches.length) {
        const next = data.access_mode === "startup"
          ? "请重启飞牛黄果，再从列表中选择并保存。无需重启 NAS。"
          : "请稍后点「刷新授权」，再从列表中选择。";
        return storageNote("新授权暂未同步，原目录已保留。" + next, "error");
      }
      if (selected.length > 1 || input.value !== previous) return storageNote("请选择一个已授权的下载目录后保存。");
      selectRoot(matches[0]);
    } catch (e) { storageNote(e.message, "error"); }
    finally { storageBusy = false; buttons.forEach(b => b.disabled = false); }
  }
  function bindStorage() {
    for (const action of ["pick", "refresh", "save", "later"]) {
      $("#storage-" + action).addEventListener("click", () => storageTask(action));
    }
    $("#storage-default").addEventListener("click", () => selectRoot(""));
    outputField().addEventListener("input", () => {
      highlightRoot();
      storageNote("请使用默认共享目录或已授权目录下的路径，保存后生效。");
    });
    $("#fn-settings").addEventListener("click", async () => {
      const note = $("#fn-settings-note");
      note.hidden = true;
      if (!globalThis.FnAccess) await globalThis.hgAccessReady;
      try { await globalThis.FnAccess.settings(); }
      catch { note.hidden = false; note.textContent = "请在飞牛应用中心打开「飞牛黄果 → 应用设置」，进入「常规」或「可访问文件」。"; }
    });
  }

  async function loadSettings(manual = false) {
    if (state.savingSettings || storageBusy) {
      if (manual) toast("正在保存设置，请稍后刷新");
      return;
    }
    if (!manual && state.settingsLoaded && state.dirtySettings.size) return loadStatus();
    const request = ++state.settingsRequest;
    try {
      const s = await api("/settings");
      if (request !== state.settingsRequest) return;
      const form = $("#settings-form");
      const proxies = Array.isArray(s.proxies) && s.proxies.length
        ? s.proxies
        : (s.proxy ? [s.proxy] : []);
      s.proxies = proxies.join("\n");
      ["base", "output_dir", "ffmpeg", "workers", "retries", "timeout", "proxies"].forEach((k) => {
        if (!state.dirtySettings.has(k)) form.elements[k].value = s[k] == null ? "" : s[k];
      });
      state.settingsLoaded = true;
      updateRouteSelect();
      showStorage(s);
      if (!globalThis.FnAccess && globalThis.hgAccessReady) {
        globalThis.hgAccessReady.then(() => globalThis.FnAccess?.prepare?.());
      } else globalThis.FnAccess?.prepare?.();
    } catch (e) {
      if (request !== state.settingsRequest) return;
      toast(e.message, true);
      return;
    }
    return (await loadStatus()) || false;
  }

  async function saveSettings(ev) {
    ev.preventDefault();
    if (state.savingSettings || storageBusy) return;
    if (!state.settingsLoaded) return toast("请等设置加载完成后再保存", true);
    const form = $("#settings-form");
    const submitted = new Map();
    state.dirtySettings.forEach((key) => submitted.set(key, form.elements[key].value));
    const body = {};
    ["base", "output_dir", "ffmpeg"].forEach((k) => { body[k] = form.elements[k].value.trim(); });
    ["workers", "retries", "timeout"].forEach((k) => { body[k] = parseInt(form.elements[k].value || "0", 10); });
    const proxies = form.elements.proxies.value
      .split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    body.proxies = proxies;
    body.proxy = proxies[0] || "";
    state.settingsRequest++;
    state.savingSettings = true;
    try {
      const data = await api("/settings", { method: "POST", body });
      listCache.clear();
      clearHomeCache();
      const warnings = (data && data.warnings) || [];
      if (warnings.length) {
        toast(warnings.join("；"), true);
      } else {
        submitted.forEach((value, key) => {
          if (form.elements[key].value === value) state.dirtySettings.delete(key);
        });
        if (state.browseMode === "home") delete $("#search-results").dataset.loaded;
        $("#storage-welcome").hidden = true;
        storageNote("下载目录已保存。", "success");
        toast("设置已保存");
      }
      renderAllowedRoots((data && data.allowed_roots) || []);
      loadStatus();
    } catch (e) {
      toast(e.message, true);
    } finally {
      state.savingSettings = false;
    }
  }

  function bind() {
    bindCatalog();
    $("#reel-setup").onclick = () => setTab("settings");
    if (isAdmin) bindStorage();
    $$(".tab").forEach((b) => b.addEventListener("click", () => b.dataset.channel ? channel(b.dataset.channel) : setTab(b.dataset.tab)));
    const themeBtn = $("#theme-toggle");
    if (themeBtn) {
      themeBtn.addEventListener("click", () => {
        closeQuick();
        applyTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
      });
    }
    $("#page-back").addEventListener("click", navigation.back);
    $("#reel-back").addEventListener("click", navigation.back);
    $("#feature-prev").addEventListener("click", () => showFeature(state.featureIndex - 1));
    $("#feature-next").addEventListener("click", () => showFeature(state.featureIndex + 1));
    for (const [id, dir] of [["thumb-prev",-1],["thumb-next",1]]) {
      $("#" + id).addEventListener("click", () => {
        const dots = $("#feature-dots");
        dots.scrollBy({left:dir * dots.clientWidth, behavior:reducedMotion?.matches ? "instant" : "smooth"});
      });
    }
    const feature = $("#spotlight");
    feature.addEventListener("keydown", e => {
      if (state.featured.length < 2 || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      showFeature(state.featureIndex + (e.key === "ArrowLeft" ? -1 : 1));
    });
    feature.addEventListener("focusout", scheduleFeature);
    let start;
    feature.addEventListener("touchstart", e => { clearTimeout(slideTimer); start = e.touches.length === 1 ? e.touches[0] : null; }, {passive:true});
    feature.addEventListener("touchcancel", () => { start = null; scheduleFeature(); });
    feature.addEventListener("touchend", e => {
      scheduleFeature();
      if (!start) return;
      const dx = e.changedTouches[0].clientX - start.clientX;
      const dy = e.changedTouches[0].clientY - start.clientY;
      if (Math.abs(dx) > Math.max(40, Math.abs(dy)*1.2)) {
        suppressPlayUntil = Date.now() + 500;
        showFeature(state.featureIndex - Math.sign(dx));
      }
      start = null;
    }, {passive:true});
    $("#search-btn").addEventListener("click", () => loadSearch());
    $("#search-input").addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) loadSearch(); });
    $("#recent-limit").addEventListener("change", () => {
      visit("recent",$("#recent-limit").value);
      loadRecent();
    });
    $("#lib-search").addEventListener("submit", e => {
      e.preventDefault();
      visit("library",$("#lib-input").value,$("#lib-module").value,$("#lib-score").value);
      loadLibrary();
    });
    $("#lib-sync-inc").addEventListener("click", () => startSync(true, false));
    $("#lib-sync-detail").addEventListener("click", () => startSync(true, true));
    $("#lib-sync-full").addEventListener("click", () => startSync(false, false));
    Object.keys(jobFilters).forEach(key => {
      $("#jobs-" + key).addEventListener("click", () => {
        if (key !== state.jobFilter) visit("jobs",key);
        state.jobFilter = key;
        renderJobs();
      });
    });
    $("#clear-history").addEventListener("click", () => askRemove());
    $("#folder-warning").addEventListener("click", () => setTab("settings"));
    $("#refresh-status").addEventListener("click", () => {
      if (disposePlayer) return;
      closeQuick(); closeSearch(); expandChannels(false);
      refreshCurrent();
    });
    globalThis.addEventListener?.("online", () => { recoverHome(); checkOnOpen(); });
    globalThis.addEventListener?.("pagehide", () => { opened = false; });
    globalThis.addEventListener?.("pageshow", checkOnOpen);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") opened = false;
      else { recoverHome(); checkOnOpen(); }
    });
    const form = $("#settings-form");
    $("#route-select").addEventListener("change", e => {
      const input = form.elements.base;
      if (e.target.value === "custom") { input.focus(); input.select(); return; }
      input.value = e.target.value;
      state.dirtySettings.add("base");
    });
    $("#route-refresh").addEventListener("click", () => checkRoutes("refresh"));
    $("#route-speed").addEventListener("click", () => checkRoutes("speed"));
    $("#route-video-test").addEventListener("click", () => checkRoutes("video"));
    const markDirty = (e) => { if (e.target.name) state.dirtySettings.add(e.target.name); };
    form.addEventListener("input", markDirty);
    form.addEventListener("change", markDirty);
    form.addEventListener("submit", saveSettings);
    $("#settings-refresh").addEventListener("click", () => checkRoutes("reconnect"));
    $("#modal-close").addEventListener("click", navigation.back);
    $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") navigation.back(); });
  }

  function startTimers() {
    if (isAdmin) {
      state.statusTimer = setInterval(() => {
        if (document.visibilityState === "visible" && !disposePlayer) loadStatus();
      }, 15000);
    }
    state.jobsTimer = setInterval(() => {
      if (document.visibilityState === "visible" && state.tab === "jobs") loadJobs(true);
    }, 3000);
  }

  applyTheme(document.documentElement.getAttribute("data-theme") || "light");
  const personalPage = bindPersonal();
  const reels = bindReels();
  bind();
  reels.open();
  checkOnOpen();
  loadResumes();
  $("#disk-btn").addEventListener("click", () => browse(state.browseMode !== "disk"));
  loadStatus();
  startTimers();
})();
