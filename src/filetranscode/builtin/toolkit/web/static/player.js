class VideoSource{
  constructor(url){
    this.kind = "video";
    this.element = document.createElement("video");
    this.element.muted = false;
    this.element.preload = "auto";
    this.element.playsInline = true;
    this.element.src = url;
    this.presented = 0;
    this.ready = new Promise(resolve => this.element.addEventListener("loadedmetadata", () => resolve(this), {once: true}));
  }
  get size(){ return {w: this.element.videoWidth, h: this.element.videoHeight}; }
  get duration(){ return this.element.duration || 0; }
  get time(){ return this.element.currentTime; }
  set time(value){ this.element.currentTime = value; }
  // changes whenever the picture draw() draws may: the element's time, and the frames it presented (a seek's lands later)
  get stamp(){ return `${this.element.currentTime} ${this.presented}`; }
  get paused(){ return this.element.paused; }
  get rate(){ return this.element.playbackRate; }
  set rate(value){ this.element.playbackRate = value; }
  play(){ return this.element.play().catch(() => {}); }
  pause(){ this.element.pause(); }
  draw(context, rect){ context.drawImage(this.element, rect.x, rect.y, rect.w, rect.h); }
  onFrame(callback){
    if(!this.element.requestVideoFrameCallback) return;
    const loop = () => {this.presented++; callback(); this.element.requestVideoFrameCallback(loop);};
    this.element.requestVideoFrameCallback(loop);
  }
}

function sniffImageMime(bytes){
  if(bytes.length > 3 && bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46) return "image/gif";
  if(bytes.length > 11 && bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46
     && bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50) return "image/webp";
  if(bytes.length > 3 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4E && bytes[3] === 0x47) return "image/png";
  return null;
}

function animationFrameIndex(durations, totalMs, elapsedMs){
  let remaining = elapsedMs % totalMs;
  for(let index = 0; index < durations.length; index++){
    remaining -= durations[index];
    if(remaining < 0) return index;
  }
  return durations.length - 1;
}

const MAX_ANIMATION_FRAMES = 600;

class ImageSource{
  constructor(url){
    this.kind = "image";
    this.animated = false;
    this.staticOnly = false;
    this.element = new Image();
    this.frames = [];
    this.durations = [];
    this.totalMs = 0;
    this._clock = 0;
    this.ready = this._open(url);
  }
  async _open(url){
    const fallback = new Promise(resolve => {
      this.element.addEventListener("load", () => resolve(this), {once: true});
      this.element.addEventListener("error", () => resolve(this), {once: true});
    });
    this.element.src = url;
    try{
      const data = await (await fetch(url)).arrayBuffer();
      const mime = sniffImageMime(new Uint8Array(data, 0, Math.min(16, data.byteLength)));
      if(mime && typeof ImageDecoder !== "undefined" && await ImageDecoder.isTypeSupported(mime)){
        const decoder = new ImageDecoder({data, type: mime});
        await decoder.tracks.ready;
        const track = decoder.tracks.selectedTrack;
        if(track && track.frameCount > 1){
          const count = Math.min(track.frameCount, MAX_ANIMATION_FRAMES);
          for(let index = 0; index < count; index++){
            const {image} = await decoder.decode({frameIndex: index});
            this.frames.push(image);
            this.durations.push((image.duration || 100000) / 1000);
          }
          this.totalMs = this.durations.reduce((total, duration) => total + duration, 0);
          this.animated = this.frames.length > 1 && this.totalMs > 0;
        }
        decoder.close();
      } else if(mime === "image/gif" && typeof ImageDecoder === "undefined"){
        this.staticOnly = true;
      }
    }catch(error){}
    await fallback;
    return this;
  }
  get size(){
    if(this.frames.length) return {w: this.frames[0].displayWidth, h: this.frames[0].displayHeight};
    return {w: this.element.naturalWidth, h: this.element.naturalHeight};
  }
  get duration(){ return this.animated ? this.totalMs / 1000 : 0; }
  get time(){ return this._clock; }
  set time(value){ this._clock = value; }
  // changes whenever the picture draw() draws does: the animation's frame, or the image itself
  get stamp(){ return this.animated ? animationFrameIndex(this.durations, this.totalMs, this._clock * 1000) : -1; }
  get paused(){ return true; }
  get rate(){ return 1; }
  set rate(value){}
  play(){}
  pause(){}
  seek(value){ this._clock = value; }
  draw(context, rect){
    if(this.animated){
      const index = animationFrameIndex(this.durations, this.totalMs, this._clock * 1000);
      context.drawImage(this.frames[index], rect.x, rect.y, rect.w, rect.h);
      return;
    }
    context.drawImage(this.element, rect.x, rect.y, rect.w, rect.h);
  }
  onFrame(callback){}
  destroy(){
    this.frames.forEach(frame => frame.close());
    this.frames = [];
    this.animated = false;
  }
}

const MAX_DECODE_BUFFER = 500 * 1024 * 1024;
const DECODE_AHEAD = 8;

class DecodedVideoSource{
  constructor(url){
    this.kind = "video";
    this.url = url;
    this.failed = false;
    this.ended = false;
    this._frames = [];
    this._current = null;
    this._feed = 0;
    this._flushed = false;
    this.ready = this._init();
  }

  async _init(){
    try{
      if(typeof VideoDecoder === "undefined") throw new Error("WebCodecs unavailable");
      const {track, buffer} = await demuxMp4(this.url);
      if(buffer.byteLength > MAX_DECODE_BUFFER) throw new Error("file too large for decoded playback");
      this.track = track;
      this.buffer = buffer;
      const config = {codec: track.codec, description: track.description, hardwareAcceleration: "prefer-hardware"};
      const support = await VideoDecoder.isConfigSupported(config);
      if(!support.supported) throw new Error(`codec ${track.codec} unsupported`);
      this._decoder = new VideoDecoder({
        output: frame => {
          this._frames.push(frame);
          if(this._frameCallback) this._frameCallback();
        },
        error: () => {
          this.failed = true;
          if(this._frameCallback) this._frameCallback();
        },
      });
      this._config = config;
      this._decoder.configure(config);
      this._ctsUsec = track.samples.map(sample => Math.round(sample.cts / track.timescale * 1e6)).sort((a, b) => a - b);
      let runningMax = -1;
      this._fedMaxCts = track.samples.map(sample => runningMax = Math.max(runningMax, Math.round(sample.cts / track.timescale * 1e6)));
    }catch(error){
      this.failed = true;
    }
    return this;
  }

  get size(){
    const frame = this._current || this._frames[0];
    return frame ? {w: frame.displayWidth, h: frame.displayHeight} : {w: 0, h: 0};
  }
  get duration(){ return this.track ? this.track.duration : 0; }
  get time(){ return this._current ? this._current.timestamp / 1e6 : 0; }
  // changes whenever the picture draw() draws does: the frame shown
  get stamp(){ return this._current ? this._current.timestamp : null; }

