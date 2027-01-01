"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const vm = require("node:vm");

const www = join(__dirname, "../huangguo/app/www");
const script = new vm.Script(readFileSync(join(www, "state.js"), "utf8") + "\n" + readFileSync(join(www, "app.js"), "utf8"), { filename: "app.js" });
const html = readFileSync(join(www, "index.html"), "utf8");

// Only model the DOM operations used by the event handlers under test.
class Element {
  textContent = "";
  value = "";
  dataset = {};
  style = {};
  children = [];
  nodes = {};
  events = {};
  scrollTop = 0;
  classList = {
    contains: (key) => !!this.classList[key],
    add: (key) => this.classList[key] = true,
    remove: (key) => this.classList[key] = false,
    toggle: (key, on) => this.classList[key] = on,
  };
  getAttribute() { return null; }
  setAttribute() {}
  addEventListener(type, fn) { this.events[type] = fn; }
  removeEventListener(type, fn) { if (this.events[type] === fn) delete this.events[type]; }
  fire(type = "click", target = this) { this.events[type]({ target, preventDefault() {} }); }
  appendChild(el) { this.children.push(el); }
  querySelector(key) { return this.nodes[key] ||= new Element(); }
  querySelectorAll(key) {
    return this.children.map((el) => el.nodes[key]).filter(Boolean);
  }
  get innerHTML() { return this.html; }
  set innerHTML(value) {
    this.html = value;
    this.children = [];
    this.nodes = {};
    const log = value.match(/data-job-id="([^"]+)"><pre>([\s\S]*?)<\/pre>/);
    if (log) {
      const panel = this.querySelector(".job-log-panel");
      panel.dataset.jobId = log[1];
      panel.querySelector("pre").textContent = log[2];
    }
  }
}

