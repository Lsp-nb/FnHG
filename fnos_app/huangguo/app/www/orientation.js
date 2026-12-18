"use strict";

// A phone may turn without resizing its embedded web view. Only the iPhone
// canvas dialog needs compensation. Never infer device posture from the film.
function phoneTurn(beta, gamma) {
  if (!Number.isFinite(beta) || !Number.isFinite(gamma)) return null;
  const rad = Math.PI / 180;
  // Project world up onto the phone axes. Gamma alone flips sign past vertical.
  const right = -Math.cos(beta * rad) * Math.sin(gamma * rad);
  const top = Math.sin(beta * rad);
  if (Math.abs(right) > .58 && Math.abs(right) > Math.abs(top) + .2) return right > 0 ? 90 : -90;
  if (top > .58 && top > Math.abs(right) + .2) return 0;
  return null; // Flat, inverted or near a diagonal: keep the last stable view.
}

let rotationPreference = "auto";
let orientationPermission;

function watchPlayerDirection(stage, changed) {
  const rotate = stage.querySelector("#wide-rotate");
  const panel = stage.querySelector("#rotation-panel");
  const status = panel.querySelector('[role="status"]');
  const choices = panel.querySelectorAll("button");
  const viewport = window.matchMedia("(orientation: portrait)");
  let active = true, mode = rotationPreference, angle = 0;
  let candidate = null, settle, timeout, received = false, generation = 0;

  function apply(value) {
    if (angle === value) return;
    angle = value;
    if (angle) stage.dataset.turn = String(angle);
    else delete stage.dataset.turn;
    changed();
  }
  function showMenu(open) {
    panel.hidden = !open;
    rotate.setAttribute("aria-expanded", String(open));
    changed();
  }
  function report(message, manual = false) {
    status.textContent = message;
    rotate.classList.toggle("manual", manual);
  }
  function clearCandidate() {
    clearTimeout(settle);
    candidate = null;
  }
  function measure(event) {
    if (!active || mode !== "auto" || !viewport.matches || document.hidden) return;
    if (!Number.isFinite(event.beta) || !Number.isFinite(event.gamma)) return;
    if (!received) {
      received = true;
      clearTimeout(timeout);
      report("已开启方向感应，平放时保持原方向");
    }
    const next = phoneTurn(event.beta, event.gamma);
    if (next === candidate) return;
    clearCandidate();
    if (next === null || next === angle) return;
    candidate = next;
    settle = setTimeout(() => {
      candidate = null;
      if (active && mode === "auto" && viewport.matches && !document.hidden) apply(next);
    }, 320);
  }
  function stop() {
    generation++;
    window.removeEventListener("deviceorientation", measure);
    clearCandidate();
    clearTimeout(timeout);
  }
  async function sync(userGesture = false) {
    stop();
    const request = generation;
    if (!viewport.matches) {
      // The host rotated the whole web view. Do not turn a second time.
      apply(0);
      showMenu(false);
      return;
    }
    if (document.hidden) return;
    if (mode !== "auto") {
      apply({left:-90, right:90, system:0}[mode]);
      report(mode === "system" ? "仅随窗口旋转，不使用方向感应" : "已手动调整，选择自动感应可恢复");
      return;
    }
    const sensor = window.DeviceOrientationEvent;
    if (!window.isSecureContext || !sensor) {
      report("当前环境不支持感应，请手动选择横屏", true);
      return;
    }
    if (typeof sensor.requestPermission === "function") {
      // Only invoke the iOS prompt directly from a full-screen or auto tap.
      if (!orientationPermission && userGesture) {
        try {
          orientationPermission = sensor.requestPermission().catch(() => "denied");
        } catch { orientationPermission = Promise.resolve("denied"); }
      }
      if (!orientationPermission) {
        report("点自动感应以授权，或手动选择横屏", true);
        return;
      }
      report("等待方向感应授权");
      const granted = await orientationPermission;
      if (!active || request !== generation) return;
      if (granted !== "granted") {
        report("未获方向权限，可手动选择横屏", true);
        return;
      }
    }
    received = false;
    report("正在检测手机方向");
    window.addEventListener("deviceorientation", measure);
    timeout = setTimeout(() => report("未收到方向信号，可手动选择横屏", true), 1800);
  }
  function select(modeName, retry = false) {
    mode = modeName;
    if (mode === "system" || mode === "auto") rotationPreference = mode;
    if (retry && mode === "auto") {
      apply(0);
      orientationPermission = undefined;
    }
    for (const choice of choices) choice.setAttribute("aria-pressed", String(choice.dataset.mode === mode));
    sync(true);
  }
  rotate.onclick = () => showMenu(true);
  panel.onclick = event => {
    const selected = event.target.dataset.mode;
    if (selected) select(selected, true);
    if (selected || event.target === panel) showMenu(false);
  };
  function onChange() { sync(); }
  viewport.addEventListener("change", onChange);
  document.addEventListener("visibilitychange", onChange);
  select(mode);
  return {
    get angle() { return angle; },
    get menuOpen() { return !panel.hidden; },
    closeMenu() { showMenu(false); },
    dispose() {
      active = false;
      stop();
      viewport.removeEventListener("change", onChange);
      document.removeEventListener("visibilitychange", onChange);
      panel.hidden = true;
      rotate.setAttribute("aria-expanded", "false");
      rotate.onclick = panel.onclick = null;
      delete stage.dataset.turn;
    }
  };
}