  frameStep(){
    if(!this.track || this.track.samples.length < 2) return 1 / 30;
    const step = this.track.samples[0].duration / this.track.timescale;
    return step > 0 ? step : this.duration / this.track.samples.length;
  }

  _chunk(sample){
    return new EncodedVideoChunk({
      type: sample.keyframe ? "key" : "delta",
      timestamp: Math.round(sample.cts / this.track.timescale * 1e6),
      duration: Math.round((sample.duration || 1) / this.track.timescale * 1e6),
      data: new Uint8Array(this.buffer, sample.offset, sample.size),
    });
  }

  _pump(targetUsec){
    if(this.failed || !this._decoder || this._decoder.state !== "configured") return;
    const samples = this.track.samples;
    while(this._feed < samples.length
          && this._frames.length + this._decoder.decodeQueueSize < 64
          && (this._frames.length + this._decoder.decodeQueueSize < DECODE_AHEAD
              || (this._feed === 0 ? -1 : this._fedMaxCts[this._feed - 1]) < targetUsec)){
      this._decoder.decode(this._chunk(samples[this._feed]));
      this._feed++;
    }
    if(this._feed >= samples.length && !this._flushed){
      this._flushed = true;
      this._decoder.flush().then(() => {this.ended = true;}).catch(() => {});
    }
  }

  nextTime(t){
    const usec = Math.round(t * 1e6);
    const cts = this._ctsUsec;
    let low = 0, high = cts.length - 1, next = null;
    while(low <= high){
      const mid = (low + high) >> 1;
      if(cts[mid] > usec){ next = cts[mid]; high = mid - 1; }
      else low = mid + 1;
    }
    return next === null ? null : next / 1e6;
  }

  _targetTimestamp(usec){
    const cts = this._ctsUsec;
    let low = 0, high = cts.length - 1, best = cts[0];
    while(low <= high){
      const mid = (low + high) >> 1;
      if(cts[mid] <= usec){ best = cts[mid]; low = mid + 1; }
      else high = mid - 1;
    }
    return best;
  }

  present(t){
    if(this.failed) return true;
    if(!this.track) return false;
    const usec = Math.round(t * 1e6);
    this._pump(usec);
    while(this._frames.length && this._frames[0].timestamp <= usec){
      if(this._current) this._current.close();
      this._current = this._frames.shift();
    }
    if(!this._current && this._frames.length){
      this._current = this._frames.shift();
      return true;
    }
    if(!this._current) return this.ended;
    // frames come out in presentation order, so one decoded past the target means the target never comes (a decoder may
    // drop a frame: Firefox's drops the second of some streams) and the frame shown stands for it
    const target = this._targetTimestamp(usec);
    return this._current.timestamp >= target || (this._frames.length > 0 && this._frames[0].timestamp > target) || this.ended;
  }

  seek(t){
    if(this.failed || !this.track || !this._decoder) return;
    const usec = Math.round(t * 1e6);
    const samples = this.track.samples;
    let target = samples.length - 1;
    for(let i = 0; i < samples.length; i++){
      if(samples[i].cts / this.track.timescale * 1e6 > usec){ target = Math.max(0, i - 1); break; }
    }
    let key = 0;
    for(let i = target; i >= 0; i--){
      if(samples[i].keyframe){ key = i; break; }
    }
    this._frames.forEach(frame => frame.close());
    this._frames = [];
    if(this._current){ this._current.close(); this._current = null; }
    this._decoder.reset();
    this._decoder.configure(this._config);
    this._feed = key;
    this._flushed = false;
    this.ended = false;
  }

  play(){}
  pause(){}
  onFrame(callback){ this._frameCallback = callback; }
  draw(context, rect){ if(this._current) context.drawImage(this._current, rect.x, rect.y, rect.w, rect.h); }

  destroy(){
    this._frames.forEach(frame => frame.close());
    this._frames = [];
    if(this._current){ this._current.close(); this._current = null; }
    if(this._decoder && this._decoder.state !== "closed") this._decoder.close();
  }
}

const SOURCE_KINDS = {video: DecodedVideoSource, image: ImageSource};

function sourceFor(kind, url){
  const Kind = SOURCE_KINDS[kind];
  return Kind ? new Kind(url) : null;
}

function fitRect(size, box){
  const scale = Math.min(box.w / size.w, box.h / size.h);
  const w = size.w * scale, h = size.h * scale;
  return {x: box.x + (box.w - w) / 2, y: box.y + (box.h - h) / 2, w, h};
}

function evenSnap(value){
  const half = value / 2;
  const floor = Math.floor(half);
  const fraction = half - floor;
  const nearest = fraction > 0.5 ? floor + 1 : fraction < 0.5 ? floor : (floor % 2 ? floor + 1 : floor);
  return 2 * nearest;
}

function cropRegion(size, ratio, snap = "even"){
  const source = size.w / size.h;
  if(!ratio || Math.abs(source / ratio - 1) <= 0.01) return null;
  const fit = snap === "pixel" ? Math.round : evenSnap;
  const align = snap === "pixel" ? (v => Math.floor(v / 2)) : (v => Math.floor(Math.floor(v / 2) / 2) * 2);
  let w = size.w, h = size.h;
  if(ratio < source) w = fit(size.h * ratio);
  else h = fit(size.w / ratio);
  const x = align(size.w - w);
  const y = align(size.h - h);
  return {x: x / size.w, y: y / size.h, w: w / size.w, h: h / size.h};
}

// The plan's mapping between the original and the result: the part of the original the picture shows (window, fractions
// of the original) and where the picture lands on the result (picture, fractions of the result, snapped to pixels as the
// library snaps it: PlacePlan.rect, on a grid of 2 for video, with Python's round half to even)
function roundHalfEven(value){
  const floor = Math.floor(value), rest = value - floor;
  return rest > 0.5 ? floor + 1 : rest < 0.5 ? floor : (floor % 2 === 0 ? floor : floor + 1);
}

function pictureRect(place, width, height, step){
  if(!place) return {x: 0, y: 0, w: width, h: height};
  const snap = value => step * roundHalfEven(value / step);
  const w = Math.max(step, Math.min(snap(place.width * width), width)), h = Math.max(step, Math.min(snap(place.height * height), height));
  return {x: Math.min(snap(place.x * width), width - w), y: Math.min(snap(place.y * height), height - h), w, h};
}

function planMapping(plan, original){
  if(!plan || !original || !original.width) return null;
  const crop = plan.crop;
  return {
    window: crop ? {x: crop.x / original.width, y: crop.y / original.height, w: crop.width / original.width, h: crop.height / original.height} : {x: 0, y: 0, w: 1, h: 1},
    place: plan.place || null,
    fill: plan.fill || null,
  };
}

// The boxes the edits draw on the original: crop in fractions of the original, expand in fractions of the crop's picture
// (the whole original without a crop), as the library takes them. The frame is the output's box in fractions of the original.
const WHOLE = {x1: 0, y1: 0, x2: 1, y2: 1};
const HANDLE = 9;
const HANDLE_GRAB = 12;
const EXPAND_ROOM = 0.15;

