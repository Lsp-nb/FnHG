"use strict";
function createPageState() {
  return {
    tab: "reels",
    modulePage: 1,
    topicSlug: "",
    jobsTimer: null,
    statusTimer: null,
    listRequest: 0,
    modalRequest: 0,
    statusRequest: 0,
    jobsRequest: 0,
    jobsLoading: false,
    jobs: [],
    jobFilter: "all",
    featured: [],
    featureIndex: 0,
    browseMode: "home",
    pendingActions: new Set(),
    openLogs: new Set(),
    logRequests: new Map(),
    jobLogs: {},
    finalLogs: new Set(),
    logScroll: {},
    settingsRequest: 0,
    settingsLoaded: false,
    dirtySettings: new Set(),
    savingSettings: false,
  };
}

// Only store an index in browser history. Search terms, records and media
// positions belong to the live page and must not cross a reload or login.
function createPageHistory(capture, restore, showBack) {
  const session = Date.now() + "-" + Math.random();
  const entries = [{key:'["reels"]'}];
  let index = 0, pending;
  let browser = globalThis.history;
  function mark(method) {
    if (!browser) return;
    try {
      browser[method]({...browser.state, hgPage:{session,index}}, "");
      browser.scrollRestoration = "manual";
    } catch {
      // Some embedded browsers disable the History API.
      browser = null;
    }
  }
  function move(next) {
    clearTimeout(pending);
    pending = null;
    if (index === next || !entries[next]) return;
    entries[index].view = capture();
    index = next;
    showBack(index > 0);
    restore(entries[index].view);
  }
  mark("replaceState");
  globalThis.addEventListener?.("popstate", event => {
    const target = event.state?.hgPage;
    if (browser && target?.session === session) move(target.index);
  });
  return {
    push(...parts) {
      const key = JSON.stringify(parts);
      if (entries[index].key === key) return;
      clearTimeout(pending);
      pending = null;
      const previous = capture();
      entries[index].view = previous;
      entries.length = index + 1;
      entries.push({key});
      index++;
      mark("pushState");
      showBack(true);
      return previous;
    },
    back() {
      if (!index || pending != null) return;
      const target = index - 1;
      if (!browser) return move(target);
      // Embedded clients can accept back() but never deliver popstate.
      function fallback() {
        browser = null;
        move(target);
      }
      pending = setTimeout(fallback, 800);
      try { browser.back(); } catch { fallback(); }
    }
  };
}