function app({mobile = false, FnAccess, pathname = "/hg/", storage, mountPlayer} = {}) {
  const document = new Element();
  document.documentElement = new Element();
  document.visibilityState = "visible";
  document.createElement = () => new Element();
  const $ = (id) => document.querySelector("#" + id);
  $("quick-panel").hidden = true;
  $("modal").classList.add("hidden");
  const tabs = {};
  for (const [, name] of html.matchAll(/data-tab="(\w+)"/g)) {
    const el = tabs[name] = new Element();
    el.dataset.tab = name;
  }
  const sections = {};
  for (const [, name] of html.matchAll(/data-section="([a-z]+)"/g)) {
    sections[name] = new Element();
    sections[name].dataset.section = name;
  }
  const panels = Array.from(html.matchAll(/<section class="panel[^"]*" id="([^"]+)"/g),
    ([,id]) => Object.assign($(id),{id}));
  document.querySelectorAll = (sel) => sel === ".panel" ? panels : sel === ".tab" ? Object.values(tabs) : sel === "#member-tabs button" ? Object.values(sections) : [];
  const form = $("settings-form");
  form.elements = {};
  for (const [, name] of html.matchAll(/<(?:input|textarea) name="(\w+)"/g)) {
    form.elements[name] = Object.assign(new Element(), { name });
  }
  const requests = [], timers = {}, pending = new Map();
  script.runInNewContext({
    FnAccess, mountPlayer,
    matchMedia(query) { return {matches:mobile && query.includes("max-width")}; },
    localStorage: storage || { getItem: key => key === "hg.watch.42" ? JSON.stringify({ ep: 3, time: 15 }) : null },
    document, location: { pathname }, AbortController, confirm: () => true,
    setTimeout(fn, ms) { pending.set(fn, ms); return fn; },
    clearTimeout(fn) { pending.delete(fn); },
    setInterval(fn, ms) { timers[ms] = fn; },
    fetch(url, opts) {
      return new Promise((resolve) => requests.push({ url, method: opts.method || "GET", body: opts.body, resolve }));
    },
  });
  function take(path, method = "GET") {
    const index = requests.findIndex((r) => r.url === "/hg/api" + path && r.method === method);
    assert.notEqual(index, -1, method + " " + path);
    const [request] = requests.splice(index, 1);
    return async (data, error, status = error ? 502 : 200) => {
      request.resolve({ status, ok: !error, json: async () => ({ ok: !error, data, error }) });
      await new Promise(setImmediate);
    };
  }
  async function advance(ms) {
    for (const [fn, delay] of [...pending]) if (delay === ms) { pending.delete(fn); fn(); }
    await new Promise(setImmediate);
  }
  return { $, form, take, requests, sections, advance, document, tab: (name) => tabs[name].fire(), tick: timers[3000] };
}

test("每次打开和从后台返回只启动一轮线路及视频检测，首屏无需等待", async () => {
  const {document,requests,take,tab} = app({mobile:true});
  const checks = () => requests.filter(r=>r.url.endsWith("/open"));
  assert.equal(checks().length,1);
  assert.equal(checks()[0].body,"{}");
  assert.ok(requests.some(r=>r.url.endsWith("/status")));
  await take("/open","POST")(true);
  tab("settings");
  document.fire("visibilitychange");
  assert.equal(checks().length,0);
  document.visibilityState = "hidden";
  document.fire("visibilitychange");
  assert.equal(checks().length,0);
  document.visibilityState = "visible";
  document.fire("visibilitychange");
  document.fire("visibilitychange");
  assert.equal(checks().length,1);
  await take("/open","POST")(null,"连接失败");
  assert.equal(checks().length,0);
});

test("主脚本首次加载失败后仅重试一次，播放器不阻塞首页启动", async () => {
  const boot = [...html.matchAll(/<script>([^]*?)<[/]script>/g)].at(-1)[1];
  const scripts = new Map(), timers = new Map();
  const startup = {isConnected:true};
  const ctx = {
    document: {
      getElementById: () => startup,
      createElement: () => ({remove(){}}),
      head: {appendChild(script) { scripts.set(script.src, script); }},
    },
    window: {}, createPageState() {},
    setTimeout(fn, delay) { timers.set(delay, fn); return delay; },
    clearTimeout(delay) { timers.delete(delay); },
  };
  const find = name => [...scripts.values()].find(s => s.src.startsWith(name + "?"));
  vm.runInNewContext(boot, ctx);
  assert.ok(find("artplayer.min.js"));
  find("state.js").onload();
  await new Promise(setImmediate);
  const main = find("app.js");
  main.onerror();
  timers.get(600)();
  const retry = scripts.get(main.src + "&retry=1");
  retry.onerror();
  await new Promise(setImmediate);
  assert.match(startup.innerHTML, /重新打开/);
  assert.equal(timers.has(12000), false);
  assert.equal([...scripts.keys()].filter(src => src.startsWith("app.js?")).length, 2);
});

test("人像入口打开独立记录页，按栏目和页码加载，迟到的请求不会覆盖新列表", async () => {
  assert.doesNotMatch(html, /personal-dialog|personal-short|personal-label/);
  assert.match(html,/id="personal-button"[^>]*aria-controls="panel-personal"[^>]*><svg/);
  const { $, sections, take } = app({mobile:true});
  const tick = () => new Promise(setImmediate);
  $("personal-button").fire();
  await tick();
  const delayed = take("/personal/history?page=1");
  sections.likes.fire();
  await tick();
  await take("/personal/likes?page=1")({items:[],total:0,pages:1,page:1});
  await delayed({items:[],total:30,pages:2,page:1});
  assert.match($("member-list").innerHTML,/还没有喜欢/);
  assert.equal($("member-pages").hidden,true);
  sections.history.fire();
  await tick();
  const item = {type:"video",id:42,ep:4,time:8,duration:60,title:"<剧名>",stamp:Date.now()};
  await take("/personal/history?page=1")({items:[item],total:1053,pages:53,page:1});
  assert.equal($("member-page").max,53);
  $("member-page").value="50";
  $("member-top-jump").fire("submit");
  await tick();
  await take("/personal/history?page=50")({items:[item],total:1053,pages:53,page:50});
  assert.equal($("member-target").value,50);
  assert.match($("member-list").children[0].children[0].innerHTML,/&lt;剧名&gt;.*第 4 集.*0:08/);
  $("member-query").value="  剧 &  ";
  $("member-search").fire("submit");
  await tick();
  await take("/personal/history?page=1&q="+encodeURIComponent("剧 &"))({items:[item],total:1,pages:1,page:1});
  assert.equal($("personal-clear").hidden,true);
  assert.equal($("member-pages").hidden,true);
  $("member-reset").fire();
  await tick();
  await take("/personal/history?page=1")({items:[item],total:1053,pages:53,page:1});
  assert.equal($("personal-clear").hidden,false);
});

test("记录管理只能移除选中项，保留喜欢的具体集数，最后一页删空可回到上一页", async () => {
  const { $, sections, take, requests } = app();
  const tick = () => new Promise(setImmediate);
  $("personal-button").fire();
  sections.likes.fire();
  await tick();
  const items = [2,5].map(ep => ({type:"video",id:42,ep,title:"同剧不同集",stamp:42}));
  await take("/personal/likes?page=1")({items,total:22,pages:2,page:1});
  $("member-next").fire();
  await tick();
  await take("/personal/likes?page=2")({items,total:22,pages:2,page:2});
  $("member-manage").fire();
  $("member-all").fire();
  $("member-list").children[0].children[0].onclick();
  assert.match($("member-remove").textContent,/取消喜欢.*1/);
  $("member-list").children[0].children[0].onclick();
  $("member-remove").fire();
  const body = JSON.parse(requests.find(r=>r.url.endsWith("/personal/batch-remove")).body);
  assert.deepEqual(body,{section:"likes",items:[{type:"video",id:42,ep:5},{type:"video",id:42,ep:2}]});
  await take("/personal/batch-remove","POST")(2);
  await take("/personal/likes?page=2")({items:[],total:20,pages:1,page:1});
  assert.equal($("member-batch").hidden,true);
  assert.equal($("member-target").value,1);
});

test("顶部四宫格菜单合并片库与 NAS 功能，仍显示下载任务数", async () => {
  assert.doesNotMatch(html, /app-footer|utility-nav|id="discover"|id="quick-library"/);
  const header = html.split("</header>")[0];
  assert.equal(header.match(/aria-controls="quick-panel"/g).length, 1);
  assert.match(header, /id="quick-menu".*href="#i-grid"/);
  const panel = html.match(/<nav id="quick-panel"[\s\S]*?<\/nav>/)[0];
  for (const key of ["library","recent","settings","jobs"]) assert.ok(panel.includes('data-tab="' + key + '"'));
  assert.ok(!panel.includes('id="refresh-status"'));
  assert.ok(html.split("</header>")[0].includes('id="refresh-status"'));
  for (const id of ["job-badge","theme-toggle"]) assert.ok(panel.includes('id="' + id + '"'));
  const { $, take, tab } = app();
  $("quick-menu").fire();
  assert.equal($("quick-panel").hidden, false);
  assert.ok(!$("quick-collection").hidden && !$("quick-nas").hidden);
  $("quick-menu").fire();
  assert.equal($("quick-panel").hidden, true);
  $("quick-menu").fire();
  $("quick-downloaded").fire();
  await take("/downloaded")([]);
  assert.equal($("quick-panel").hidden, true);
  $("quick-menu").fire();
  assert.equal($("quick-panel").hidden, false);
  tab("jobs");
  await take("/jobs")([{id:"a",status:"running"}]);
  assert.equal($("quick-panel").hidden, true);
  assert.equal($("quick-menu").dataset.busy, "true");
  assert.equal(Number($("job-badge").textContent), 1);
});

test("搜索忽略旧成功和失败响应，清空关键词使在途请求失效", async () => {
  const { $, take } = app();
  const search = (q) => { $("search-input").value = q; $("search-btn").fire(); };
  const box = $("search-results");
  search("a"); search("b"); search("c");
  await take("/search?q=c&page=1")({ items: [{ title: "最新" }] });
  await take("/search?q=b&page=1")(null, "旧错误");
  await take("/search?q=a&page=1")({ items: [] });
  assert.match(box.children[0].innerHTML, /最新/);
  search("d"); search("");
  await take("/search?q=d&page=1")({ items: [] });
  assert.match(box.innerHTML, /输入关键词/);
});

test("相同搜索复用结果，手动刷新重新获取", async () => {
  const { $, take, requests } = app();
  $("search-input").value="test";
  $("search-btn").fire();
  await take("/search?q=test&page=1")({items:[{id:1,title:"之前"}]});
  $("search-btn").fire();
  assert.match($("search-results").children[0].innerHTML,/之前/);
  assert.ok(!requests.some(r=>r.url.includes("/search?")));
  $("refresh-status").fire();
  await take("/search?q=test&page=1")({items:[{id:2,title:"更新"}]});
  assert.match($("search-results").children[0].innerHTML,/更新/);
});

test("专题返回后忽略旧内容和提示", async () => {
  const { $, tab, take } = app();
  tab("topics");
  await take("/topics")([{ slug: "one", title: "专题一" }]);
  $("topics-results").children[0].fire();
  $("page-back").fire();
  await take("/topics")([]);
  await take("/topic?slug=one&page=1")([]);
  assert.match($("topics-results").innerHTML, /没有专题/);
  assert.equal($("toast").textContent, "");
});

test("视频与图文详情共用弹窗，关闭后迟到的响应不能重开", async () => {
  const { $, tab, take } = app();
  tab("recent");
  await take("/recent?limit=")([{ id: 1 }, { id: 2, type: "image" }]);
  const [, videos, , posts] = $("recent-results").children;
  videos.children[0].fire(); posts.children[0].fire();
  await take("/post?id=2")({ id: 2, title: "新详情" });
  await take("/detail?id=1")(null, "已过期");
  assert.match($("modal-body").innerHTML, /新详情/);
  posts.children[0].fire();
  $("modal-close").fire();
  await take("/post?id=2")({ title: "已关闭" });
  assert.equal($("modal").classList.hidden, true);
  assert.equal($("modal-body").innerHTML, "");
});

test("吃瓜正文保留长文本和全部图片，按原文顺序插入视频并转义文本", async () => {
  const { $, tab, take } = app();
  tab("recent");
  await take("/recent?limit=")([{ id: 7, type: "image" }]);
  $("recent-results").children[1].children[0].fire();
  const images = Array.from({ length: 14 }, (_, i) => "https://pic.hfdqcn.cn/" + i + ".jpg");
  await take("/post?id=7")({
    id: 7, title: "文章", images,
    blocks: [
      { type: "text", text: "文".repeat(500) + "<script>" },
      ...images.map(url => ({ type: "image", url })),
      { type: "video", index: 2 },
      { type: "text", text: "末段" },
    ],
  });
  const html = $("modal-body").innerHTML;
  assert.ok(html.includes("文".repeat(500) + "&lt;script&gt;"));
  assert.equal((html.match(/<img /g) || []).length, 14);
  assert.ok(html.includes("13.jpg"));
  assert.ok(html.indexOf('data-index="2"') > html.indexOf("13.jpg"));
  assert.ok(html.indexOf("末段") > html.indexOf('data-index="2"'));
});

test("本地库表单查询保留筛选条件，区分无内容和未匹配", async () => {
  const { $, tab, take } = app({mobile: true});
  tab("library");
  await take("/library?q=&module=&min_score=0&limit=100")({ stats: { series_count: 0 }, items: [] });
  assert.match($("lib-results").innerHTML, /请先同步/);
  $("lib-input").value = "A&B";
  $("lib-module").value = "duanju";
  $("lib-score").value = "7.5";
  $("lib-search").fire("submit");
  await take("/library?q=A%26B&module=duanju&min_score=7.5&limit=100")({ stats: { series_count: 8 }, items: [] });
  assert.match($("lib-results").innerHTML, /没有匹配/);
});

test("读取、切页、选择目录和保存期间的编辑均保留草稿", async () => {
  const { $, tab, take, form, requests } = app();
  const { base, output_dir, proxies } = form.elements;
  tab("settings");
  const old = take("/settings");
  tab("search"); tab("settings");
  base.value = "draft";
  form.fire("input", base);
  await take("/settings")({ base: "server", proxies: ["p"], allowed_roots: ["/new"] });
  await old({ base: "old" });
  assert.equal(base.value, "draft");
  assert.equal(proxies.value, "p");
  $("allowed-roots").children[0].fire();
  tab("search"); tab("settings");
  assert.equal(output_dir.value, "/new");
  form.fire("submit");
  base.value = "edited again";
  form.fire("input", base);
  await take("/settings", "POST")({});
  tab("search"); tab("settings");
  assert.equal(requests.some((r) => r.url.endsWith("/settings")), false);
  assert.equal(base.value, "edited again");
  form.fire("submit");
  await take("/settings", "POST")({});
  tab("search"); tab("settings");
  await take("/settings")({ base: "saved" });
  assert.equal(base.value, "saved");
});

test("日志展开时继续刷新进度，慢日志不阻塞轮询，滚动位置保留", async () => {
  const { $, tab, take, tick } = app();
  const jobs = (done) => [{ id: "a", status: "running", progress: { done, total: 10 } }];
  const row = () => $("jobs-list").children[0];
  const panel = () => row().querySelector(".job-log-panel");
  tab("jobs");
  await take("/jobs")(jobs(1));
  row().querySelector(".log-toggle").fire();
  await take("/jobs/a")({ logs: ["开始"] });
  panel().scrollTop = 75;
  tick();
  await take("/jobs")(jobs(2));
  const slow = take("/jobs/a");
  tick();
  await take("/jobs")(jobs(3));
  assert.match(row().innerHTML, /3\/10/);
  assert.equal(panel().scrollTop, 75);
  panel().scrollTop = 91;
  $("refresh-status").fire();
  await take("/jobs")(jobs(4));
  await take("/jobs/a")({ logs: ["最新日志"] });
  await slow({ logs: ["旧日志"] });
  assert.equal(panel().querySelector("pre").textContent, "最新日志");
  assert.equal(panel().scrollTop, 91);
});

test("任务状态、重试新快照和取消即时刷新，旧列表不能回滚状态", async () => {
  const { $, tab, take, tick } = app();
  const rows = () => $("jobs-list").children;
  const actions = (i) => rows()[i].querySelector(".job-actions").children;
  const jobs = [
    { id: "a", status: "partial", can_retry: true },
    { id: "b", status: "interrupted", can_retry: false },
    { id: "c", status: "cancelling" },
  ];
  tab("jobs");
  await take("/jobs")(jobs);
  ["部分完成", "已中断", "正在取消"].forEach((label, i) => assert.ok(rows()[i].innerHTML.includes(label)));
  assert.equal(actions(1).length + actions(2).length, 0);
  assert.equal(String($("job-badge").textContent), "1");
  assert.equal(actions(0)[0].textContent, "重试");
  actions(0)[0].fire();
  const next = { id: "d", title: "新任务", status: "queued" };
  await take("/jobs/a/retry", "POST")(next);
  assert.match(rows()[0].innerHTML, /新任务/);
  await take("/jobs")([next, ...jobs]);
  tick();
  const stale = take("/jobs");
  assert.equal(actions(0)[0].textContent, "取消");
  actions(0)[0].fire();
  await take("/jobs/d/cancel", "POST")({ ...next, status: "cancelling" });
  assert.match(rows()[0].innerHTML, /正在取消/);
  await take("/jobs")([{ ...next, status: "cancelled" }, ...jobs]);
  await stale([next, ...jobs]);
  assert.match(rows()[0].innerHTML, /已取消/);
});

test("列表未变化时保留节点，任务完成后取到最终日志才停止轮询日志", async () => {
  const { $, tab, take, tick, requests } = app();
  const row = () => $("jobs-list").children[0];
  tab("jobs");
  await take("/jobs")([{ id: "a", status: "running" }]);
  row().querySelector(".log-toggle").fire();
  const slow = take("/jobs/a");
  const done = [{ id: "a", status: "done" }];
  tick();
  await take("/jobs")(done);
  await slow({ status: "running", logs: ["开始"] });
  const finalRow = row();
  tick();
  await take("/jobs")(done);
  await take("/jobs/a")({ status: "done", logs: ["完成"] });
  tick();
  await take("/jobs")(done);
  assert.equal(row(), finalRow);
  assert.equal(requests.some((r) => r.url.endsWith("/jobs/a")), false);
  assert.equal(row().querySelector(".job-log-panel").querySelector("pre").textContent, "完成");
});

test("推荐首屏静音播放，换剧释放旧播放器，返回时重新静音，迟到详情不再起播", async () => {
  const played = [], stopped = [];
  const { $, tab, take, requests } = app({mobile:true, mountPlayer(item,api,base,auto,episode,start,progress,options) {
    assert.equal(auto,true);
    assert.equal(progress,null);
    const video = Object.assign(new Element(),{muted:options.muted});
    options.preview.bind(video);
    played.push({id:item.id,video});
    return () => stopped.push(item.id);
  }});
  const catalog = "/catalog?key=duanju&page=1&view=random";
  assert.equal(requests[0].url,"/hg/api" + catalog);
  await take(catalog)({items:[{id:7},{id:7},{id:8}]});
  const first = Number(requests.find(r=>r.url.includes("/detail?")).url.split("=")[1]);
  const second = first === 7 ? 8 : 7;
  await take("/detail?id="+first)({id:first,title:"<剧名>"});
  assert.match($("reel-view").innerHTML,/&lt;剧名&gt;/);
  assert.equal(played[0].video.muted,true);
  $("reel-mute").onclick();
  played[0].video.fire("volumechange");
  $("reel-next").onclick();
  await take("/detail?id="+second)({id:second});
  assert.equal(played[1].video.muted,false);
  $("reel-prev").onclick();
  const stale = take("/detail?id="+first);
  tab("search");
  await stale({id:first});
  assert.deepEqual(stopped,[first,second]);
  tab("reels");
  await take(catalog)({items:[]});
  await take("/catalog?key=duanju&page=1&view=hot")({items:[{id:9}]});
  await take("/detail?id=9")({id:9});
  assert.equal(played.length,3);
  assert.equal(played[2].video.muted,true);
  assert.equal(requests.some(r => r.url.endsWith("/personal/view")),false);
});

function homeApp(options) {
  const client = app(options);
  client.tab("search");
  return client;
}

function homeData(items, extra = {}) {
  return {source:"site", featured:items, tags:[], sections:[{title:"最新更新", kind:"video", target:"latest", items}], ...extra};
}

function firstGrid($) {
  return $("home-sections").children[0].children[1];
}

test("浏览器前进后退与页内返回共用位置记录，分叉时丢弃前进记录", () => {
  let pop, active = "推荐", button, backCalls = 0;
  const history = {
    state:{other:"保留"},
    replaceState(s){this.state = s;},
    pushState(s){this.state = s;},
    back(){backCalls++;}
  };
  const create = vm.runInNewContext(readFileSync(join(www,"state.js"),"utf8") + "\ncreatePageHistory",
    {history, setTimeout, clearTimeout, addEventListener(name,fn){if(name === "popstate") pop = fn;}});
  const nav = create(()=>active, v=>{active = v;}, visible=>{button = visible;});
  const root = history.state;
  nav.push("search","query","私人关键词");
  const query = history.state;
  assert.equal(query.other,"保留");
  assert.equal(history.scrollRestoration,"manual");
  assert.doesNotMatch(JSON.stringify(query),/私人关键词/);
  active = "搜索结果";
  nav.push("search","query","私人关键词");
  assert.equal(history.state,query);
  nav.push("detail",42);
  active = "播放器";
  nav.back();
  assert.equal(backCalls,1);
  pop({state:query});
  assert.equal(active,"搜索结果");
  pop({state:history.state});
  assert.equal(active,"播放器");
  pop({state:root});
  assert.equal(active,"推荐");
  assert.equal(button,false);
  nav.push("rank");
  active = "榜单";
  pop({state:{hgPage:{...root.hgPage,index:2}}});
  assert.equal(active,"榜单");
  pop({state:{hgPage:{session:"其他窗口",index:0}}});
  assert.equal(active,"榜单");
});

test("首页经栏目、搜索、翻页后逐层返回，恢复搜索词、排序、轮播与滚动位置", async () => {
  const { $, take, tab, document, requests } = homeApp();
  const tick = () => new Promise(setImmediate);
  const scroll = document.documentElement;
  await take("/home")(homeData([{id:1,title:"第一部"},{id:2,title:"第二部"}]));
  $("feature-next").fire();
  scroll.scrollTop = 870;
  $("hot-tags").scrollLeft = 102;
  tab("rank");
  await take("/catalog?key=rank&view=hot")({items:[{id:2}]});
  scroll.scrollTop = 640;
  $("search-input").value = "summer";
  $("search-btn").fire();
  const result = {items:[{id:1,title:"主角"}],pagination:{pages:3}};
  await take("/search?q=summer&page=1")(result);
  scroll.scrollTop = 328;
  $("search-tabs").children.at(-1).children[1].onclick();
  await take("/search?q=summer&page=1&view=new")(result);
  scroll.scrollTop = 456;
  $("search-pages").children.find(n=>n.textContent === "2").onclick();
  const stale = take("/search?q=summer&page=2&view=new");
  $("page-back").fire();
  await tick();
  assert.equal(scroll.scrollTop,456);
  await stale({items:[{id:8,title:"迟到的内容"}]});
  assert.match($("search-results").children[0].innerHTML,/主角/);
  $("page-back").fire();
  await tick();
  assert.equal($("search-input").value,"summer");
  assert.equal(scroll.scrollTop,328);
  $("page-back").fire();
  await tick();
  assert.equal(scroll.scrollTop,640);
  $("page-back").fire();
  await tick();
  assert.equal($("panel-search").dataset.mode,"home");
  assert.equal($("feature-title").textContent,"第二部");
  assert.equal($("hot-tags").scrollLeft,102);
  assert.equal(scroll.scrollTop,870);
  assert.ok(!requests.some(r=>r.url.endsWith("/home")));
});

test("专题列表翻页后打开专题再返回，保留来源页码及位置", async () => {
  const { $, tab, take, document } = app();
  const data = Object.assign([{slug:"one",title:"一"}],{pagination:{pages:3}});
  tab("topics");
  await take("/topics")(data);
  $("topic-pages").children.find(n=>n.textContent === "2").onclick();
  await take("/topics?page=2")(data);
  document.documentElement.scrollTop = 318;
  $("topics-results").children[0].fire();
  await take("/topic?slug=one&page=1")([]);
  $("page-back").fire();
  await take("/topics?page=2")(data);
  assert.equal(document.documentElement.scrollTop,318);
});

test("个人记录的栏目、筛选词和页码可恢复，返回到已下载不丢位置", async () => {
  const { $, sections, take, tab, document } = app();
  const tick = () => new Promise(setImmediate);
  const data = {items:[],total:45,page:1,pages:3};
  $("disk-btn").fire();
  await take("/downloaded")([]);
  document.documentElement.scrollTop = 283;
  $("personal-button").fire();
  await tick();
  await take("/personal/history?page=1")(data);
  sections.collects.fire();
  await tick();
  await take("/personal/collects?page=1")(data);
  $("member-query").value = "love";
  $("member-search").fire("submit");
  await tick();
  await take("/personal/collects?page=1&q=love")(data);
  $("member-next").fire();
  await tick();
  await take("/personal/collects?page=2&q=love")({...data,page:2});
  document.documentElement.scrollTop = 588;
  tab("jobs");
  await take("/jobs")([]);
  for (const path of ["collects?page=2&q=love","collects?page=1&q=love","collects?page=1","history?page=1"]) {
    $("page-back").fire();
    await tick();
    await take("/personal/"+path)({...data,page:path.includes("page=2") ? 2 : 1});
    if (path.includes("page=2")) {
      assert.equal($("member-query").value,"love");
      assert.equal(document.documentElement.scrollTop,588);
    }
  }
  $("page-back").fire();
  await tick();
  assert.equal($("panel-search").dataset.mode,"disk");
  assert.equal(document.documentElement.scrollTop,283);
});

test("设置只显示版本号，进入首页后新安装仍可引导选择目录", async () => {
  for (const guided of [false, true]) {
    const { $, take, requests } = homeApp();
    $("modal").classList.add("hidden");
    await take("/home")(homeData([{id:1, title:"首页推荐"}]));
    await take("/status")({version:"0.0.3", version_label:"正式版", is_admin:true, setup_storage:guided});
    assert.equal($("app-version").textContent, "v0.0.3");
    assert.equal(requests.some(r => r.url.endsWith("/settings")), guided);
    if (guided) assert.equal($("storage-welcome").hidden, false);
    else assert.equal($("home-feed").hidden, false);
  }
});

function mockFeatureImage($) {
  const cover = $("feature-cover");
  const img = new Element();
  const src = "/hg/api/image?url=photo%3Fauth_key%3D123";
  img.src = src;
  img.getAttribute = () => src;
  img.closest = () => cover;
  img.isConnected = true;
  img.complete = true;
  img.naturalWidth = 0;
  cover.querySelectorAll = () => [img];
  return img;
}

test("轮播图出错后只重试该图，保留签名，可切换到备用封面", async () => {
  const { $, take, advance, requests } = homeApp({mobile:true});
  const img = mockFeatureImage($);
  img.dataset.backup = "/hg/api/image?url=cover";
  const original = img.src;
  await take("/home")(homeData([{id:1, cover:"cover", mobile_banner:"photo?auth_key=123"}]));
  assert.match($("feature-cover").innerHTML, /data-backup="\/hg\/api\/image\?url=cover"/);
  img.fire("error");
  await advance(350);
  assert.equal(img.src, original + "&retry=1");
  img.fire("error");
  await advance(1200);
  assert.equal(img.src, img.dataset.backup);
  img.naturalWidth = 200;
  img.fire("load");
  assert.equal(img.style.opacity, "");
  assert.equal(img.events.error, undefined);
  assert.ok(!requests.some(r => r.url.endsWith("/home")));
});

test("失败图片重试次数有限，已移除的轮播图不再请求", async () => {
  for (const removed of [false,true]) {
    const { $, take, advance } = homeApp();
    const img = mockFeatureImage($);
    const original = img.src;
    await take("/home")(homeData([{id:1,cover:"photo?auth_key=123"}]));
    img.fire("error");
    img.isConnected = !removed;
    await advance(350);
    if (removed) {
      assert.equal(img.src, original);
      continue;
    }
    img.fire("error");
    await advance(1200);
    img.fire("error");
    await advance(3000);
    assert.equal(img.src, original + "&retry=3");
    img.fire("error");
    assert.match($("feature-cover").innerHTML, /illustration/);
    assert.equal(img.events.error, undefined);
  }
});

test("重开首页立即显示缓存，更新只替换一次，拒绝访问清空缓存", async () => {
  const kv = new Map();
  const storage = {getItem:k=>kv.get(k),setItem:(k,v)=>kv.set(k,v),removeItem:k=>kv.delete(k)};
  await homeApp({storage}).take("/home")(homeData([{id:1,title:"缓存"}],{tags:["旧"]}));
  const { $,take } = homeApp({storage});
  assert.equal($("feature-title").textContent,"缓存");
  await new Promise(setImmediate);
  await take("/home")(homeData([{id:2,title:"最新"}],{tags:["新"]}));
  assert.equal($("home-sections").children.length,1);
  assert.equal($("hot-tags").children.length,1);
  assert.equal($("feature-title").textContent,"最新");
  $("refresh-status").fire();
  await new Promise(setImmediate);
  await take("/home")(null,"未授权",403);
  assert.equal($("home-feed").hidden,true);
  assert.equal(kv.has("hg.home.cache"),false);
});

test("首页保留站点顺序和续播集数，已下载使用单独的列表", async () => {
  const { $, take, requests } = homeApp();
  await new Promise(setImmediate);
  await take("/personal/resumes")([{id:42,ep:3,time:15}]);
  await take("/home")(homeData([{id:42, title:"示例", ep_count:6}, {id:43,heat:9000}]));
  const first = firstGrid($).children[0];
  assert.equal(first.querySelector(".resume").textContent, "看到 3 集");
  assert.match(first.innerHTML, /corner episodes/);
  assert.equal(first.dataset.series,42);
  assert.ok(!requests.some(r => r.url.includes("rank?")));
  $("disk-btn").fire();
  await take("/downloaded")([{id:43, disk:true}]);
  assert.equal($("browse-count").textContent, "1 部");
  assert.equal($("home-feed").hidden,true);
  $("disk-btn").fire();
  await take("/home")(homeData([{id:6}]));
  assert.equal($("browse-count").textContent, "");
});

test("继续观看只列出有进度的短剧，按历史顺序直达原集", async () => {
  const { $, take } = homeApp();
  await new Promise(setImmediate);
  await take("/personal/resumes")([{id:8,ep:3,time:74},{id:2,ep:1,time:35}]);
  await take("/personal/history?page=1")({items:[
    {id:8,type:"post",title:"同编号文章"},{id:3,type:"video",title:"已看完"},
    {id:2,type:"video",title:"先看"},{id:8,type:"video",title:"<剧名>",disk:true}
  ]});
  await take("/home")(homeData([{id:1}]));
  const cards = $("continue-list").children;
  assert.equal(cards.length,2);
  assert.equal($("continue-section").hidden,false);
  assert.match(cards[0].innerHTML,/先看/);
  assert.match(cards[1].innerHTML,/&lt;剧名&gt;.*第 3 集.*1:14/);
  cards[1].onclick();
  take("/detail?id=8&disk=1");
});

test("顶栏和手机菜单可直接打开收藏，底栏推荐能从其他频道回到刷剧", async () => {
  const { $, take, requests } = homeApp({mobile:true});
  await take("/home")(homeData([{id:1}]));
  for (const id of ["head-collects","quick-collects"]) {
    $(id).fire();
    await new Promise(setImmediate);
    await take("/personal/collects?page=1")({items:[],page:1,pages:1,total:0});
    $("reel-back").fire();
    await new Promise(setImmediate);
    assert.equal($("panel-search").classList.contains("active"),true);
  }
  const count = () => requests.filter(r=>r.url.endsWith("view=random")).length;
  const before = count();
  $("reel-refresh").onclick();
  assert.equal(count(),before+1);
});

test("轮播完整保留站点选择，搜索与下载列表隐藏轮播", async () => {
  const { $, take } = homeApp();
  const picks = Array.from({length:6}, (_, id) => ({id,title:"剧集" + id}));
  await take("/home")(homeData(picks));
  assert.equal($("feature-title").textContent,"剧集0");
  $("feature-prev").fire();
  assert.equal($("feature-title").textContent,"剧集5");
  $("feature-next").fire();
  assert.equal($("feature-title").textContent,"剧集0");
  $("search-input").value="关键字";
  $("search-btn").fire();
  assert.equal($("spotlight").hidden,true);
  assert.equal($("search-results").hidden,false);
  $("page-back").fire();
  await new Promise(setImmediate);
  assert.equal($("feature-title").textContent,"剧集0");
  assert.equal($("spotlight").hidden,false);
  $("disk-btn").fire();
  await take("/downloaded")(picks);
  assert.equal($("spotlight").hidden,true);
});

test("切页时中断的首页请求返回后可以重新加载", async () => {
  const { $, take, tab } = homeApp();
  const stale = take("/home");
  tab("jobs");
  tab("search");
  await take("/home")(homeData([{id:2,title:"新榜"}]));
  await stale(homeData([{id:1,title:"旧榜"}]));
  assert.equal($("feature-title").textContent,"新榜");
});

test("任务筛选和清空确认只统计当前分组，状态变化后同步更新", async () => {
  const { $, take, tab, tick } = app();
  const jobs = ["running","queued","cancelling","done","partial","interrupted","error","cancelled"]
    .map((status,i) => ({id:String(i),status}));
  tab("jobs");
  await take("/jobs")(jobs);
  $("jobs-active").fire();
  assert.equal($("jobs-list").children.length, 3);
  assert.equal($("clear-history").disabled, true);
  $("jobs-incomplete").fire();
  assert.equal($("jobs-list").children.length, 4);
  $("history-dialog").showModal = () => {};
  $("clear-history").fire();
  assert.match($("history-title").textContent, /4 条/);
  $("jobs-done").fire();
  assert.equal($("jobs-list").children.length, 1);
  tick();
  await take("/jobs")([{...jobs[0], status:"done"}, ...jobs.slice(1)]);
  assert.equal($("jobs-list").children.length, 2);
  assert.equal($("count-active").textContent, 2);
});


function orientationFixture(requestPermission) {
  const window = new Element(), document = new Element(), viewport = new Element(), stage = new Element();
  const panel = stage.querySelector("#rotation-panel");
  const status = panel.querySelector('[role="status"]');
  const timers = new Map();
  viewport.matches = true;
  panel.hidden = true;
  Object.assign(window, {isSecureContext:true, matchMedia:()=>viewport, DeviceOrientationEvent:{requestPermission}});
  const ctx = vm.createContext({
    document, window,
    setTimeout(fn, ms) { timers.set(ms, fn); return ms; },
    clearTimeout(ms) { timers.delete(ms); },
  });
  vm.runInContext(readFileSync(join(www,"orientation.js"), "utf8"), ctx);
  const controller = ctx.watchPlayerDirection(stage, () => {});
  function fire(ms) { const fn=timers.get(ms); timers.delete(ms); fn?.(); }
  const sample = (beta,gamma) => window.events.deviceorientation?.({beta,gamma});
  const choose = mode => panel.onclick({target:{dataset:{mode}}});
  return {controller, stage, sample, choose, fire, viewport, window, status, document};
}

test("飞牛窗口保持竖屏，左右转动与回正均稳定后生效，平放、斜持与短暂抖动不误转", () => {
  const {controller, stage, sample, fire, viewport, window, document} = orientationFixture();
  sample(85,0); fire(320);
  assert.equal(controller.angle,0);
  sample(5,-78); sample(45,-72); fire(320);
  assert.equal(controller.angle,0);
  sample(5,-78); sample(6,-79);
  assert.equal(controller.angle,0);
  fire(320);
  assert.equal(stage.dataset.turn,"90");
  for (const [beta,gamma] of [[0,2],[null,null],[NaN,0],[175,80]]) {
    sample(beta,gamma); fire(320);
    assert.equal(controller.angle,90);
  }
  sample(0,80); fire(320);
  assert.equal(controller.angle,-90);
  sample(90,0); fire(320);
  assert.equal(controller.angle,0);
  sample(0,-82); fire(320);
  viewport.matches = false;
  viewport.fire("change");
  assert.equal(controller.angle,0);
  assert.equal(window.events.deviceorientation,undefined);
  viewport.matches = true;
  viewport.fire("change");
  sample(0,80);
  document.hidden = true;
  document.fire("visibilitychange");
  fire(320);
  assert.equal(controller.angle,0);
  assert.equal(window.events.deviceorientation,undefined);
  controller.dispose();
  assert.equal(document.events.visibilitychange,undefined);
  assert.equal(viewport.events.change,undefined);
});

test("方向授权被拒或无信号仍能手动横屏，自动感应与跟随窗口相互独立", async () => {
  let allow = false;
  const {controller, status, choose, sample, fire, window} = orientationFixture(async()=>allow?"granted":"denied");
  await new Promise(setImmediate);
  assert.match(status.textContent,/未获方向权限/);
  assert.equal(window.events.deviceorientation,undefined);
  choose("left");
  assert.equal(controller.angle,-90);
  choose("right");
  assert.equal(controller.angle,90);
  choose("system");
  assert.equal(controller.angle,0);
  allow = true;
  choose("auto");
  await new Promise(setImmediate);
  fire(1800);
  assert.match(status.textContent,/未收到方向信号/);
  sample(2,80); fire(320);
  assert.equal(controller.angle,-90);
  choose("system");
  assert.equal(window.events.deviceorientation,undefined);
  assert.equal(controller.angle,0);
  controller.dispose();
});

test("方向授权在退出后返回，不再恢复监听或改变播放器", async () => {
  let grant;
  const {controller, window, stage} = orientationFixture(()=>new Promise(resolve=>grant=resolve));
  controller.dispose();
  grant("granted");
  await new Promise(setImmediate);
  assert.equal(window.events.deviceorientation, undefined);
  assert.equal(stage.dataset.turn, undefined);
});

// Isolate the transport from the browser-only ArtPlayer DOM in these unit tests.
const mountArt = () => ({
  show(){}, reset(){}, destroy(){}, preview(){}
});

test("播放器按实际画幅区分横竖视频，重载同尺寸视频后恢复布局", () => {
  const document = new Element(), window = new Element();
  document.getElementById = id => document.querySelector(id);
  const stage = document.getElementById("stage");
  stage.style.setProperty = () => {};
  const video = Object.assign(new Element(),{paused:true});
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,setTimeout,clearTimeout});
  const controls = mount(video,()=>{},()=>true,()=>{},true);
  for (const [width,height] of [[1920,1080],[1080,1920],[1080,1080],[1280,720]]) {
    Object.assign(video,{videoWidth:width,videoHeight:height});
    video.fire("resize");
    assert.equal(stage.classList.contains("landscape"),width > height);
    assert.equal(stage.classList.contains("portrait"),width < height);
  }
  controls.reset();
  assert.equal(stage.classList.contains("landscape"),false);
  controls.progress();
  assert.equal(stage.classList.contains("landscape"),true);
  controls.dispose();
});