function frameOf(boxes){
  const crop = boxes.crop || WHOLE, e = boxes.expand;
  if(!e) return crop;
  const w = crop.x2 - crop.x1, h = crop.y2 - crop.y1;
  return {x1: crop.x1 + e.x1 * w, y1: crop.y1 + e.y1 * h, x2: crop.x1 + e.x2 * w, y2: crop.y1 + e.y2 * h};
}

// the output's size in pixels as the library rounds it: the crop's edges on even pixels for video, the expand's empty space
// a whole number of (even) pixels on each side
function boxPixels(boxes, size, even){
  const snap = even ? evenSnap : roundHalfEven;
  let w = size.w, h = size.h;
  if(boxes.crop){
    const c = boxes.crop, limit = even ? (v => Math.floor(v / 2) * 2) : (v => v);
    w = Math.min(snap(c.x2 * size.w), limit(size.w)) - snap(c.x1 * size.w);
    h = Math.min(snap(c.y2 * size.h), limit(size.h)) - snap(c.y1 * size.h);
  }
  const picture = {w, h};
  if(boxes.expand){
    const e = boxes.expand;
    w += snap(-e.x1 * picture.w) + snap((e.x2 - 1) * picture.w);
    h += snap(-e.y1 * picture.h) + snap((e.y2 - 1) * picture.h);
  }
  return {picture, output: {w, h}};
}

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

// a corner's drag that keeps the box its starting shape (in pixels), anchored at the opposite corner: inside within when
// given (a crop), or still around around when given (an expand's frame)
function keepShape(from, box, handle, size, within, around){
  const shape = ((from.x2 - from.x1) * size.w) / ((from.y2 - from.y1) * size.h);
  let w = (box.x2 - box.x1) * size.w, h = (box.y2 - box.y1) * size.h;
  if(w / h > shape) w = h * shape; else h = w / shape;
  const west = handle.includes("w"), north = handle.includes("n");
  const anchorX = west ? box.x2 : box.x1, anchorY = north ? box.y2 : box.y1;
  if(within){
    const roomW = (west ? anchorX - within.x1 : within.x2 - anchorX) * size.w, roomH = (north ? anchorY - within.y1 : within.y2 - anchorY) * size.h;
    if(w > roomW){ w = roomW; h = w / shape; }
    if(h > roomH){ h = roomH; w = h * shape; }
  }
  if(around){
    const needW = (west ? anchorX - around.x1 : around.x2 - anchorX) * size.w, needH = (north ? anchorY - around.y1 : around.y2 - anchorY) * size.h;
    if(w < needW){ w = needW; h = w / shape; }
    if(h < needH){ h = needH; w = h * shape; }
  }
  const fw = w / size.w, fh = h / size.h;
  return {x1: west ? anchorX - fw : anchorX, x2: west ? anchorX : anchorX + fw, y1: north ? anchorY - fh : anchorY, y2: north ? anchorY : anchorY + fh};
}

// a blur keeps no detail much finer than its deviation: made in pixels at least this many to its deviation, it holds all it
// shows at any zoom
const BLUR_DETAIL = 2;

const SYNC_NUDGE = 0.02;
const SYNC_SNAP = 0.25;
const DIVIDER_GRAB = 14;

class Comparator{
  constructor(canvas, {original = null, result = null, offset = 0, speed = 1} = {}){
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.original = original;
    this.result = result;
    this.offset = offset;
    this.speed = speed || 1;
    this.view = "split";
    this.divider = 0.5;
    this.zoom = {scale: 1, x: 0, y: 0};
    this.mapping = null;
    this.filter = "";
    this.boxes = {crop: null, expand: null};
    this.tool = null;
    this.stale = false;
    this.fill = null;
    this.onBoxes = null;
    this._space = null;
    this.dragging = null;
    this.approx = false;
    this.clock = 0;
    this.playing = false;
    this.destroyed = false;
    this._renderTimes = [];
    this._bindPointers();
    this._loop = this._loop.bind(this);
    this.ready = this._ensureSources().then(() => {
      this._present(this.clock);
      this.render();
      return this;
    });
    requestAnimationFrame(this._loop);
  }

  async _ensureSources(){
    await Promise.all([this.original, this.result].filter(Boolean).map(source => source.ready));
    const anyFailed = ["original", "result"].some(role => this[role] && this[role].kind === "video" && this[role].failed);
    if(anyFailed){
      this.approx = true;
      for(const role of ["original", "result"]){
        const source = this[role];
        if(source && source.kind === "video"){
          if(source.destroy) source.destroy();
          this[role] = new VideoSource(source.url);
          await this[role].ready;
        }
      }
    }
    if(this.approx){
      // while playing the loop renders every animation frame: a frame needs its own render only paused (a seek's)
      this.videos.forEach(source => source.onFrame(() => {
        if(this.paused) this.render();
      }));
      if(this.slave && this.slave.element) this.slave.element.muted = true;
    } else {
      this.videos.forEach(source => source.onFrame(() => {
        if(!this.playing){
          this._present(this.clock);
          this.render();
        }
      }));
    }
    if([this.original, this.result].some(source => source && source.kind === "image" && source.animated)){
      this.playing = true;
    }
  }

  _mapped(source, t){
    return source === this.original ? t * this.speed + this.offset : t;
  }

  _present(t){
    [this.original, this.result].filter(Boolean).forEach(source => {
      if(source.present) source.present(this._mapped(source, t));
    });
  }

  _lockstepReady(t){
    return [this.original, this.result].filter(Boolean).every(source =>
      source.present ? source.present(this._mapped(source, t)) : true);
  }

  get master(){
    const playable = source => source && (source.kind === "video" || source.animated);
    if(playable(this.result)) return this.result;
    if(playable(this.original)) return this.original;
    return this.original || this.result;
  }
  get slave(){ return this.master === this.result ? this.original : this.result; }
  get videos(){ return [this.original, this.result].filter(source => source && source.kind === "video"); }
  get paused(){ return this.approx ? (this.master ? this.master.paused : true) : !this.playing; }
  get time(){ return this.approx ? (this.master ? this.master.time : 0) : this.clock; }
  get duration(){ return this.master ? this.master.duration : 0; }

  setView(view){ this.view = view; this.render(); }
  setMapping(mapping){ this.mapping = mapping; this.render(); }
  setBoxes(boxes){ this.boxes = {crop: boxes.crop || null, expand: boxes.expand || null}; this.render(); }
  setTool(tool){ this.tool = tool; this._space = null; this.render(); }
  setFill(fill){ this.fill = fill; this.render(); }
  // the box fields no longer hold what the result was run with (app.js knows what the run sent)
  setStale(stale){
    if(stale === this.stale) return;
    this.stale = stale;
    this.render();
  }
  // the original and the result are compared unless a box tool is on or the boxes are not the run's: then the boxes are
  // previewed on the original alone. The run's mapping is kept, so the comparison comes back once the tool is off and the
  // boxes are the run's again
  get comparing(){ return Boolean(this.original && this.result && !this.tool && !this.stale); }
  get placed(){ return this.comparing ? this.mapping : null; }
  get editing(){ return Boolean(!this.placed && this.original && this.original.size.w && (this.boxes.crop || this.boxes.expand || this.tool)); }

