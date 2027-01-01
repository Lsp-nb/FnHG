"use strict";

class InlinePlaybackError extends Error {}

// In the iPhone app the host may force every <video>.play() into AVKit.
// Keep decoding and presentation separate from the native player.
class InlineMovie extends EventTarget {
  // UrlSource retries rejected fetches, but a gateway HTTP error resolves normally.
  // Leave 416 to the reader, which uses it to detect the end of a range.
  static async fetchHls(url, options) {
    const response = await fetch(url, options);
    if (response.ok || response.status === 416) return response;
    response.body?.cancel().catch(() => {});
    const status = response.status;
    const message = status === 503 ? "播放连接繁忙" :
      status === 401 || status === 403 || status === 410 ? "播放授权已失效" : "视频分片加载失败";
    throw Object.assign(new InlinePlaybackError(message + "（HTTP " + status + "）"), {status});
  }
  static retryDelay(attempt, error) {
    if (error?.name === "AbortError") return null;
    if (error?.status && ![408, 500, 502, 503, 504].includes(error.status)) return null;
    return attempt === 1 ? .4 : attempt === 2 ? 1 : null;
  }
  static enabled() {
    return /iPhone|iPod/.test(navigator.userAgent);
  }
  static limitation() {
    if (!window.isSecureContext) return "页内解码需要 HTTPS，请改用安全连接或点右下角全屏。";
    if (!window.VideoDecoder || !InlineMovie.context) return "当前系统不支持页内解码，请更新系统或点右下角全屏。";
    return "";
  }
  static prepare() {
    const Audio = window.AudioContext || window.webkitAudioContext;
    if (Audio && !InlineMovie.context) {
      try { InlineMovie.context = new Audio(); } catch { /* Reported by limitation(). */ }
    }
  }
  static unlock() {
    InlineMovie.prepare();
    const ctx = InlineMovie.context;
    try {
      if (ctx && ctx.state !== "running") return ctx.resume().catch(()=>{});
    } catch { /* open() reports an unavailable context. */ }
  }
  constructor(element) {
    super();
    this.canvas = document.createElement("canvas");
    this.canvas.id = element.id;
    element.replaceWith(this.canvas);
    this.ctx = InlineMovie.context;
    this.paint = this.canvas.getContext("2d", {alpha:false});
    this.paused = true;
    this.rate = 1;
    this.serial = 0;
    this.nodes = new Set();
    this.sounds = [];
    this.clear();
  }
  notify(type) {
    this.dispatchEvent(new Event(type));
    this["on"+type]?.();
  }
  get videoHeight() { return this.canvas.height; }
  get videoWidth() { return this.canvas.width; }
  get currentTime() { return this.position; }
  set currentTime(t) {
    if (!this.picture || !Number.isFinite(t)) return;
    this.position = Math.max(0,Math.min(t,this.duration));
    this.ended = false;
    this.restart();
    this.notify("timeupdate");
  }
  get playbackRate() { return this.rate; }
  set playbackRate(rate) {
    if (rate === this.rate) return;
    this.rate = rate;
    this.unschedule();
    this.notify("ratechange");
  }
  get volume() { return this.level ?? 1; }
  set volume(value) {
    if (!Number.isFinite(value)) return;
    this.level = Math.max(0, Math.min(1, value));
    if (this.gain && !this.muted) this.gain.gain.value = this.level;
    this.notify("volumechange");
  }
  get muted() { return !!this.silent; }
  set muted(value) {
    this.silent = value;
    if (!value && this.ctx?.state !== "running") {
      // resume() can take several animation frames after the unmute gesture.
      this.resumeDeadline = performance.now() + 1000;
      InlineMovie.unlock();
    }
    if (this.gain) this.gain.gain.value = value ? 0 : this.volume;
    this.notify("volumechange");
  }
  unschedule() {
    for (const node of this.nodes) node.stop();
    this.nodes.clear();
    for (const part of this.sounds) part.queued = false;
    this.origin = null;
  }
  cancel() {
    this.serial++;
    cancelAnimationFrame(this.raf);
    this.unschedule();
    this.frames?.return().catch(()=>{});
    this.samples?.return().catch(()=>{});
    this.frames = this.samples = null;
    this.pictures = [];
    this.sounds = [];
  }
  clear() {
    this.cancel();
    this.input?.dispose();
    this.gain?.disconnect();
    this.gain = this.input = this.picture = this.sound = null;
    this.lastUpdate = 0;
    this.position = 0;
    this.duration = NaN;
    this.paused = true;
    this.ended = false;
    this.canvas.width = this.canvas.height = 1;
  }
  async open(path, hls = false) {
    const id = this.serial;
    const B = await import("./mediabunny.min.mjs?v=1.66.8");
    if (id !== this.serial) return;
    const url = new URL(path, document.baseURI);
    const input = this.input = new B.Input({
      source:new B.UrlSource(url, {
        maxCacheSize:16*1024*1024, parallelism:1,
        fetchFn: hls ? InlineMovie.fetchHls : undefined,
        getRetryDelay: hls ? InlineMovie.retryDelay : n => n < 2 ? .4 : null,
        requestInit:{mode:"same-origin",credentials:"same-origin",redirect:"error"}
      }),
      formats:B.ALL_FORMATS
    });
    const v = await input.getPrimaryVideoTrack();
    const a = await input.getPrimaryAudioTrack();
    if (!v || !(await v.canDecode())) throw new InlinePlaybackError("设备无法解码该视频，请切换主线");
    let sound = null;
    if (a) {
      if (window.AudioDecoder && await a.canDecode()) sound = new B.AudioBufferSink(a);
      else if (await a.getCodec() === "aac") sound = new AacReader(B, a, this.ctx);
      else throw new InlinePlaybackError("设备不支持当前音轨解码");
    }
    const start = await input.getFirstTimestamp();
    const end = await input.getDurationFromMetadata() ?? await input.computeDuration();
    if (id !== this.serial) return;
    if (!(end > start) || !Number.isFinite(end)) throw new InlinePlaybackError("无法读取剧集时长");
    this.start = start;
    this.duration = end - start;
    this.picture = new B.CanvasSink(v, {poolSize:8});
    this.sound = sound;
    this.audioLimit = sound instanceof AacReader ? 3 : 45;
    this.gain = this.ctx.createGain();
    this.gain.gain.value = this.muted ? 0 : this.volume;
    this.gain.connect(this.ctx.destination);
    this.notify("loadedmetadata");
    if (!this.frames) this.restart();
  }
  restart() {
    this.cancel();
    this.frames = this.picture.canvases(this.position + this.start);
    this.samples = this.sound?.buffers(this.position + this.start);
    this.videoDone = false;
    this.audioDone = !this.sound;
    this.reading = new Set();
    this.stalled = false;
    this.fill(this.serial);
    if (!this.paused) this.tick();
  }
  fill(id) {
    if (!this.videoDone && !this.reading.has(this.frames) && this.pictures.length < 4)
      this.fillTrack(id,this.frames,this.pictures,"videoDone",5);
    if (!this.audioDone && !this.reading.has(this.samples) && this.sounds.length < this.audioLimit)
      this.fillTrack(id,this.samples,this.sounds,"audioDone",this.audioLimit);
  }
  async fillTrack(id, iter, queue, done, limit) {
    this.reading.add(iter);
    try {
      while (queue.length < limit && id === this.serial) {
        const item = await iter.next();
        if (id !== this.serial) return;
        if (item.done) { this[done] = true; return; }
        const part = item.value;
        queue.push({...part, time:part.timestamp - this.start});
        if (this.paused && queue === this.pictures && queue.length === 1) this.draw(queue[0]);
      }
    } catch {
      if (id === this.serial) {
        this.pause();
        this.notify("error");
      }
    } finally { if (id === this.serial) this.reading.delete(iter); }
  }
  draw(frame) {
    const src = frame.canvas;
    if (this.canvas.width !== src.width || this.canvas.height !== src.height) {
      this.canvas.width = src.width;
      this.canvas.height = src.height;
      this.notify("durationchange");
    }
    this.paint.drawImage(src,0,0);
  }
  tick() {
    if (this.paused) return;
    // Muted previews can run before iOS allows the audio clock to start.
    if (document.hidden) return this.pause();
    const silentClock = this.ctx.state !== "running";
    if (silentClock && !this.muted && !(performance.now() < this.resumeDeadline)) return this.pause();
    if (!silentClock) this.resumeDeadline = 0;
    if (silentClock !== this.silentClock) {
      this.unschedule();
      this.lastUpdate = 0;
      this.silentClock = silentClock;
    }
    const now = silentClock ? performance.now() / 1000 : this.ctx.currentTime;
    const pictures = this.pictures, sounds = this.sounds;
    const next = this.origin == null ? this.position : (now-this.origin)*this.rate;
    if ((!pictures.length && !this.videoDone) || (!sounds.length && !this.audioDone)) {
      if (!this.stalled) {
        this.stalled = true;
        this.unschedule();
        this.notify("waiting");
      }
    } else {
      if (this.origin == null) {
        this.origin = now - this.position/this.rate;
        this.stalled = false;
        this.notify("playing");
      }
      this.position = Math.min(next, this.duration);
      let frame;
      while (pictures.length && pictures[0].time <= next+.003) frame = pictures.shift();
      if (frame) this.draw(frame);
      while (sounds.length && sounds[0].time + sounds[0].duration <= next) sounds.shift();
      for (const part of sounds) {
        if (silentClock || part.time-next > .32*this.rate) break;
        if (part.queued) continue;
        const node = this.ctx.createBufferSource();
        node.buffer = part.buffer;
        node.playbackRate.value = this.rate;
        node.connect(this.gain);
        node.onended = () => { node.disconnect(); this.nodes.delete(node); };
        this.nodes.add(node);
        node.start(Math.max(now,this.origin+part.time/this.rate),Math.max(0,next-part.time));
        part.queued = true;
      }
      if (!this.lastUpdate || now-this.lastUpdate > .18) {
        this.notify("timeupdate");
        this.lastUpdate = now;
      }
      if (next >= this.duration) {
        this.ended = true;
        this.pause();
        this.notify("ended");
        return;
      }
    }
    this.fill(this.serial);
    this.raf = requestAnimationFrame(()=>this.tick());
  }
  async play() {
    if (!this.ctx || !this.picture || document.hidden) return;
    const id = this.serial;
    const resume = !this.muted && InlineMovie.unlock();
    // The shared audio clock can still be resuming after a page transition.
    if (resume) await Promise.race([resume, new Promise(resolve=>setTimeout(resolve,1000))]);
    if (id !== this.serial || document.hidden) return;
    if (!this.muted && this.ctx.state !== "running") throw new DOMException("Tap to play","NotAllowedError");
    if (!this.paused) return;
    if (this.ended) this.currentTime = 0;
    this.paused = false;
    this.notify("play");
    this.tick();
  }
  pause() {
    if (this.paused) return;
    this.paused = true;
    cancelAnimationFrame(this.raf);
    this.unschedule();
    this.notify("pause");
  }
}