test("推荐预览单击立即切换播放，滑动换剧和长按加速不会误触暂停", () => {
  const document = new Element(), window = new Element();
  document.getElementById = id => document.querySelector(id);
  const surface = document.getElementById("play-start");
  surface.getBoundingClientRect = () => ({left:0, width:320});
  const video = Object.assign(new Element(), {paused:false, playbackRate:1});
  let toggles = 0, hold;
  const steps = [];
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,clearTimeout,setTimeout(fn,ms) { if (ms === 400) hold = fn; }});
  const controls = mount(video, () => toggles++, () => true, () => {}, true, step => steps.push(step));
  const touch = {isPrimary:true, button:0, pointerId:1, clientX:160, clientY:280};
  for (const expected of [1,2]) {
    surface.onpointerdown(touch);
    surface.onpointerup(touch);
    surface.onclick({detail:1});
    assert.equal(toggles,expected);
  }
  surface.onpointerdown(touch);
  surface.onpointerup({...touch,clientY:170});
  assert.deepEqual(steps,[1]);
  surface.onpointerdown(touch);
  hold();
  assert.equal(video.playbackRate,2);
  surface.onpointerup(touch);
  assert.equal(video.playbackRate,1);
  assert.equal(toggles,2);
  controls.dispose();
});

test("iPhone 只收到两次触摸也能双击切换，指针丢失、兼容点击和拖动不会误触", () => {
  const document = new Element(), window = Object.assign(new Element(), {ontouchstart:null});
  document.getElementById = id => document.querySelector(id);
  const surface = document.getElementById("play-start");
  surface.getBoundingClientRect = () => ({left:0, width:320});
  const timers = new Map();
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,setTimeout(fn,ms){ timers.set(fn,ms); return fn; },clearTimeout(fn){ timers.delete(fn); }});
  const video = Object.assign(new Element(), {canvas:{}, paused:false, currentTime:10, duration:100});
  let toggles = 0;
  const controls = mount(video, () => { toggles++; video.paused = !video.paused; }, () => true, () => {}, false);
  const point = {clientX:140, clientY:96};
  function tap(timeStamp, pointers, end = point) {
    const pointer = {...point, pointerType:"touch", pointerId:9, button:0, isPrimary:true, timeStamp};
    if (pointers) surface.onpointerdown(pointer);
    const event = {timeStamp, cancelable:true, preventDefault(){}, touches:[point], changedTouches:[point]};
    surface.events.touchstart(event);
    if (pointers) {
      surface.onpointerup({...pointer,...end});
      surface.onlostpointercapture(pointer);
    }
    surface.events.touchend({...event,timeStamp:timeStamp+20,touches:[],changedTouches:[end]});
    surface.onclick({timeStamp:timeStamp+50,detail:0});
  }
  tap(100,true);
  tap(260,false);
  assert.equal(toggles,1);
  assert.equal(video.paused,true);
  tap(990,false);
  tap(1210,false);
  assert.equal(toggles,2);
  assert.equal(video.paused,false);
  tap(1800,true);
  tap(1930,true,{...point,clientX:220});
  assert.equal(video.currentTime,35);
  assert.equal(toggles,2);
  tap(2750,false);
  const singleTap = [...timers].find(([,ms])=>ms === 420)[0];
  singleTap();
  assert.ok(document.getElementById("stage").classList.contains("quiet"));
  assert.equal(toggles,2);
  controls.dispose();
  assert.equal(surface.events.touchend,undefined);
});