  // in result pixels: the result, the picture on it, and the original laid out so each of its pixels lands on the one it became
  _mapped_rects(resultSize){
    const step = this.result && this.result.kind === "video" ? 2 : 1;
    const picture = pictureRect(this.mapping.place, resultSize.w, resultSize.h, step);
    const window = this.mapping.window;
    const original = {w: picture.w / window.w, h: picture.h / window.h};
    original.x = picture.x - window.x * original.w;
    original.y = picture.y - window.y * original.h;
    return {result: {x: 0, y: 0, w: resultSize.w, h: resultSize.h}, picture, original};
  }
  setFilter(css){ this.filter = css; this.render(); }

  markers(){
    const master = this.master;
    if(!master || master.kind !== "image" || !master.animated) return [];
    let elapsed = 0;
    return master.durations.map(duration => {
      const at = elapsed / 1000;
      elapsed += duration;
      return at;
    });
  }

  play(){
    if(this.approx){
      this._syncSlave(true);
      this.videos.forEach(source => source.play());
      return;
    }
    const step = this.master && this.master.frameStep ? this.master.frameStep() : 1 / 30;
    if(this.duration && this.clock + step * 1.5 >= this.duration) this.seek(0);
    this.playing = true;
  }
  pause(){
    if(this.approx){
      this.videos.forEach(source => source.pause());
      this._syncSlave(true);
      this.render();
      return;
    }
    this.playing = false;
    this.render();
  }
  seek(time){
    if(this.approx){
      if(this.master) this.master.time = time;
      this._syncSlave(true);
      this.render();
      return;
    }
    this.clock = Math.max(0, Math.min(time, this.duration || time));
    [this.original, this.result].filter(Boolean).forEach(source => {
      if(source.seek) source.seek(this._mapped(source, this.clock));
    });
    this._present(this.clock);
    this.render();
  }

  _syncSlave(snap = false){
    const master = this.master, slave = this.slave;
    if(!master || !slave || slave.kind !== "video" || master.kind !== "video") return;
    const base = Number.isFinite(master.rate) ? master.rate : 1;
    const target = master.time + (slave === this.original ? this.offset : -this.offset);
    const drift = slave.time - target;
    if(snap || Math.abs(drift) > SYNC_SNAP){
      slave.time = target;
      slave.rate = base;
    } else if(Math.abs(drift) > SYNC_NUDGE){
      slave.rate = base * (drift > 0 ? 0.95 : 1.05);
    } else {
      slave.rate = base;
    }
  }

  _loop(){
    if(this.destroyed) return;
    const animatedImages = [this.original, this.result].filter(source => source && source.kind === "image" && source.animated);
    if(animatedImages.length){
      const now = performance.now();
      if(this.playing && this._imageLast !== undefined){
        this.clock += (now - this._imageLast) / 1000;
        if(this.duration && this.clock >= this.duration) this.clock %= this.duration;
      }
      this._imageLast = now;
      animatedImages.forEach(source => source.time = this.clock);
      this.render();
    }
    if(this.approx){
      if(this.master && this.master.kind === "video" && !this.master.paused){
        this._syncSlave();
        this.render();
      }
    } else if(this.playing && this.master && this.master.kind === "video"){
      const next = this.master.nextTime ? this.master.nextTime(this.clock)
                 : this.clock + (this.master.frameStep ? this.master.frameStep() : 1 / 30);
      if(next === null || next >= (this.duration || Infinity)){
        this.playing = false;
      } else if(this._lockstepReady(next)){
        this.clock = next;
        this.render();
      } else {
        this._present(next);
      }
    }
    requestAnimationFrame(this._loop);
  }

  resize(){
    const ratio = window.devicePixelRatio || 1;
    const box = this.canvas.getBoundingClientRect();
    this.canvas.width = Math.round(box.width * ratio);
    this.canvas.height = Math.round(box.height * ratio);
    this.render();
  }

  layout(){
    const ratio = window.devicePixelRatio || 1;
    const w = this.canvas.width / ratio, h = this.canvas.height / ratio;
    const originalSize = this.original && this.original.size.w ? this.original.size : null;
    // the result is left out while the boxes are previewed after a run
    const shown = this.result && (this.comparing || !this.original);
    const resultSize = shown && this.result.size.w ? this.result.size : null;
    if(this.view === "side" && this.comparing){
      const gap = 8;
      const half = {w: (w - gap) / 2, h};
      // after a run, the preview of the output from the original framed like the result beside it
      const edit = this.editing ? this._editRects({x: 0, y: 0, ...half}, originalSize)
                 : this.placed && originalSize && resultSize ? this._mappedEdit(resultSize, fitRect(resultSize, {x: 0, y: 0, ...half})) : null;
      return {
        mode: "side",
        original: edit ? edit.original : originalSize ? fitRect(originalSize, {x: 0, y: 0, ...half}) : null,
        result: resultSize ? fitRect(resultSize, {x: half.w + gap, y: 0, ...half}) : null,
        crop: null,
        edit,
        area: {x: 0, y: 0, ...half},
      };
    }
    if(this.editing){
      // the boxes on the original, a result shown without the run's mapping over the frame they give
      const edit = this._editRects({x: 0, y: 0, w, h}, originalSize);
      return {mode: "split", original: edit.original, result: resultSize ? edit.frame : null, crop: null, edit, area: {x: 0, y: 0, w, h}};
    }
    if(this.placed && originalSize && resultSize){
      // one space holding the result and the original where the plan put it, fitted to the stage
      const rects = this._mapped_rects(resultSize);
      const left = Math.min(0, rects.original.x), top = Math.min(0, rects.original.y);
      const right = Math.max(rects.result.w, rects.original.x + rects.original.w), bottom = Math.max(rects.result.h, rects.original.y + rects.original.h);
      const space = fitRect({w: right - left, h: bottom - top}, {x: 0, y: 0, w, h});
      const scale = space.w / (right - left);
      const place = rect => ({x: space.x + (rect.x - left) * scale, y: space.y + (rect.y - top) * scale, w: rect.w * scale, h: rect.h * scale});
      const edit = {original: place(rects.original), crop: place(rects.picture), frame: place(rects.result)};
      return {mode: "split", original: edit.original, result: edit.frame, crop: edit.crop, edit, area: {x: 0, y: 0, w, h}};
    }
    const base = originalSize ? fitRect(originalSize, {x: 0, y: 0, w, h})
               : resultSize ? fitRect(resultSize, {x: 0, y: 0, w, h}) : null;
    return {
      mode: "split",
      original: originalSize ? base : null,
      result: resultSize ? (originalSize ? base : fitRect(resultSize, {x: 0, y: 0, w, h})) : null,
      crop: null,
    };
  }

