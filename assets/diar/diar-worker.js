/* 拾音 · 本地说话人分离 worker
 * 模型：pyannote segmentation-3.0（ONNX，5.8MB） + CAM++ 中文声纹（ONNX，27MB）
 * 运行时：onnxruntime-web 1.20.1（wasm，单线程）
 * 全程在本机浏览器运行，音频不上传。
 */
"use strict";
let ORT = null, segSess = null, embSess = null;
let segIn = "", segOut = "", embIn = "", embOut = "";
let canceled = 0;

/* ---------------- Kaldi 风格 fbank（80 维，25ms/10ms，povey，snip_edges=false） ---------------- */
const FB_SR = 16000, FB_LEN = 400, FB_SHIFT = 160, FB_FFT = 512, FB_BINS = 80;
const FB_LOW = 20, FB_HIGH = 7600;
const fbankCfg = (() => {
  const mel = f => 1127 * Math.log(1 + f / 700);
  const mlo = mel(FB_LOW), mhi = mel(FB_HIGH);
  const delta = (mhi - mlo) / (FB_BINS + 1);
  const width = FB_SR / FB_FFT;
  const half = FB_FFT / 2 + 1;
  const banks = new Float32Array(FB_BINS * half);
  for (let b = 0; b < FB_BINS; b++) {
    const left = mlo + b * delta, center = left + delta, right = center + delta;
    for (let i = 0; i < half; i++) {
      const m = mel(i * width);
      let w = 0;
      if (m > left && m < right) w = m <= center ? (m - left) / (center - left) : (right - m) / (right - center);
      banks[b * half + i] = w;
    }
  }
  const win = new Float64Array(FB_LEN);
  for (let i = 0; i < FB_LEN; i++) win[i] = Math.pow(0.5 - 0.5 * Math.cos(2 * Math.PI * i / (FB_LEN - 1)), 0.85);
  // FFT 位反转与旋转因子
  const bitrev = new Uint16Array(FB_FFT);
  for (let i = 0; i < FB_FFT; i++) {
    let x = i, r = 0;
    for (let k = 0; k < 9; k++) { r = (r << 1) | (x & 1); x >>= 1; }
    bitrev[i] = r;
  }
  return { banks, win, bitrev, half };
})();

function fft512(re, im) {
  const n = FB_FFT, { bitrev } = fbankCfg;
  for (let i = 1; i < n; i++) {
    const j = bitrev[i];
    if (i < j) {
      let t = re[i]; re[i] = re[j]; re[j] = t;
      t = im[i]; im[i] = im[j]; im[j] = t;
    }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len;
    const wr = Math.cos(ang), wi = Math.sin(ang);
    const half = len >> 1;
    for (let i = 0; i < n; i += len) {
      let cr = 1, ci = 0;
      for (let k = 0; k < half; k++) {
        const ar = re[i + k], ai = im[i + k];
        const br = re[i + k + half] * cr - im[i + k + half] * ci;
        const bi = re[i + k + half] * ci + im[i + k + half] * cr;
        re[i + k] = ar + br; im[i + k] = ai + bi;
        re[i + k + half] = ar - br; im[i + k + half] = ai - bi;
        const ncr = cr * wr - ci * wi;
        ci = cr * wi + ci * wr; cr = ncr;
      }
    }
  }
}

const FB_EPS = 1.1920929e-7;
function computeFbank(x, n) {
  const numFrames = Math.floor((n + FB_SHIFT / 2) / FB_SHIFT);
  const out = new Float32Array(numFrames * FB_BINS);
  const { banks, win, half } = fbankCfg;
  const frame = new Float64Array(FB_LEN);
  const re = new Float64Array(FB_FFT), im = new Float64Array(FB_FFT);
  const pow = new Float64Array(half);
  const PRE = 0.97;
  for (let f = 0; f < numFrames; f++) {
    const start = f * FB_SHIFT - (FB_LEN >> 1);
    let mean = 0;
    for (let k = 0; k < FB_LEN; k++) {
      let idx = start + k;
      if (idx < 0) idx = -idx;
      else if (idx >= n) idx = 2 * n - 2 - idx;
      if (idx < 0) idx = 0; else if (idx >= n) idx = n - 1;
      const v = x[idx];
      frame[k] = v; mean += v;
    }
    mean /= FB_LEN;
    // 去直流 + 预加重 + 窗
    let prev = frame[0] - mean;
    for (let k = 0; k < FB_LEN; k++) {
      const cur = frame[k] - mean;
      const v = (k === 0 ? cur * (1 - PRE) : cur - PRE * prev) * win[k];
      prev = cur;
      re[k] = v; im[k] = 0;
    }
    for (let k = FB_LEN; k < FB_FFT; k++) { re[k] = 0; im[k] = 0; }
    fft512(re, im);
    for (let k = 0; k < half; k++) pow[k] = re[k] * re[k] + im[k] * im[k];
    const base = f * FB_BINS;
    for (let b = 0; b < FB_BINS; b++) {
      const off = b * half;
      let e = 0;
      for (let k = 0; k < half; k++) e += pow[k] * banks[off + k];
      out[base + b] = Math.log(e > FB_EPS ? e : FB_EPS);
    }
  }
  return { data: out, frames: numFrames };
}