test("图文视频没有选集按钮，仍需双击切换播放，原生双击不会重复切换", () => {
  const document = new Element(), window = new Element();
  document.getElementById = id => document.querySelector(id);
  const surface = document.getElementById("play-start");
  surface.getBoundingClientRect = () => ({left:0, width:320});
  const video = Object.assign(new Element(), {paused:true});
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,clearTimeout,setTimeout});
  const controls = mount(video, () => { video.paused = !video.paused; }, () => true, () => {}, true);
  const tap = {isPrimary:true, pointerType:"touch", button:0, pointerId:1, clientX:120, clientY:90};
  for (const timeStamp of [100, 300]) {
    surface.onpointerdown({...tap,timeStamp});
    surface.onpointerup({...tap,timeStamp:timeStamp+30});
    assert.equal(video.paused,timeStamp === 100);
  }
  const dbl = {preventDefault(){}, stopPropagation(){}};
  surface.ondblclick({...dbl,timeStamp:350});
  assert.equal(video.paused,false);
  surface.ondblclick({...dbl,timeStamp:1200});
  assert.equal(video.paused,true);
  controls.dispose();
});

test("仅前台播放期间保持屏幕常亮，退出后释放尚在申请的锁", async () => {
  const document = new Element(), window = new Element();
  document.getElementById = id => document.querySelector(id);
  let grants = [], released = 0;
  const navigator = {wakeLock:{request(kind) {
    assert.equal(kind,"screen");
    return new Promise(resolve => grants.push(() => resolve(Object.assign(new EventTarget(),{
      async release() { released++; }
    }))));
  }}};
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,navigator,setTimeout,clearTimeout});
  const video = Object.assign(new EventTarget(),{paused:false});
  const controls = mount(video,()=>{},()=>true,()=>{},false);
  const grant = async () => { grants.shift()(); await new Promise(setImmediate); };
  video.dispatchEvent(new Event("playing"));
  video.dispatchEvent(new Event("timeupdate"));
  assert.equal(grants.length,1);
  await grant();
  document.hidden = true;
  document.fire("visibilitychange");
  assert.equal(released,1);
  document.hidden = false;
  document.fire("visibilitychange");
  await grant();
  video.paused = true;
  video.dispatchEvent(new Event("pause"));
  assert.equal(released,2);
  video.paused = false;
  video.dispatchEvent(new Event("playing"));
  controls.dispose();
  await grant();
  assert.equal(released,3);
});