  // the space the boxes are edited in, in fractions of the original: the original and the frame, with room around them to
  // drag the expand out while it is the tool; frozen while a box is dragged, so nothing moves under the pointer
  _spaceOf(size){
    const frame = frameOf(this.boxes);
    const room = this.tool === "expand" ? EXPAND_ROOM * Math.max(size.w, size.h) : 0;
    return {x1: Math.min(0, frame.x1) - room / size.w, y1: Math.min(0, frame.y1) - room / size.h,
            x2: Math.max(1, frame.x2) + room / size.w, y2: Math.max(1, frame.y2) + room / size.h};
  }

  // the run's layout fitted to frame (the result's rect): the original where the plan put it, the picture and the frame
  _mappedEdit(resultSize, frame){
    const rects = this._mapped_rects(resultSize);
    const scale = frame.w / resultSize.w;
    const place = rect => ({x: frame.x + rect.x * scale, y: frame.y + rect.y * scale, w: rect.w * scale, h: rect.h * scale});
    return {original: place(rects.original), crop: place(rects.picture), frame};
  }

  // the fill the preview paints: the run's while it is compared, else the fields' while there is an expand
  _fillShown(){
    if(this.placed) return this.placed.place ? this.placed.fill || {color: "#000000"} : null;
    return this.boxes.expand ? this.fill : null;
  }

  _editRects(area, size){
    const space = this._space || this._spaceOf(size);
    const fit = fitRect({w: (space.x2 - space.x1) * size.w, h: (space.y2 - space.y1) * size.h}, area);
    const unit = {w: fit.w / (space.x2 - space.x1), h: fit.h / (space.y2 - space.y1)};
    const original = {x: fit.x - space.x1 * unit.w, y: fit.y - space.y1 * unit.h, w: unit.w, h: unit.h};
    const rect = box => ({x: original.x + box.x1 * original.w, y: original.y + box.y1 * original.h, w: (box.x2 - box.x1) * original.w, h: (box.y2 - box.y1) * original.h});
    return {original, crop: rect(this.boxes.crop || WHOLE), frame: rect(frameOf(this.boxes))};
  }

  // the checkerboard under everything, painted once for the canvas's pixels: each render copies it, far cheaper than filling
  // the pattern again
  _checkerboard(context){
    if(!this._checker){
      const tile = document.createElement("canvas");
      tile.width = tile.height = 24;
      const brush = tile.getContext("2d");
      brush.fillStyle = "#ffffff";
      brush.fillRect(0, 0, 24, 24);
      brush.fillStyle = "#d7d7d7";
      brush.fillRect(0, 0, 12, 12);
      brush.fillRect(12, 12, 12, 12);
      this._checker = context.createPattern(tile, "repeat") || "#ffffff";
    }
    const ratio = window.devicePixelRatio || 1;
    const key = `${this.canvas.width} ${this.canvas.height} ${ratio}`;
    if(!this._board || this._board.key !== key){
      const board = document.createElement("canvas");
      board.width = this.canvas.width;
      board.height = this.canvas.height;
      const brush = board.getContext("2d");
      brush.setTransform(ratio, 0, 0, ratio, 0, 0);
      brush.fillStyle = this._checker;
      brush.fillRect(0, 0, board.width / ratio, board.height / ratio);
      this._board = {key, board};
    }
    return this._board.board;
  }