// iPhones with VideoDecoder but no AudioDecoder can still decode short AAC
// batches through Web Audio. Only the demuxed audio goes to decodeAudioData.
class AacReader {
  constructor(B, track, ctx) {
    this.B = B;
    this.ctx = ctx;
    this.track = track;
    this.sink = new B.EncodedPacketSink(track);
  }
  async *buffers(start) {
    const first = await this.sink.getPacket(start);
    const config = await this.track.getDecoderConfig();
    let batch = [];
    for await (const packet of this.sink.packets(first || undefined)) {
      batch.push(packet);
      if (batch.length === 20) {
        yield await this.decode(batch,config);
        batch = [];
      }
    }
    if (batch.length) yield await this.decode(batch,config);
  }
  async decode(batch,decoderConfig) {
    const B = this.B;
    const target = new B.BufferTarget();
    const output = new B.Output({format:new B.AdtsOutputFormat(),target});
    const src = new B.EncodedAudioPacketSource("aac");
    output.addAudioTrack(src);
    await output.start();
    for (const packet of batch) await src.add(packet,{decoderConfig});
    await output.finalize();
    const buffer = await this.ctx.decodeAudioData(target.buffer);
    return {buffer,timestamp:batch[0].timestamp,duration:buffer.duration};
  }
}