test("iPhone 从点播到首帧沿用手势获得的常亮锁，系统释放后无需等下一帧即可恢复", async () => {
  const document = new Element(), window = new Element();
  document.getElementById = id => document.querySelector(id);
  const timers = new Map(), locks = [];
  let allowed = true;
  const navigator = {wakeLock:{async request() {
    if (!allowed) throw new Error("gesture required");
    const lock = Object.assign(new EventTarget(), {released:false, async release() {
      this.released = true;
      this.dispatchEvent(new Event("release"));
    }});
    locks.push(lock);
    return lock;
  }}};
  const {mountTransport, createPlaybackWakeLock} = vm.runInNewContext(
    readFileSync(join(www,"player.js"),"utf8") + "\n({mountTransport, createPlaybackWakeLock})",
    {document,window,mountArt,navigator,
      setTimeout(fn,ms) { timers.set(fn,ms); return fn; }, clearTimeout(fn) { timers.delete(fn); }});
  const flush = () => new Promise(setImmediate);
  const wake = createPlaybackWakeLock();
  wake.prepare();
  allowed = false;
  await flush();
  assert.equal(locks.length,1);
  const video = Object.assign(new EventTarget(), {canvas:{},paused:true});
  const retry = document.getElementById("wake-retry");
  retry.hidden = true;
  const controls = mountTransport(video,()=>{},()=>true,()=>{},false,null,wake);
  controls.reset(true);
  wake.prepare();
  controls.ready();
  video.paused = false;
  video.dispatchEvent(new Event("play"));
  video.dispatchEvent(new Event("playing"));
  await flush();
  assert.equal(locks[0].released,false);
  assert.equal(locks.length,1);
  assert.ok(![...timers.values()].includes(20000));
  await locks[0].release();
  const recover = [...timers.keys()].find(fn => timers.get(fn) === 1000);
  timers.delete(recover);
  recover();
  await flush();
  assert.equal(retry.hidden,false);
  allowed = true;
  retry.onclick();
  await flush();
  assert.equal(locks.length,2);
  assert.equal(retry.hidden,true);
  assert.ok(![...timers.values()].includes(10000));
  await locks[1].release();
  video.paused = true;
  video.dispatchEvent(new Event("pause"));
  assert.ok(![...timers.values()].includes(1000));
  controls.dispose();
});