  render(){
    if(!this.context) return;
    const ratio = window.devicePixelRatio || 1;
    const context = this.context;
    const w = this.canvas.width / ratio, h = this.canvas.height / ratio;
    const zoom = this.zoom;
    const plan = this.layout();
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, w, h);
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.drawImage(this._checkerboard(context), 0, 0);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.save();
    context.translate(zoom.x, zoom.y);
    context.scale(zoom.scale, zoom.scale);
    const dividerX = (w * this.divider - zoom.x) / zoom.scale;
    if(plan.mode === "side"){
      if(plan.edit) this._drawEdit(context, plan.edit, plan.area);
      else {
        this._drawOriginal(context, plan.original);
        if(plan.original) this._drawCropWindow(context, plan.original, {x: 0, y: 0, w, h});
      }
      if(this.result && plan.result) this.result.draw(context, plan.result);
      if(this.editing) this._drawBoxes(context, plan.edit);
    } else {
      const showDivider = Boolean(this.original && this.result && plan.original && plan.result);
      // the original's side holds the original alone, as the result's side holds the result alone
      context.save();
      if(showDivider){
        context.beginPath();
        context.rect(dividerX - 2e6, -1e6, 2e6, 2e6);
        context.clip();
      }
      if(plan.edit) this._drawEdit(context, plan.edit, plan.area);
      else {
        this._drawOriginal(context, plan.original);
        if(plan.original) this._drawCropWindow(context, plan.original, {x: 0, y: 0, w, h});
      }
      context.restore();
      if(this.result && plan.result){
        context.save();
        if(showDivider){
          context.beginPath();
          context.rect(dividerX, -1e6, 1e6, 2e6);
          context.clip();
        }
        this.result.draw(context, plan.result);
        context.restore();
      }
      if(this.editing) this._drawBoxes(context, plan.edit);
    }
    context.restore();
    if(plan.mode === "split" && this.comparing){
      this._drawDivider(context, w * this.divider, h);
    }
    this._drawBadges(context, plan, w, h);
    this._drawHud(context, w);
  }

  _drawBadges(context, plan, w, h){
    if(!this.comparing) return;
    const badge = (text, x, y, align) => {
      context.save();
      context.font = "11px system-ui, sans-serif";
      context.textBaseline = "top";
      const width = context.measureText(text).width;
      const boxX = align === "right" ? x - width - 12 : x;
      context.fillStyle = "rgba(0,0,0,0.55)";
      context.fillRect(boxX, y, width + 12, 18);
      context.fillStyle = "#fff";
      context.fillText(text, boxX + 6, y + 4);
      context.restore();
    };
    if(plan.mode === "side"){
      // on the preview's frame when the original side shows one, its corner being in view
      const corner = plan.edit ? plan.edit.frame : plan.original;
      if(corner) badge("original", Math.max(corner.x, plan.area ? plan.area.x : 0) + 6, Math.max(corner.y, 0) + 6);
      if(plan.result) badge("result", plan.result.x + 6, plan.result.y + 6);
    } else {
      badge("original", 6, h - 24);
      badge("result", w - 6, h - 24, "right");
    }
  }

  _drawHud(context, w){
    const now = performance.now();
    this._renderTimes.push(now);
    while(this._renderTimes.length && this._renderTimes[0] < now - 1000) this._renderTimes.shift();
    context.save();
    context.font = "11px ui-monospace, monospace";
    context.textBaseline = "top";
    const fps = `${this._renderTimes.length} fps`;
    const pad = 4;
    const fpsWidth = context.measureText(fps).width;
    context.fillStyle = "rgba(0,0,0,0.55)";
    context.fillRect(w - fpsWidth - pad * 3, pad, fpsWidth + pad * 2, 17);
    context.fillStyle = "#fff";
    context.fillText(fps, w - fpsWidth - pad * 2, pad + 3);
    if([this.original, this.result].some(source => source && source.failed)){
      const failLabel = "decode error";
      const failWidth = context.measureText(failLabel).width;
      context.fillStyle = "rgba(180,30,30,0.8)";
      context.fillRect(pad, 24 + pad, failWidth + pad * 2, 17);
      context.fillStyle = "#fff";
      context.fillText(failLabel, pad * 2, 24 + pad + 3);
    }
    if(this.approx){
      const label = "approx sync";
      const labelWidth = context.measureText(label).width;
      context.fillStyle = "rgba(180,60,0,0.75)";
      context.fillRect(pad, pad, labelWidth + pad * 2, 17);
      context.fillStyle = "#fff";
      context.fillText(label, pad * 2, pad + 3);
    }
    if([this.original, this.result].some(source => source && source.kind === "image" && source.staticOnly)){
      const label = "gif shown static (no ImageDecoder)";
      const labelWidth = context.measureText(label).width;
      context.fillStyle = "rgba(180,60,0,0.75)";
      context.fillRect(pad, pad, labelWidth + pad * 2, 17);
      context.fillStyle = "#fff";
      context.fillText(label, pad * 2, pad + 3);
    }
    context.restore();
  }

  _drawOriginal(context, rect){
    if(!this.original || !rect) return;
    context.save();
    if(this.filter) context.filter = this.filter;
    this.original.draw(context, rect);
    context.restore();
  }

  _drawCropWindow(context, base, canvasBox){
    // after a run, the part of the original the picture shows
    const region = this.placed ? this.placed.window : null;
    if(!region) return;
    const rect = {x: base.x + region.x * base.w, y: base.y + region.y * base.h, w: region.w * base.w, h: region.h * base.h};
    context.save();
    context.fillStyle = "rgba(0,0,0,0.45)";
    context.beginPath();
    context.rect(canvasBox.x - 1e6, canvasBox.y - 1e6, canvasBox.w + 2e6, canvasBox.h + 2e6);
    context.rect(rect.x, rect.y, rect.w, rect.h);
    context.fill("evenodd");
    // solid like the crop the box tool draws; dashed lines are the output's frame
    context.strokeStyle = "rgba(255,255,255,0.85)";
    context.lineWidth = 1.5 / this.zoom.scale;
    context.strokeRect(rect.x, rect.y, rect.w, rect.h);
    context.restore();
  }

  // the output as the boxes make it, inside its frame: the fill, then the picture (the original within the crop); past the
  // frame the original stays as context, dimmed
  _drawEdit(context, edit, area){
    const {original, crop, frame} = edit;
    context.save();
    context.beginPath();
    context.rect(area.x, area.y, area.w, area.h);
    context.clip();
    this._drawOriginal(context, original);
    context.fillStyle = "rgba(0,0,0,0.5)";
    context.beginPath();
    context.rect(area.x - 1e6, area.y - 1e6, area.w + 2e6, area.h + 2e6);
    context.rect(frame.x, frame.y, frame.w, frame.h);
    context.fill("evenodd");
    const fill = this._fillShown();
    if(fill){
      context.beginPath();
      context.rect(frame.x, frame.y, frame.w, frame.h);
      context.clip();
      this._drawFill(context, fill, frame, crop, original);
      context.beginPath();
      context.rect(crop.x, crop.y, crop.w, crop.h);
      context.clip();
      this._drawOriginal(context, original);
    }
    context.restore();
  }

  // the fill as the library paints it (FillPlan.background): its color, and with blur the picture alone scaled to cover the
  // frame (times zoom), placed by x and y, blurred by the canvas's CSS blur(), the one the library's blur matches. The blur
  // is made once and kept while the frame shown, the fill, the filter, the layout and its pixels stay. Its pixels are the
  // stage's unzoomed, on whole pixels so that unzoomed it lands pixel for pixel; zoomed in, more of them only while the blur
  // still holds finer detail (its deviation under BLUR_DETAIL of them) that the picture drawn has: past that a zoom scales
  // it up, and a pan or the divider only draws it again
  _drawFill(context, fill, frame, crop, original){
    context.fillStyle = fill.color || "#000000";
    context.fillRect(frame.x, frame.y, frame.w, frame.h);
    if(!fill.blur) return;
    const scale = Math.max(frame.w / crop.w, frame.h / crop.h) * (fill.zoom || 1);
    const bw = crop.w * scale, bh = crop.h * scale;
    // a preview needs no more than 2048 pixels of the picture
    const sharp = 2048 / Math.max(bw, bh);
    const deviation = fill.blur * Math.min(frame.w, frame.h);
    const ratio = window.devicePixelRatio || 1;
    const pixels = Math.max(ratio, Math.min(ratio * this.zoom.scale, sharp, BLUR_DETAIL / deviation));
    const box = {left: Math.floor(frame.x * pixels), top: Math.floor(frame.y * pixels)};
    box.width = Math.ceil((frame.x + frame.w) * pixels) - box.left;
    box.height = Math.ceil((frame.y + frame.h) * pixels) - box.top;
    const key = JSON.stringify([this.original.stamp, fill, this.filter, frame, crop, original, pixels]);
    if(!this._blurred || this._blurred.key !== key){
      this._blurFill(fill, frame, crop, original, {w: bw, h: bh, sharp: Math.min(pixels, sharp)}, deviation * pixels, pixels, box);
      this._blurred = {key};
    }
    context.drawImage(this._blurCanvas, box.left / pixels, box.top / pixels, box.width / pixels, box.height / pixels);
  }

  // the blurred picture (cover, its size and its pixels) on the frame's whole pixels (box), transparent where the blur
  // leaves the fill's color showing. The canvas blurs in its own pixels whatever the transform, so the deviation is in them
  _blurFill(fill, frame, crop, original, cover, deviation, pixels, box){
    const bw = cover.w, bh = cover.h;
    const bx = frame.x + (frame.w - bw) * (fill.x ?? 0.5), by = frame.y + (frame.h - bh) * (fill.y ?? 0.5);
    // the picture drawn alone, transparent past its edges as the blurred element is
    const sheet = this._fillCanvas || (this._fillCanvas = document.createElement("canvas"));
    sheet.width = Math.max(1, Math.round(bw * cover.sharp));
    sheet.height = Math.max(1, Math.round(bh * cover.sharp));
    const brush = sheet.getContext("2d");
    brush.setTransform(cover.sharp, 0, 0, cover.sharp, 0, 0);
    brush.clearRect(0, 0, bw, bh);
    brush.filter = this.filter || "none";
    const k = bw / crop.w;
    this.original.draw(brush, {x: -(crop.x - original.x) * k, y: -(crop.y - original.y) * k, w: original.w * k, h: original.h * k});
    const blurred = this._blurCanvas || (this._blurCanvas = document.createElement("canvas"));
    blurred.width = box.width;
    blurred.height = box.height;
    const pen = blurred.getContext("2d");
    pen.setTransform(pixels, 0, 0, pixels, -box.left, -box.top);
    pen.filter = `blur(${deviation}px)`;
    pen.drawImage(sheet, bx, by, bw, bh);
  }

  // the crop solid, the output's frame dashed, the tool's box with its handles and its size in pixels under it
  _drawBoxes(context, edit){
    const line = 1.5 / this.zoom.scale;
    const stroke = (rect, dashed) => {
      context.setLineDash(dashed ? [6 / this.zoom.scale, 4 / this.zoom.scale] : []);
      context.strokeStyle = "rgba(0,0,0,0.55)";
      context.lineWidth = line * 2.4;
      context.strokeRect(rect.x, rect.y, rect.w, rect.h);
      context.strokeStyle = "#fff";
      context.lineWidth = line;
      context.strokeRect(rect.x, rect.y, rect.w, rect.h);
    };
    context.save();
    if(this.boxes.crop || this.tool === "crop") stroke(edit.crop, false);
    if(this.boxes.expand || this.tool === "expand") stroke(edit.frame, true);
    const active = this.tool === "crop" ? edit.crop : this.tool === "expand" ? edit.frame : null;
    if(active){
      context.setLineDash([]);
      if(this.dragging && this.dragging.box){
        context.strokeStyle = "rgba(255,255,255,0.35)";
        context.lineWidth = line / 1.5;
        context.beginPath();
        for(const third of [1 / 3, 2 / 3]){
          context.moveTo(active.x + active.w * third, active.y); context.lineTo(active.x + active.w * third, active.y + active.h);
          context.moveTo(active.x, active.y + active.h * third); context.lineTo(active.x + active.w, active.y + active.h * third);
        }
        context.stroke();
      }
      const size = HANDLE / this.zoom.scale;
      context.fillStyle = "#fff";
      context.strokeStyle = "rgba(0,0,0,0.6)";
      context.lineWidth = 1 / this.zoom.scale;
      for(const [fx, fy] of [[0, 0], [0.5, 0], [1, 0], [1, 0.5], [1, 1], [0.5, 1], [0, 1], [0, 0.5]]){
        const x = active.x + active.w * fx - size / 2, y = active.y + active.h * fy - size / 2;
        context.fillRect(x, y, size, size);
        context.strokeRect(x, y, size, size);
      }
      const pixels = boxPixels(this.boxes, this.original.size, this.original.kind === "video");
      const shown = this.tool === "crop" ? pixels.picture : pixels.output;
      const text = `${shown.w} × ${shown.h}`;
      context.font = `${11 / this.zoom.scale}px system-ui, sans-serif`;
      context.textBaseline = "top";
      const width = context.measureText(text).width, pad = 5 / this.zoom.scale;
      const x = active.x + active.w / 2 - width / 2 - pad, y = active.y + active.h + 6 / this.zoom.scale;
      context.fillStyle = "rgba(0,0,0,0.65)";
      context.fillRect(x, y, width + 2 * pad, 18 / this.zoom.scale);
      context.fillStyle = "#fff";
      context.fillText(text, x + pad, y + 4 / this.zoom.scale);
    }
    context.restore();
  }

  // what a press at point grabs on the tool's box: a corner or an edge (n, s, e, w and their pairs), its inside ("move"),
  // or for the crop the original around it ("new", a box drawn from there)
  _grab(point){
    const plan = this.layout();
    if(!this.tool || !plan.edit) return null;
    const edit = plan.edit;
    const world = {x: (point.x - this.zoom.x) / this.zoom.scale, y: (point.y - this.zoom.y) / this.zoom.scale};
    const rect = this.tool === "crop" ? edit.crop : edit.frame;
    const reach = HANDLE_GRAB / this.zoom.scale;
    const near = (a, b) => Math.abs(a - b) <= reach;
    const inX = world.x >= rect.x - reach && world.x <= rect.x + rect.w + reach;
    const inY = world.y >= rect.y - reach && world.y <= rect.y + rect.h + reach;
    let handle = (inX && near(world.y, rect.y) ? "n" : inX && near(world.y, rect.y + rect.h) ? "s" : "")
               + (inY && near(world.x, rect.x) ? "w" : inY && near(world.x, rect.x + rect.w) ? "e" : "");
    const inside = (box, at) => at.x > box.x && at.x < box.x + box.w && at.y > box.y && at.y < box.y + box.h;
    if(!handle && inside(rect, world)) handle = "move";
    if(!handle && this.tool === "crop" && inside(edit.original, world)) handle = "new";
    if(!handle) return null;
    const start = {x: (world.x - edit.original.x) / edit.original.w, y: (world.y - edit.original.y) / edit.original.h};
    return {box: this.tool, handle, start, original: edit.original, from: {...this.boxes}};
  }

  // the boxes as a drag of handle from start to f leaves them (fractions of the original): a crop stays inside the original
  // and an expand's frame around the crop's picture; shift keeps a corner's box its shape
  _dragged(drag, f, shift){
    const size = this.original.size, dx = f.x - drag.start.x, dy = f.y - drag.start.y;
    const handle = drag.handle;
    const crop = drag.from.crop || WHOLE;
    if(drag.box === "crop"){
      let {x1, y1, x2, y2} = crop;
      const minW = 2 / size.w, minH = 2 / size.h;
      if(handle === "new"){
        x1 = clamp(Math.min(drag.start.x, f.x), 0, 1); x2 = clamp(Math.max(drag.start.x, f.x), 0, 1);
        y1 = clamp(Math.min(drag.start.y, f.y), 0, 1); y2 = clamp(Math.max(drag.start.y, f.y), 0, 1);
        if(x2 - x1 < minW || y2 - y1 < minH) return drag.from;
      } else if(handle === "move"){
        const w = x2 - x1, h = y2 - y1;
        x1 = clamp(x1 + dx, 0, 1 - w); y1 = clamp(y1 + dy, 0, 1 - h); x2 = x1 + w; y2 = y1 + h;
      } else {
        if(handle.includes("w")) x1 = clamp(x1 + dx, 0, x2 - minW);
        if(handle.includes("e")) x2 = clamp(x2 + dx, x1 + minW, 1);
        if(handle.includes("n")) y1 = clamp(y1 + dy, 0, y2 - minH);
        if(handle.includes("s")) y2 = clamp(y2 + dy, y1 + minH, 1);
        if(shift && handle.length === 2) ({x1, y1, x2, y2} = keepShape(crop, {x1, y1, x2, y2}, handle, size, WHOLE, null));
      }
      const whole = x1 <= 1e-6 && y1 <= 1e-6 && x2 >= 1 - 1e-6 && y2 >= 1 - 1e-6;
      return {crop: whole ? null : {x1, y1, x2, y2}, expand: drag.from.expand};
    }
    const frame = frameOf(drag.from);
    let {x1, y1, x2, y2} = frame;
    if(handle === "move"){
      const mx = clamp(dx, crop.x2 - frame.x2, crop.x1 - frame.x1), my = clamp(dy, crop.y2 - frame.y2, crop.y1 - frame.y1);
      x1 += mx; x2 += mx; y1 += my; y2 += my;
    } else {
      if(handle.includes("w")) x1 = Math.min(frame.x1 + dx, crop.x1);
      if(handle.includes("e")) x2 = Math.max(frame.x2 + dx, crop.x2);
      if(handle.includes("n")) y1 = Math.min(frame.y1 + dy, crop.y1);
      if(handle.includes("s")) y2 = Math.max(frame.y2 + dy, crop.y2);
      if(shift && handle.length === 2) ({x1, y1, x2, y2} = keepShape(frame, {x1, y1, x2, y2}, handle, size, null, crop));
    }
    const w = crop.x2 - crop.x1, h = crop.y2 - crop.y1;
    const expand = {x1: (x1 - crop.x1) / w, y1: (y1 - crop.y1) / h, x2: (x2 - crop.x1) / w, y2: (y2 - crop.y1) / h};
    const none = expand.x1 > -1e-6 && expand.y1 > -1e-6 && expand.x2 < 1 + 1e-6 && expand.y2 < 1 + 1e-6;
    return {crop: drag.from.crop, expand: none ? null : expand};
  }

  // the tool's box set to a shape (width:height): the largest crop of it centered in the original, or the smallest frame of
  // it centered around the picture
  shapeBox(tool, ratio){
    const size = this.original && this.original.size;
    if(!size || !size.w || !ratio) return;
    const even = this.original.kind === "video";
    if(tool === "crop"){
      const region = cropRegion(size, ratio, even ? "even" : "pixel");
      this.boxes = {crop: region ? {x1: region.x, y1: region.y, x2: region.x + region.w, y2: region.y + region.h} : null, expand: this.boxes.expand};
    } else {
      const picture = boxPixels({crop: this.boxes.crop}, size, even).picture;
      const wide = picture.w / picture.h > ratio;
      const grow = wide ? (picture.w / ratio / picture.h - 1) / 2 : (picture.h * ratio / picture.w - 1) / 2;
      this.boxes = {crop: this.boxes.crop, expand: grow <= 1e-6 ? null : wide ? {x1: 0, y1: -grow, x2: 1, y2: 1 + grow} : {x1: -grow, y1: 0, x2: 1 + grow, y2: 1}};
    }
    this.render();
    if(this.onBoxes) this.onBoxes(this.boxes);
  }

  _drawDivider(context, x, h){
    context.save();
    context.strokeStyle = "rgba(0,0,0,0.6)";
    context.lineWidth = 3.5;
    context.beginPath();
    context.moveTo(x, 0);
    context.lineTo(x, h);
    context.stroke();
    context.strokeStyle = "rgba(255,255,255,0.95)";
    context.lineWidth = 1.5;
    context.beginPath();
    context.moveTo(x, 0);
    context.lineTo(x, h);
    context.stroke();
    context.fillStyle = "rgba(255,255,255,0.95)";
    context.strokeStyle = "rgba(0,0,0,0.6)";
    context.lineWidth = 2;
    context.beginPath();
    context.arc(x, h / 2, 6, 0, Math.PI * 2);
    context.fill();
    context.stroke();
    context.restore();
  }

  zoomAt(cx, cy, factor){
    const next = Math.min(16, Math.max(1, this.zoom.scale * factor));
    const ratio = next / this.zoom.scale;
    this.zoom.x = cx - (cx - this.zoom.x) * ratio;
    this.zoom.y = cy - (cy - this.zoom.y) * ratio;
    this.zoom.scale = next;
    if(next === 1){ this.zoom.x = 0; this.zoom.y = 0; }
    this.render();
  }

  _local(event){
    const box = this.canvas.getBoundingClientRect();
    return {x: event.clientX - box.left, y: event.clientY - box.top, w: box.width, h: box.height};
  }

  _bindPointers(){
    const canvas = this.canvas;
    canvas.style.touchAction = "none";
    canvas.onwheel = event => {
      event.preventDefault();
      const point = this._local(event);
      this.zoomAt(point.x, point.y, event.deltaY < 0 ? 1.2 : 1 / 1.2);
    };
    canvas.ondblclick = () => {this.zoom = {scale: 1, x: 0, y: 0}; this.render();};
    const cursors = {n: "ns-resize", s: "ns-resize", e: "ew-resize", w: "ew-resize", ne: "nesw-resize", sw: "nesw-resize", nw: "nwse-resize", se: "nwse-resize", move: "move", new: "crosshair"};
    canvas.onpointerdown = event => {
      const point = this._local(event);
      // the tool's box first: its handles, its inside, and for a crop the original around it
      const grab = this._grab(point);
      if(grab){
        this._space = this._spaceOf(this.original.size);
        this.dragging = grab;
      } else {
        const onDivider = this.view === "split" && this.comparing && Math.abs(point.x - point.w * this.divider) <= DIVIDER_GRAB;
        this.dragging = onDivider ? {divider: true} : {pan: true, x: event.clientX - this.zoom.x, y: event.clientY - this.zoom.y};
      }
      if(canvas.setPointerCapture) canvas.setPointerCapture(event.pointerId);
    };
    canvas.onpointermove = event => {
      if(!this.dragging){
        const point = this._local(event);
        const grab = this._grab(point);
        const onDivider = this.view === "split" && this.comparing && Math.abs(point.x - point.w * this.divider) <= DIVIDER_GRAB;
        canvas.style.cursor = grab ? cursors[grab.handle] : onDivider ? "ew-resize" : "grab";
        return;
      }
      if(this.dragging.box){
        const point = this._local(event), drag = this.dragging;
        const world = {x: (point.x - this.zoom.x) / this.zoom.scale, y: (point.y - this.zoom.y) / this.zoom.scale};
        this.boxes = this._dragged(drag, {x: (world.x - drag.original.x) / drag.original.w, y: (world.y - drag.original.y) / drag.original.h}, event.shiftKey);
        this.render();
        if(this.onBoxes) this.onBoxes(this.boxes, true);
        return;
      }
      if(this.dragging.divider){
        const point = this._local(event);
        this.divider = Math.min(1, Math.max(0, point.x / point.w));
      } else {
        this.zoom.x = event.clientX - this.dragging.x;
        this.zoom.y = event.clientY - this.dragging.y;
      }
      this.render();
    };
    canvas.onpointerup = () => {
      const edited = this.dragging && this.dragging.box;
      this.dragging = null;
      if(!edited) return;
      // the drag is over: the space fits the boxes again
      this._space = null;
      this.render();
      if(this.onBoxes) this.onBoxes(this.boxes, false);
    };
  }

  destroy(){
    this.destroyed = true;
    this.playing = false;
    [this.original, this.result].filter(Boolean).forEach(source => {
      if(source.destroy) source.destroy();
      else if(source.pause) source.pause();
    });
    this.canvas.onwheel = this.canvas.onpointerdown = this.canvas.onpointermove = this.canvas.onpointerup = this.canvas.ondblclick = null;
    this.original = this.result = null;
  }
}
