(() => {
  "use strict";

  const appName = "huangguo", method = "pickSharedFile";
  const sidebarGroup = ["myFiles", "otherShare", "favorites", "team", "external", "remote"];
  const callback = new URL("fn-callback.html", document.currentScript.src);
  const manual = "请在飞牛应用中心 → 飞牛黄果 → 应用设置中操作。";
  const unavailable = "当前环境无法调用飞牛授权。" + manual;
  const timeout = "等待授权超时。如已授权，请刷新授权目录。";
  const denied = "仅飞牛管理员可以授权共享目录。";
  let loading, picking = false;

  async function timed(promise, ms, message) {
    let timer;
    try {
      return await Promise.race([promise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(message)), ms);
      })]);
    } finally { clearTimeout(timer); }
  }

  function connect() {
    if (!loading) {
      loading = timed(import("./trim-app.mjs?v=0.7.0").then(async ({TrimApp}) => {
        const sdk = new TrimApp({appName});
        // isStandaloneWeb is only accurate after host discovery.
        await sdk.ready();
        return sdk;
      }), 8000, unavailable).catch(() => {
        loading = null;
        throw new Error(unavailable);
      });
    }
    return loading;
  }

  function paths(data) {
    if (!Array.isArray(data) || !data.every(path => typeof path === "string" && path.startsWith("/"))) {
      throw new Error("飞牛未返回有效目录，请刷新授权目录。");
    }
    // These are selection hints only. The service separately queries fnOS for the grants.
    return [...new Set(data)];
  }

  async function inHost(sdk) {
    let result;
    try { result = await sdk.pickSharedFile({title:"选择下载目录", okText:"确认授权", sidebarGroup, creatable:true}); }
    catch (error) {
      if (error?.name === "AbortError") return [];
      throw new Error(unavailable);
    }
    if (!result || /^(取消|已取消|用户取消|cancel(ed|led)?)$/i.test(result.msg)) return [];
    if (result.code === 0) return paths(result.data);
    if (result.code === 1000001) throw new Error("请重新登录飞牛后再授权。");
    if (result.code === 1000701) throw new Error("所选目录不存在，请重新选择。");
    if (result.code === 1003201 || (result.code === 1 && String(result.msg).includes("管理员"))) throw new Error(denied);
    if (result.code === 1000002) throw new Error("请检查当前账号是否为管理员，以及应用的共享目录权限。");
    throw new Error(unavailable);
  }

  async function inBrowser(sdk) {
    const state = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
    // openAppAuth returns a URL, not a window handle. Reserve a named popup so we can
    // detect blocked windows and accept the response from this exact window only.
    const target = "hg-folder-" + state, features = "width=750,height=630";
    const popup = window.open("", target, features);
    if (!popup) throw new Error("浏览器拦截了授权窗口，请允许本站弹窗后重试。");
    let receive, check;
    try {
      const completion = new Promise((resolve, reject) => {
        receive = event => {
          if (event.origin !== location.origin || event.source !== popup || event.data?.type !== "huangguo:folder") return;
          const result = event.data.result;
          if (result?.state !== state || result.appName !== appName || result.method !== method) return;
          resolve(result);
        };
        window.addEventListener("message", receive);
        check = setInterval(() => { if (popup.closed) resolve({status:"cancel"}); }, 600);
        sdk.openAppAuth(method, {appName, sidebarGroup, state, redirectUri:callback.pathname}, {target, features})
          .catch(() => reject(new Error(unavailable)));
      });
      const result = await timed(completion, 180000, timeout);
      if (result.status === "cancel") return [];
      if (result.status === "success") return paths(result.path);
      throw new Error(result.error === "access_denied" ? denied : unavailable);
    } finally {
      clearInterval(check);
      window.removeEventListener("message", receive);
      popup.close();
    }
  }

  async function pick() {
    if (picking) throw new Error("请先完成当前目录授权。");
    picking = true;
    try {
      const sdk = await connect();
      return await (sdk.isStandaloneWeb ? inBrowser(sdk) : timed(inHost(sdk), 180000, timeout));
    } finally { picking = false; }
  }

  async function settings() {
    try {
      const sdk = await connect();
      if (!sdk.isStandaloneWeb) {
        const result = await timed(sdk.openAppSetting(), 10000, manual);
        if (result?.code == null || result.code === 0) return;
      }
    } catch { /* The host may not implement openAppSetting. */ }
    throw new Error(manual);
  }

  window.FnAccess = {pick, settings, prepare: () => connect().then(() => true, () => false)};
})();