test("系统全屏受限时保留播放器，退出和销毁后视频仍在标题下方", async () => {
  const document = new Element(), window = new Element();
  const el = id => document.querySelector(id);
  document.getElementById = el;
  document.body = new Element();
  const title = new Element(), stage = el("stage"), tools = new Element();
  const main = [title,stage,tools];
  function replaceWith(replacement) {
    const i = main.indexOf(this);
    assert.ok(i >= 0);
    main[i] = replacement;
    replacement.replaceWith = replaceWith;
  }
  stage.getBoundingClientRect = () => ({height:202});
  stage.replaceWith = replaceWith;
  document.createElement = tag => {
    const node = new Element();
    if (tag === "dialog") {
      node.showModal = () => { node.open = true; };
      node.close = () => { node.open = false; };
      node.remove = () => { document.body.children = []; };
    }
    return node;
  };
  let requests = 0;
  stage.requestFullscreen = async () => { requests++; throw new Error("denied"); };
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document, window, mountArt, setTimeout, clearTimeout});
  const video = Object.assign(el("screen"), {paused:true});
  const controls = mount(video, () => {}, () => true, () => {}, false);
  for (const enabled of [false,true]) {
    document.fullscreenEnabled = enabled;
    await el("inline-full").onclick();
    const dialog = document.body.children[0];
    assert.equal(dialog.open, true);
    assert.equal(dialog.children[0], stage);
    assert.equal(main[1].style.height, "202px");
    assert.equal(requests, Number(enabled));
    if (enabled) controls.dispose();
    else await el("inline-full").onclick();
    assert.equal(document.body.children.length, 0);
    assert.deepEqual(main, [title,stage,tools]);
  }
});

test("旋转后拖动进度条按画面方向预览，松手提交，取消恢复原进度", async () => {
  const document = new Element(), window = new Element();
  const el = id => document.querySelector(id);
  document.getElementById = el;
  document.body = new Element();
  document.createElement = () => Object.assign(new Element(), {
    showModal() {}, remove() {}, replaceWith() {}
  });
  const stage = el("stage"), seek = el("inline-seek");
  stage.getBoundingClientRect = () => ({height:180});
  stage.replaceWith = () => {};
  seek.getBoundingClientRect = () => ({top:20, bottom:420, height:400, left:10, width:200});
  const video = Object.assign(el("screen"), {canvas:{}, duration:100, currentTime:30, paused:true});
  const direction = {angle:90, dispose() {}};
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountTransport",
    {document,window,mountArt,watchPlayerDirection:()=>direction,setTimeout,clearTimeout});
  let saves = 0;
  const controls = mount(video, () => {}, () => true, () => saves++, false);
  controls.ready();
  await el("inline-full").onclick();
  const touch = {button:0, isPrimary:true, pointerId:1, clientX:110, clientY:120, preventDefault() {}};
  for (const [angle,value] of [[90,75],[-90,25],[0,50]]) {
    direction.angle = angle;
    video.currentTime = 30;
    seek.onpointerdown(touch);
    seek.onpointermove({...touch, clientY:320});
    controls.progress();
    assert.equal(Number(seek.value),value);
    assert.equal(video.currentTime,30);
    seek.onpointerup({...touch, clientY:320});
    assert.equal(video.currentTime,value);
    seek.onpointerdown({...touch,clientX:170,clientY:140});
    seek.onpointercancel(touch);
    assert.equal(Number(seek.value),value);
  }
  assert.equal(saves,3);
  controls.dispose();
});

test("iPhone 分片遇到临时错误最多补两次，取消、授权错误和范围结束不重试", async () => {
  let response, cancelled = 0;
  const InlineMovie = vm.runInNewContext(readFileSync(join(www, "inline.js"), "utf8") + "\nInlineMovie",
    {EventTarget, fetch: async () => response});
  const url = "https://nas.invalid/api/hls/private/2";
  for (const status of [200, 206, 416]) {
    response = {ok:status < 300, status};
    assert.equal(await InlineMovie.fetchHls(url), response);
  }
  for (const status of [502, 503, 504, 403, 410, 404]) {
    response = {ok:false, status, body:{async cancel() {cancelled++;}}};
    await assert.rejects(InlineMovie.fetchHls(url), error => {
      assert.equal(error.status, status);
      assert.doesNotMatch(error.message, /nas\.invalid|private/);
      assert.deepEqual([1,2,3].map(n => InlineMovie.retryDelay(n, error)),
        status >= 500 ? [.4,1,null] : [null,null,null]);
      return true;
    });
  }
  assert.equal(cancelled, 6);
  assert.equal(InlineMovie.retryDelay(1, {name:"AbortError"}), null);
});

test("iPhone 取片时会话过期只重新获取一次，失败提示不泄露播放路径", async () => {
  const document = new Element();
  const el = id => document.querySelector(id);
  document.getElementById = el;
  document.createElement = () => new Element();
  Object.assign(el("play-line"), {options:[], selectedOptions:[], value:"auto"});
  const {InlineMovie, InlinePlaybackError} = vm.runInNewContext(
    readFileSync(join(www, "inline.js"), "utf8") + "\n({InlineMovie, InlinePlaybackError})",
    {EventTarget, fetch:async () => ({ok:false, status:403})});
  const surface = el("play-start");
  surface.getBoundingClientRect = () => ({left:0, width:300});
  el("inline-seek").style.setProperty = () => {};
  const video = el("screen");
  Object.assign(video, {paused:true, ctx:{suspend:async()=>{}}, pause(){}, clear(){},
    async open(url,hls) {assert.ok(hls); await InlineMovie.fetchHls(url);}});
  const context = {InlineMovie:class {static limitation(){return "";} constructor(){return video;}},
    InlinePlaybackError, document, mountArt, navigator:{userAgent:"iPhone"},
    window:{addEventListener(){},removeEventListener(){}},setTimeout,clearTimeout};
  const mount = vm.runInNewContext(readFileSync(join(www,"player.js"),"utf8") + "\nmountPlayer",context);
  let plays = 0, releases = 0;
  const dispose = mount({id:1,total:1}, async path => {
    if (path === "/release") {releases++; return;}
    return {kind:"hls",path:"/hls/private" + ++plays + "/0.m3u8",line:"main"};
  }, "https://nas.invalid/api", true);
  await new Promise(setImmediate);
  assert.equal(plays, 2);
  assert.equal(releases, 2);
  assert.match(el("play-message").textContent, /403.*重试/);
  assert.doesNotMatch(el("play-message").textContent, /private|nas\.invalid/);
  dispose();
});

