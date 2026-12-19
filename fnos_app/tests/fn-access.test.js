"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const {join} = require("node:path");
const {readFileSync} = require("node:fs");
const {webcrypto} = require("node:crypto");

const source = name => readFileSync(join(__dirname,"../huangguo/app/www",name),"utf8");
const bridge = source("fn-access.js").replace('import("./trim-app.mjs?v=0.7.0")','Promise.resolve({TrimApp})');
const origin = "https://nas.example";
const tick = () => new Promise(setImmediate);

function host(standalone=false) {
  const pending = new Map(), listeners = new Map(), routes = [];
  const sdk = {
    async ready() { this.isStandaloneWeb = standalone; },
    async openAppAuth(method,params,opts) { routes.push({method,...params,...opts}); },
    async pickSharedFile() { return {code:0,data:["/vol1/剧 集","/vol1/剧 集"]}; },
  };
  const popup = {closed:false,close() { this.closed = true; }};
  const window = {
    open(url,target) { popup.target = target; return popup; },
    addEventListener(name,fn) { listeners.set(name,fn); },
    removeEventListener(name,fn) { if (listeners.get(name)===fn) listeners.delete(name); },
  };
  function add(fn,ms) { pending.set(ms,fn); return ms; }
  const clear = ms => pending.delete(ms);
  vm.runInNewContext(bridge,{
    TrimApp:class {constructor() { return sdk; }}, window, location:{origin}, URL, crypto:webcrypto,
    document:{currentScript:{src:origin+"/app/huangguo/fn-access.js?v=0.0.2"}},
    setInterval:add, clearInterval:clear, setTimeout:add, clearTimeout:clear,
  });
  function reply(result,overrides={}) {
    listeners.get("message")({origin, source:popup, data:{type:"huangguo:folder",result:{...routes.at(-1),...result}}, ...overrides});
  }
  return {api:window.FnAccess, sdk, window, popup, routes, reply, pending, listeners};
}

test("飞牛宿主仅在点击时授权，目录去重，设置可直达", async () => {
  const {api,sdk} = host();
  let calls = 0;
  const shared = sdk.pickSharedFile;
  sdk.pickSharedFile = args => { ++calls; assert.equal(args.creatable,true); return shared(); };
  sdk.openAppSetting = async () => { ++calls; };
  assert.equal(await api.prepare(),true);
  assert.equal(calls,0);
  assert.deepEqual(Array.from(await api.pick()),["/vol1/剧 集"]);
  await api.settings();
  assert.equal(calls,2);
});

test("取消、拒绝、无效路径与缺少宿主接口时不接受目录", async () => {
  const {api,sdk} = host();
  for (const result of [undefined,{code:0,data:[]},{code:1,msg:"已取消"}]) {
    sdk.pickSharedFile = async () => result;
    assert.equal((await api.pick()).length,0);
  }
  sdk.pickSharedFile = async () => ({code:1,msg:"仅管理员可进行此操作",data:["/vol1/拒绝"]});
  await assert.rejects(api.pick(),/管理员/);
  sdk.pickSharedFile = async () => ({code:0,data:["relative"]});
  await assert.rejects(api.pick(),/有效目录/);
  sdk.pickSharedFile = undefined;
  await assert.rejects(api.pick(),/应用设置/);
});

test("独立浏览器校验来源、窗口、应用、方法与 state，并清理监听", async () => {
  const {api,routes,reply,popup,pending,listeners} = host(true);
  const chosen = api.pick();
  await tick();
  const route = routes[0];
  assert.equal(route.target,popup.target);
  assert.equal(route.method,"pickSharedFile");
  assert.equal(route.redirectUri,"/app/huangguo/fn-callback.html");
  assert.match(route.state,/^[a-f0-9]{32}$/);
  await assert.rejects(api.pick(),/先完成/);
  reply({status:"cancel"},{origin:"https://other.example"});
  reply({status:"cancel"},{source:{}});
  for (const invalid of [{state:""},{method:"pickUserFile"},{appName:"other"}]) reply({status:"cancel",...invalid});
  reply({status:"success",path:["/vol2/下载"]});
  assert.deepEqual(Array.from(await chosen),["/vol2/下载"]);
  assert.equal(popup.closed,true);
  assert.equal(pending.size+listeners.size,0);
  await assert.rejects(api.settings(),/应用设置/);
});

test("授权窗口拦截、关闭、取消、超时与权限不足可以恢复", async () => {
  const {api,window,popup,reply,pending,listeners,routes} = host(true);
  const open = window.open;
  window.open = () => null;
  await assert.rejects(api.pick(),/拦截/);
  window.open = open;
  let p = api.pick(); await tick();
  popup.close(); pending.get(600)();
  assert.equal((await p).length,0);
  p = api.pick(); await tick();
  reply({status:"cancel"});
  assert.equal((await p).length,0);
  p = api.pick(); await tick();
  pending.get(180000)();
  await assert.rejects(p,/超时/);
  p = api.pick(); await tick();
  reply({status:"error",error:"access_denied"});
  await assert.rejects(p,/管理员/);
  assert.equal(new Set(routes.map(r=>r.state)).size,4);
  assert.equal(pending.size+listeners.size,0);
});

test("同源回调使用 SDK 解析，只通知原窗口并清除 URL 参数", () => {
  const script = source("fn-callback.js").split("\n").slice(1).join("\n");
  let delivered, cleared;
  const result = {appName:"huangguo",method:"pickSharedFile",state:"a".repeat(32),status:"success",path:["/vol1/片库"]};
  const ctx = {
    document:{getElementById:() => ({})},
    history:{replaceState:(_,__,url) => {cleared=url;}},
    location:{origin,pathname:"/app/huangguo/fn-callback.html"},
    window:{opener:{postMessage:(message,target)=>{delivered={message,target};}}},
    TrimApp:class { parseAppAuthCallback() { return result; } },
  };
  vm.runInNewContext(script,{...ctx});
  assert.equal(cleared,ctx.location.pathname);
  assert.equal(delivered.target,origin);
  assert.equal(delivered.message.result,result);
  delivered=null;
  result.state="wrong";
  vm.runInNewContext(script,{...ctx});
  assert.equal(delivered,null);
});
