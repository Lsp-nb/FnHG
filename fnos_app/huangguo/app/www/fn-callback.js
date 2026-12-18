import {TrimApp} from "./trim-app.mjs?v=0.7.0";

const sdk = new TrimApp({appName:"huangguo"});
const result = sdk.parseAppAuthCallback(location.href);
const status = document.getElementById("status");
history.replaceState(null, "", location.pathname);

// The opener checks the nonce against the pending request before closing this window.
if (result.appName !== "huangguo" || result.method !== "pickSharedFile" || !/^[a-f0-9]{32}$/.test(result.state)) {
  status.textContent = "未能确认本次授权，请返回飞牛黄果重新选择目录。";
} else {
  if (result.status === "cancel") status.textContent = "已取消授权，可以关闭此页面。";
  if (result.status === "error") status.textContent = "未能完成授权，请使用飞牛管理员账号重试。";
  if (window.opener && !window.opener.closed) {
    window.opener.postMessage({type:"huangguo:folder", result}, location.origin);
  }
}