test("单击显隐控件、双击播放暂停、长按下滑锁定和上滑解锁，强制全屏仅退出一次", async () => {
  const document = new Element();
  const el = id => document.querySelector(id);
  document.getElementById = el;
  document.createElement = () => new Element();
  document.removeEventListener = () => {};
  Object.assign(el("play-line"), {options: [], selectedOptions: [], value: "auto"});
  el("inline-seek").style.setProperty = () => {};
  const video = el("screen"), surface = el("play-start");
  surface.getBoundingClientRect = () => ({left: 0, width: 300});
  let calls = 0, exits = 0, enter = 0, hold, singleTap;
  Object.assign(video, {
    paused: true, duration: 120, currentTime: 0, ctx:{suspend:async()=>{}},
    open: async()=>{}, clear() {},
    pause() { this.paused = true; }, load() {}, removeAttribute() {}, removeEventListener() {},
    play() { calls++; this.paused = false; return Promise.resolve(); },
    webkitEnterFullscreen() { enter++; }, webkitExitFullscreen() { exits++; }
  });
  const mount = vm.runInNewContext(readFileSync(join(www, "player.js"), "utf8") + "\nmountPlayer",
    {document, mountArt, InlineMovie: class {static limitation() {return "";} constructor() {return video;}}, window: {addEventListener(){}, removeEventListener(){}},
     setTimeout(fn, ms) { if (ms === 400) hold = fn; if (ms === 380) singleTap = fn; if (ms === 2700) fade = fn; }, clearTimeout() {},
     Audio: class { constructor() { throw Error("unexpected second stream"); } },
     navigator: {userAgent: "iPhone"}});
  let fade;
  const dispose = mount({id: 1, total: 2}, async () => ({kind:"local", path:"/demo"}), "", true);
  await new Promise(setImmediate);
  video.onloadedmetadata();
  assert.equal(calls, 1);
  assert.equal(enter, 0);
  assert.equal(video.playsInline, true);
  assert.equal(video.controls, false);
  surface.onclick();
  assert.equal(video.paused, true);
  surface.onclick();
  assert.equal(video.paused, false);
  const touch = {button:0, isPrimary:true, pointerId:1, clientX:280, clientY:90};
  const stage = el("stage");
  video.onplaying();
  for (const clientX of [150, 15, 280]) {
    fade();
    assert.ok(stage.classList.contains("quiet"));
    surface.onpointerdown({...touch, clientX});
    stage.events.focusin({target:surface});
    surface.onpointerup({...touch, clientX});
    surface.onclick({detail:1});
    singleTap();
    assert.equal(stage.classList.contains("quiet"), false);
    assert.equal(video.paused, false);
  }
  surface.onpointerdown(touch);
  surface.onpointerup(touch);
  surface.onclick({detail:1});
  singleTap();
  assert.equal(stage.classList.contains("quiet"),true);
  assert.equal(video.paused,false);
  video.playbackRate = 1.25;
  surface.onpointerdown(touch);
  hold();
  assert.equal(video.playbackRate, 2);
  surface.onpointerup(touch);
  surface.onclick({detail:1});
  assert.equal(video.playbackRate, 1.25);
  assert.equal(video.paused, false);
  surface.onpointerdown(touch);
  hold();
  surface.onpointercancel();
  assert.equal(video.playbackRate, 1.25);
  assert.equal(stage.classList.contains("boosting"), false);
  const center = {...touch, pointerType:"touch", clientX:150};
  // Touch clients can send a compatibility click and a native dblclick as well.
  for (const offset of [0, 1000]) {
    for (const timeStamp of [offset, offset + 320]) {
      surface.onpointerdown({...center,timeStamp});
      surface.onpointerup({...center,timeStamp:timeStamp+20,clientX:161});
      surface.onclick({detail:0,timeStamp:timeStamp+30});
    }
    surface.ondblclick({timeStamp:offset+360,preventDefault(){},stopPropagation(){}});
    assert.equal(video.paused,offset === 0);
  }
  surface.onpointerdown(center);
  hold();
  surface.onpointermove({...center,clientY:150});
  surface.onpointerup({...center,clientY:150});
  assert.equal(video.playbackRate,2);
  assert.match(el("boost-action").textContent,/上滑解锁/);
  surface.onpointerdown(center);
  surface.onpointerup({...center,clientY:25});
  assert.equal(video.playbackRate,1.25);
  assert.equal(stage.classList.contains("boosting"),false);
  for (const original of [0.75, 1.25, 2, 2.5, 3]) {
    video.playbackRate = original;
    surface.onpointerdown(center);
    hold();
    assert.equal(video.playbackRate, original < 2 ? 2 : 3);
    assert.equal(stage.classList.contains("boosting"), true);
    assert.equal(el("boost-rate").textContent, original < 2 ? "2.0X" : "3.0X");
    surface.onpointerup(center);
    assert.equal(stage.classList.contains("boosting"), false);
    surface.onclick({detail:1});
    assert.equal(video.playbackRate, original);
    assert.equal(video.paused,false);
  }
  video.currentTime = 60;
  surface.onpointerdown(center);
  surface.onpointermove({...center,clientX:225});
  assert.equal(Number(el("inline-seek").value),90);
  assert.equal(video.currentTime,60);
  surface.onpointercancel();
  assert.equal(Number(el("inline-seek").value),60);
  surface.onpointerdown(center);
  surface.onpointerup({...center,clientX:75});
  assert.equal(video.currentTime,30);
  surface.onclick({detail:1});
  assert.equal(video.paused,false);
  surface.onpointerdown(touch);
  video.currentTime = 30;
  surface.onpointermove({...touch, clientX:130});
  surface.onpointerup(touch);
  assert.equal(video.currentTime, 0);
  assert.equal(enter, 0);
  for (const clientX of [280,150,20]) {
    fade();
    const tap = {...touch, pointerType:"touch",clientX};
    for (const paused of [true,false]) {
      for (let i=0; i<2; i++) {
        surface.onpointerdown(tap);
        surface.onpointerup(tap);
        surface.onclick({detail:1});
      }
      assert.equal(video.paused,paused);
      assert.equal(video.currentTime,0);
    }
  }
  const key = key => el("stage").events.keydown({key,target:surface,preventDefault(){}});
  key("l");
  assert.equal(video.currentTime,10);
  key("j");
  assert.equal(video.currentTime,0);
  key("k");
  assert.equal(video.paused,true);
  el("play-line").onchange();
  await new Promise(setImmediate);
  video.onloadedmetadata();
  assert.equal(video.paused,true);
  el("next-ep").onclick();
  await new Promise(setImmediate);
  assert.equal(el("playing-ep").textContent,"第 2 集");
  assert.equal(el("next-ep").disabled,true);
  el("prev-ep").onclick();
  await new Promise(setImmediate);
  assert.equal(el("playing-ep").textContent,"第 1 集");
  const fullscreen = () => video.events.webkitbeginfullscreen({type:"webkitbeginfullscreen"});
  fullscreen();
  fullscreen();
  assert.equal(exits, 1);
  assert.match(el("play-message").textContent, /全屏/);
  await el("inline-full").onclick();
  assert.equal(enter, 1);
  fullscreen();
  assert.equal(exits, 1);
  dispose();
});

test("iPhone 缺少视频解码环境时，不调用原生播放或全屏，直到手动点全屏", async () => {
  const document = new Element();
  const el = id => document.querySelector(id);
  document.getElementById = el;
  document.createElement = () => new Element();
  el("inline-seek").style.setProperty = () => {};
  Object.assign(el("play-line"), {options: [], selectedOptions: [], value: "auto"});
  const actions = [];
  const video = Object.assign(el("screen"), {
    paused: true, currentTime: 0, duration: 10,
    pause() {}, load() {}, removeAttribute() {},
    async play() {actions.push("play");},
    webkitEnterFullscreen() {actions.push("full");}
  });
  const window = new Element();
  window.isSecureContext = false;
  const ctx = vm.createContext({document, window, mountArt, navigator:{userAgent:"iPhone Mobile Safari"},
    EventTarget, Event, setTimeout, clearTimeout});
  const run = file => vm.runInContext(readFileSync(join(www,file),"utf8"),ctx);
  run("inline.js");
  run("player.js");
  const dispose = ctx.mountPlayer({id:1,total:1},async()=>({kind:"local",path:"/demo"}),"",true);
  await new Promise(setImmediate);
  video.onloadedmetadata();
  assert.deepEqual(actions,[]);
  assert.match(el("play-message").textContent,/HTTPS/);
  assert.equal(el("play-start").hidden,true);
  await el("inline-full").onclick();
  assert.deepEqual(actions,["full","play"]);
  dispose();
});

test("iPhone 独立播放器在页面绘制，清理时停止音频并回收缓冲", async () => {
  const draws = [];
  const canvas = {getContext:()=>({drawImage:src=>draws.push(src.width)})};
  const window = {isSecureContext:true,VideoDecoder:class {}};
  const audio = {currentTime:10,state:"running"};
  const document = {createElement:tag=>{assert.equal(tag,"canvas");return canvas;}};
  const Movie = vm.runInNewContext(readFileSync(join(www,"inline.js"),"utf8")+"\nInlineMovie",
    {window,document,EventTarget,Event,requestAnimationFrame(){},cancelAnimationFrame(){},
     navigator:{userAgent:"iPhone Mobile"}});
  Movie.context = audio;
  assert.equal(Movie.enabled(),true);
  assert.equal(Movie.limitation(),"");
  const player = new Movie({replaceWith(el){assert.equal(el,canvas);}});
  player.duration = 2;
  player.picture = {};
  player.audioDone = player.videoDone = true;
  player.pictures = [{time:0,canvas:{width:48,height:85}}];
  await player.play();
  assert.deepEqual(draws,[48]);
  audio.currentTime += .25;
  player.tick();
  assert.equal(player.currentTime,.25);
  const changes = [];
  player.addEventListener("ratechange",()=>changes.push(player.playbackRate));
  player.playbackRate = 2;
  player.tick();
  audio.currentTime += .25;
  player.tick();
  assert.equal(player.currentTime,.75);
  player.playbackRate = 1;
  assert.deepEqual(changes,[2,1]);
  player.pause();
  assert.equal(player.paused,true);
  let stopped = false;
  player.nodes.add({stop(){stopped=true;}});
  player.clear();
  assert.ok(stopped);
  assert.equal(player.pictures.length,0);
  assert.equal(player.currentTime,0);
});

test("官网首页没有轮播时直接展示栏目，标签可以发起搜索", async () => {
  const { $, take } = homeApp();
  await take("/home")(homeData([{id:4}], {featured:[],tags:["旅行"]}));
  assert.equal($("spotlight").hidden,true);
  assert.equal(firstGrid($).children[0].dataset.series,4);
  $("hot-tags").children[0].onclick();
  await take("/search?q="+encodeURIComponent("旅行")+"&page=1")({items:[{id:5}]});
  assert.equal($("home-feed").hidden,true);
  assert.equal($("search-results").children[0].dataset.series,5);
});

test("备用列表先显示新剧，迟到的补充栏目不会覆盖搜索结果", async () => {
  const { $, take } = homeApp();
  await take("/home")(homeData([{id:1,title:"新剧",tags:["都市"]}], {source:"catalog"}));
  assert.equal(firstGrid($).children[0].dataset.series,1);
  $("hot-tags").children[0].onclick();
  await take("/rank?type=hot")([{id:2}]);
  await take("/rank?type=recommend")([]);
  await take("/topics")([{title:"专题",slug:"demo"}]);
  await take("/module?key=original&page=1&sort=new")({items:[]});
  assert.equal($("home-feed").hidden,true);
  assert.equal($("home-sections").children.length,0);
  assert.equal($("search-input").value,"都市");
});