/* ---------------- 模型推理 ---------------- */
async function fetchBuf(url, what) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${what} 下载失败 HTTP ${r.status}`);
  const total = +r.headers.get("Content-Length") || 0;
  if (!r.body || !total) { const b = await r.arrayBuffer(); self.postMessage({ type: "load", what, loaded: b.byteLength, total: b.byteLength }); return b; }
  const rd = r.body.getReader();
  const parts = []; let got = 0, last = 0;
  for (;;) {
    const { done, value } = await rd.read();
    if (done) break;
    parts.push(value); got += value.length;
    if (got - last > 512 * 1024 || got === total) { last = got; self.postMessage({ type: "load", what, loaded: got, total }); }
  }
  const out = new Uint8Array(got);
  let off = 0;
  for (const p of parts) { out.set(p, off); off += p.length; }
  return out.buffer;
}

async function initModels(base, q) {
  const asset = name => base + name + (q || "");
  if (!self.ort) importScripts(asset("ort.wasm.min.js"));
  ORT = self.ort;
  ORT.env.wasm.numThreads = 1;
  ORT.env.wasm.wasmPaths = { wasm: asset("ort-wasm-simd-threaded.wasm"), mjs: asset("ort-wasm-simd-threaded.mjs") };
  self.postMessage({ type: "stage", stage: "loading", what: "seg" });
  const segBuf = await fetchBuf(asset("seg.onnx"), "seg");
  segSess = await ORT.InferenceSession.create(segBuf, { executionProviders: ["wasm"] });
  segIn = segSess.inputNames[0]; segOut = segSess.outputNames[0];
  self.postMessage({ type: "stage", stage: "loading", what: "emb" });
  const embBuf = await fetchBuf(asset("campplus.onnx"), "emb");
  embSess = await ORT.InferenceSession.create(embBuf, { executionProviders: ["wasm"] });
  embIn = embSess.inputNames[0]; embOut = embSess.outputNames[0];
  self.postMessage({ type: "loaded" });
}

/* ---------------- 说话人分离主流程 ---------------- */
const SEG_SR = 16000, WIN = 160000, SHIFT = 16000, RF_SHIFT = 270;
const N_SPK = 3, N_CLS = 7;
const POWERSET = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [1, 0, 1], [0, 1, 1]];
const CLUSTER_THRESH = 0.5;

async function runDiar(pcm) {
  const n = pcm.length;
  const dur = n / SEG_SR;
  // 1) 滑动窗口切块
  const offs = [];
  if (n <= WIN) offs.push(0);
  else {
    for (let o = 0; o <= n - WIN; o += SHIFT) offs.push(o);
    if (offs[offs.length - 1] + WIN < n) offs.push(offs[offs.length - 1] + SHIFT);
  }
  const numChunks = offs.length;
  const BATCH = 4;
  let framesPerChunk = 0;
  const labels = []; // per chunk: Uint8Array(frames * 3)
  for (let b = 0; b < numChunks; b += BATCH) {
    if (canceled) throw new Error("canceled");
    const bs = Math.min(BATCH, numChunks - b);
    const x = new Float32Array(bs * WIN);
    for (let i = 0; i < bs; i++) {
      const o = offs[b + i], len = Math.min(WIN, n - o);
      x.set(pcm.subarray(o, o + len), i * WIN);
    }
    const tensor = new ORT.Tensor("float32", x, [bs, 1, WIN]);
    const y = await segSess.run({ [segIn]: tensor });
    const out = y[segOut];
    framesPerChunk = out.dims[1];
    const data = out.data, cls = out.dims[2];
    for (let i = 0; i < bs; i++) {
      const lab = new Uint8Array(framesPerChunk * N_SPK);
      for (let f = 0; f < framesPerChunk; f++) {
        const base = (i * framesPerChunk + f) * cls;
        let best = data[base], bi = 0;
        for (let c = 1; c < N_CLS; c++) { const v = data[base + c]; if (v > best) { best = v; bi = c; } }
        const m = POWERSET[bi];
        lab[f * 3] = m[0]; lab[f * 3 + 1] = m[1]; lab[f * 3 + 2] = m[2];
      }
      labels.push(lab);
    }
    self.postMessage({ type: "progress", phase: "seg", done: Math.min(1, (b + bs) / numChunks) });
  }

  // 2) 每个 (chunk, 本地说话人) 抽声纹
  const embArr = [], pairs = [];
  for (let i = 0; i < numChunks; i++) {
    if (canceled) throw new Error("canceled");
    const lab = labels[i];
    const chunkOff = offs[i];
    for (let s = 0; s < N_SPK; s++) {
      let cnt = 0;
      for (let f = 0; f < framesPerChunk; f++) cnt += lab[f * 3 + s];
      if (cnt < 10) continue;
      const pieces = [];
      let runStart = -1;
      for (let f = 0; f <= framesPerChunk; f++) {
        const on = f < framesPerChunk && lab[f * 3 + s] === 1;
        if (on && runStart < 0) runStart = f;
        else if (!on && runStart >= 0) {
          const a = chunkOff + Math.floor(runStart / framesPerChunk * WIN);
          const b = chunkOff + Math.floor(f / framesPerChunk * WIN);
          if (b > a) pieces.push(pcm.subarray(a, Math.min(b, n)));
          runStart = -1;
        }
      }
      let total = 0;
      for (const p of pieces) total += p.length;
      if (total < 1600) continue;
      const buf = new Float32Array(total);
      let off = 0;
      for (const p of pieces) { buf.set(p, off); off += p.length; }
      const fb = computeFbank(buf, total);
      if (fb.frames < 3) continue;
      // global-mean：每个维度减去均值
      const F = fb.frames, dim = FB_BINS;
      const mean = new Float32Array(dim);
      for (let t = 0; t < F; t++) {
        const base = t * dim;
        for (let d = 0; d < dim; d++) mean[d] += fb.data[base + d];
      }
      for (let d = 0; d < dim; d++) mean[d] /= F;
      for (let t = 0; t < F; t++) {
        const base = t * dim;
        for (let d = 0; d < dim; d++) fb.data[base + d] -= mean[d];
      }
      const feats = new ORT.Tensor("float32", fb.data, [1, F, dim]);
      const eo = await embSess.run({ [embIn]: feats });
      const emb = eo[embOut].data; // 192
      let nrm = 0;
      for (let k = 0; k < emb.length; k++) nrm += emb[k] * emb[k];
      nrm = Math.sqrt(nrm) || 1;
      for (let k = 0; k < emb.length; k++) emb[k] /= nrm;
      embArr.push(emb.slice());
      pairs.push([i, s]);
    }
    self.postMessage({ type: "progress", phase: "emb", done: (i + 1) / numChunks });
  }

  // 3) 层次聚类（余弦平均连接 + Lance-Williams 更新）
  const m = embArr.length;
  const dim = m ? embArr[0].length : 192;
  const clusterOfEmb = new Int32Array(m);
  if (m === 0) return { segments: [], nspk: 0 };
  const S = new Float32Array(m * m);
  for (let a = 0; a < m; a++) for (let b = a + 1; b < m; b++) {
    let d = 0;
    for (let k = 0; k < dim; k++) d += embArr[a][k] * embArr[b][k];
    S[a * m + b] = S[b * m + a] = d;
  }
  const active = new Uint8Array(m).fill(1), sz = new Int32Array(m).fill(1);
  const root = new Int32Array(m);
  for (let a = 0; a < m; a++) root[a] = a;
  let live = m;
  while (live > 1) {
    let best = -2, bi = -1, bj = -1;
    for (let a = 0; a < m; a++) if (active[a]) for (let b = a + 1; b < m; b++) if (active[b]) {
      const v = S[a * m + b];
      if (v > best) { best = v; bi = a; bj = b; }
    }
    if (bi < 0 || best < CLUSTER_THRESH) break;
    const na = sz[bi], nb = sz[bj];
    for (let k = 0; k < m; k++) if (active[k] && k !== bi && k !== bj) {
      const v = (na * S[bi * m + k] + nb * S[bj * m + k]) / (na + nb);
      S[bi * m + k] = S[k * m + bi] = v;
    }
    sz[bi] = na + nb; active[bj] = 0; live--;
    for (let a = 0; a < m; a++) if (root[a] === bj) root[a] = bi;
  }
  for (let a = 0; a < m; a++) clusterOfEmb[a] = root[a];

  // 4) 归并帧级说话人活动
  const totalFrames = Math.floor((WIN + (numChunks - 1) * SHIFT) / RF_SHIFT) + 1;
  const act = new Float32Array(totalFrames * m);
  const cnt = new Float32Array(totalFrames);
  for (let a = 0; a < m; a++) {
    const [i, s] = pairs[a];
    const c = clusterOfEmb[a], lab = labels[i];
    const start = Math.round(i * SHIFT / RF_SHIFT);
    const end = Math.min(totalFrames, start + framesPerChunk);
    for (let f = 0; f < end - start; f++) if (lab[f * 3 + s]) act[(start + f) * m + c] += 1;
  }
  for (let i = 0; i < numChunks; i++) {
    const start = Math.round(i * SHIFT / RF_SHIFT);
    const end = Math.min(totalFrames, start + framesPerChunk);
    for (let f = start; f < end; f++) cnt[f] += 1;
  }

  // 5) 帧 → 时间段
  const segs = [];
  const seen = new Set();
  for (let a = 0; a < m; a++) {
    const [i, s] = pairs[a];
    const c = clusterOfEmb[a];
    if (seen.has(c)) continue;
    seen.add(c);
    let st = -1;
    for (let f = 0; f <= totalFrames; f++) {
      const on = f < totalFrames && cnt[f] > 0 && (act[f * m + c] / cnt[f]) > 0.5;
      if (on && st < 0) st = f;
      else if (!on && st >= 0) {
        segs.push([st * RF_SHIFT / SEG_SR, f * RF_SHIFT / SEG_SR, c]);
        st = -1;
      }
    }
  }
  // 6) 合并同人短间隔、滤掉过短段
  segs.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const s of segs) {
    const last = merged[merged.length - 1];
    if (last && last[2] === s[2] && s[0] - last[1] <= 0.5) last[1] = Math.max(last[1], s[1]);
    else merged.push(s.slice());
  }
  // 按首次出现顺序重编号 speakable 簇
  const order = new Map();
  const out = [];
  for (const s of merged) {
    if (s[1] - s[0] < 0.2) continue;
    if (!order.has(s[2])) order.set(s[2], order.size);
    out.push({ s: +s[0].toFixed(2), e: +s[1].toFixed(2), spk: order.get(s[2]) });
  }
  // 丢弃总共出现不足 0.5 秒的簇
  const tot = new Map();
  for (const seg of out) tot.set(seg.spk, (tot.get(seg.spk) || 0) + (seg.e - seg.s));
  const keep = [...tot.entries()].filter(([, v]) => v >= 0.5).map(([k]) => k).sort((a, b) => a - b);
  const remap = new Map(keep.map((k, idx) => [k, idx]));
  const final = out.filter(s => remap.has(s.spk)).map(s => ({ s: s.s, e: s.e, spk: remap.get(s.spk) }));
  return { segments: final, nspk: keep.length, dur };
}

self.onmessage = async ev => {
  const msg = ev.data;
  if (msg.type === "init") {
    try { await initModels(msg.base, msg.q); }
    catch (e) { self.postMessage({ type: "error", text: String(e && e.message || e) }); }
  } else if (msg.type === "run") {
    canceled = 0;
    try {
      const res = await runDiar(msg.pcm);
      self.postMessage({ type: "result", ...res });
    } catch (e) {
      self.postMessage({ type: "error", text: String(e && e.message || e) });
    }
  } else if (msg.type === "cancel") {
    canceled = 1;
  }
};