test("推荐底栏和栏目快捷栏共享返回记录，回到起点后都隐藏返回", async () => {
  assert.match(html, /id="reel-nav"[^>]*>\s*<button id="reel-back" hidden/);
  assert.match(html, /id="home-tools"[^>]*>\s*<button [^>]*id="page-back" hidden/);
  const { $, tab, take, document } = homeApp({mobile:true});
  await take("/home")(homeData([{id:1}]));
  document.documentElement.scrollTop = 356;
  tab("reels");
  assert.equal($("reel-back").hidden,false);
  $("reel-back").fire();
  await new Promise(setImmediate);
  assert.equal(document.documentElement.scrollTop,356);
  assert.equal($("page-back").hidden,false);
  $("page-back").fire();
  assert.equal($("page-back").hidden,true);
  assert.equal($("reel-back").hidden,true);
});

test("手机底栏与桌面导航由各栏目共享，个人页可返回已下载", async () => {
  assert.match(html.split("</section>").at(-1), /id="reel-nav".*aria-label="底部导航"/);
  assert.match(html.split("</header>")[0], /id="home-tools".*aria-label="页面快捷操作"/);
  const { $, take } = app({mobile:true});
  $("disk-btn").fire();
  await take("/downloaded")([]);
  assert.ok(!$("home-tools").hidden);
  $("recently-seen").fire();
  await new Promise(setImmediate);
  await take("/personal/history?page=1")({items:[],total:0,pages:1,page:1});
  assert.ok(!$("home-tools").hidden);
  $("page-back").fire();
  assert.equal($("panel-search").dataset.mode,"disk");
});

test("index.html 入口首次连接失败或首页为空时自动恢复", async () => {
  const { $, take, advance } = homeApp({pathname:"/hg/index.html"});
  await take("/home")(null,"网关启动中",503);
  assert.match($("search-results").innerHTML,/自动重试/);
  await advance(750);
  await take("/home")({sections:[]});
  await advance(10250);
  await take("/home")(homeData([{id:42,title:"重连成功"}]));
  assert.equal($("home-feed").hidden,false);
  assert.equal($("search-results").dataset.loaded,"1");
});

test("自动重试有次数上限，恢复可见时只重新请求失败的首页", async () => {
  const { $, take, advance, requests, document } = homeApp();
  for (const delay of [750,10250,10250]) {
    await take("/home")(null,"未连通",400);
    await advance(delay);
  }
  assert.match($("search-results").innerHTML,/重新加载/);
  assert.ok(!requests.some(r=>r.url.endsWith("/home")));
  document.fire("visibilitychange");
  await take("/home")(homeData([{id:20}]));
  document.fire("visibilitychange");
  assert.ok(!requests.some(r=>r.url.endsWith("/home")));
});

test("离开首页、手动刷新或无权限时取消自动重试", async () => {
  for (const action of ["leave","refresh","forbidden"]) {
    const { $, take, advance, requests, tab } = homeApp();
    await take("/home")(null,"失败",action === "forbidden" ? 403 : 502);
    if (action === "leave") tab("topics");
    if (action === "refresh") {
      $("refresh-status").fire();
      await take("/home")(homeData([{id:31}]));
    }
    await advance(750);
    assert.ok(!requests.some(r=>r.url.endsWith("/home")),action);
  }
});

test("1.2.1202 未提供实时查询凭据时可选择目录，保留未同步前的设置", async () => {
  let picked = "/video-other";
  const { $, take, tab, form } = app({FnAccess:{pick:async () => [picked]}});
  const startup = {access_mode:"startup", system_version:"1.2.1202", picker_supported:true,
    output_dir:"/default", allowed_roots:["/default","/video"]};
  tab("settings");
  await take("/settings")(startup);
  $("storage-refresh").fire();
  await take("/storage")(startup);
  assert.equal($("storage-pick").hidden,false);
  assert.match($("storage-note").textContent,/1.2.1202.*启动时/);
  const pick = async () => {
    $("storage-pick").fire();
    await new Promise(setImmediate);
    await take("/storage")(startup);
  };
  await pick();
  assert.equal(form.elements.output_dir.value,"/default");
  assert.match($("storage-note").textContent,/暂未同步.*重启飞牛黄果/);
  picked = "/video/../private";
  await pick();
  assert.equal(form.elements.output_dir.value,"/default");
  picked = "/video/剧集";
  await pick();
  assert.equal(form.elements.output_dir.value,picked);
  $("storage-refresh").fire();
  await take("/storage")({...startup, access_mode:"unavailable", allowed_roots:["/default"]});
  assert.equal(form.elements.output_dir.value,picked);
  assert.match($("storage-note").textContent,/暂时无法查询/);
  assert.equal($("storage-pick").hidden,false);
});

test("手动刷新等待首页分区，失败时提示，已下载重新扫描且保留输入", async () => {
  const { $, take } = homeApp();
  await take("/home")(homeData([{id:2}]));
  const button = $("refresh-status");
  button.fire();
  assert.equal(button.disabled,true);
  await take("/home")(homeData([{id:51,title:"新推荐"}], {source:"catalog"}));
  await take("/rank?type=hot")([{id:57}]);
  await take("/rank?type=recommend")([]);
  await take("/topics")([]);
  assert.equal(button.disabled,true);
  await take("/module?key=original&page=1&sort=new")(null,"失败");
  assert.match($("toast").textContent,/部分栏目/);
  assert.equal(button.disabled,false);
  $("disk-btn").fire();
  await take("/downloaded")([]);
  $("search-input").value="未提交";
  button.fire();
  await take("/downloaded")([{id:52,disk:true,title:"新增本地"}]);
  assert.equal($("search-input").value,"未提交");
  assert.match($("search-results").children[0].innerHTML,/新增本地/);
  assert.equal($("toast").textContent,"已刷新");
});

test("刷新停留在当前专题，切换页面后忽略旧请求", async () => {
  const { $, take, tab } = app();
  tab("topics");
  await take("/topics")([{slug:"day",title:"今日"}]);
  $("topics-results").children[0].fire();
  await take("/topic?slug=day&page=1")([]);
  $("refresh-status").fire();
  const late=take("/topic?slug=day&page=1");
  tab("jobs");
  assert.equal($("refresh-status").disabled,false);
  await late(null,"迟到的错误");
  assert.doesNotMatch($("toast").textContent,/刷新失败/);
});

test("官网首页按设备选轮播，滑动后不误开详情，方向键可以切回", async () => {
  const phone = homeApp({mobile:true}), pc = homeApp();
  const picks = [{id:1,title:"桌面",banner:"wide.jpg"},{id:2,title:"下一部"}];
  const data = homeData(picks,{mobile_featured:[{id:3,title:"手机",mobile_banner:"phone.jpg"},picks[0]]});
  await pc.take("/home")(data);
  await phone.take("/home")(data);
  assert.match(pc.$("feature-cover").innerHTML,/wide\.jpg/);
  assert.match(phone.$("feature-cover").innerHTML,/phone\.jpg/);
  const hero = phone.$("spotlight");
  hero.events.touchstart({touches:[{clientX:240,clientY:130}]});
  hero.events.touchend({changedTouches:[{clientX:35,clientY:138}]});
  assert.equal(phone.$("feature-title").textContent,"桌面");
  phone.$("feature-play").onclick();
  assert.ok(!phone.requests.some(req => req.url.includes("/detail?")));
  hero.events.keydown({key:"ArrowLeft",preventDefault(){}});
  assert.equal(phone.$("feature-title").textContent,"手机");
});

test("新片和热播角标遵循卡片本身，保留热度与设备范围", async () => {
  const { $, take } = homeApp();
  await take("/home")(homeData([{id:8,title:"星空",is_new:false,is_original:true,is_hot:true,
    visibility:"desktop",heat_label:"23.4w",tags:["旅行","风景"]}]));
  const card = firstGrid($).children[0];
  assert.equal(card.dataset.visibility,"desktop");
  assert.doesNotMatch(card.innerHTML,/flag-new/);
  assert.match(card.innerHTML,/flag-original.*flag-hot/);
  assert.match(card.innerHTML,/23\.4w/);
  assert.match(card.innerHTML,/旅行.*风景/);
});

test("站点标签、更多推荐和全部上新打开各自的栏目", async () => {
  const { $, take, tab } = homeApp();
  const items = [{id:1,title:"片名"}];
  await take("/home")(homeData(items,{tags:["旅行"],tag_slugs:{"旅行":"trip"},
    sections:[{kind:"video",title:"精选推荐",target:"recommend",items},
              {kind:"video",title:"最近上新",target:"latest",items}]}));
  $("hot-tags").children[0].onclick();
  await take("/catalog?key=tag&page=1&slug=trip")({items});
  for (const [i,key] of ["recommend","newest"].entries()) {
    tab("search");
    $("home-sections").children[i].children[0].children[1].onclick();
    await take("/catalog?key="+key+"&page=1")({items,pagination:{pages:2}});
    $("module-pages").children.at(-1).onclick();
    await take("/catalog?key="+key+"&page=2")({items:[{id:42,title:"第二页"}]});
    assert.equal($("module-results").children[0].dataset.series,42);
  }
});

test("从任务页搜索后切换排序，迟到的综合结果无法覆盖最新列表", async () => {
  const { $, take, tab } = app();
  tab("jobs");
  $("search-input").value="AI";
  $("search-btn").fire();
  const delayed = take("/search?q=AI&page=1");
  $("search-tabs").children.at(-1).children[1].onclick();
  await take("/search?q=AI&page=1&view=new")({items:[{id:6,title:"最新"}]});
  await delayed({items:[{id:5,title:"综合"}]});
  assert.equal($("search-results").children[0].dataset.series,6);
  assert.equal($("panel-search").dataset.mode,"query");
  assert.equal($("spotlight").hidden,true);
});
