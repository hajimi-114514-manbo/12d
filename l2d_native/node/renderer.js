// renderer.js —— 原型渲染进程
//
// 协议：stdin 收 JSON 命令（一行一条），stdout 输出二进制帧，stderr 打日志。
//
// 命令：
//   {"cmd":"load","path":"<model.json>"}                 -> {"ok":true,"w":W,"h":H}
//   {"cmd":"render","frame_id":N,"width":W,"height":H}   -> <二进制帧>
//   {"cmd":"quit"}                                        -> 退出
//
// 本原型**不做动作/表情/口型**（任务书明确排除），只渲固定状态的第 k 帧。
// 这足以回答「端到端多少钱」。

const fs = require('fs');
const path = require('path');
const readline = require('readline');
const createGL = require('gl');
const { PNG } = require('pngjs');
const zlib = require('zlib');
const { StateController } = require('./state_controller.js');
const { Animator } = require('./animator.js');

// ★ v3.11.1：live2d.min.js 路径**不再硬编码**（原先写死开发机绝对路径
//    `D:\work\puppet\webgal_games\asset_library\lib\live2d.min.js`，
//    换台机器就直接 ENOENT，node 后端整个不可用）。
//
// 解析顺序（高 -> 低），与 Python 侧 _find_sdk() 一致：
//   1. MUPPET_L2D_SDK          完整路径（Python 侧探测到后会注入这个）
//   2. MUPPET_L2D_ASSET_ROOT   素材库根 -> lib/live2d.min.js
//   3. 相对本脚本的几种布局     （发行版：与本文件同级 / 上级 / lib 子目录）
//   4. 开发机固定路径           （兜底，仅本机有效）
function resolveLib() {
  const cands = [];
  const envSdk = (process.env.MUPPET_L2D_SDK || '').trim();
  if (envSdk) cands.push(envSdk);
  const root = (process.env.MUPPET_L2D_ASSET_ROOT || '').trim();
  if (root) {
    cands.push(path.join(root, 'lib', 'live2d.min.js'));
    cands.push(path.join(root, 'live2d.min.js'));
  }
  // 相对本文件：node/ -> ../lib, ../../lib, 同目录
  const here = __dirname;
  for (const d of [here, path.join(here, 'lib'),
                   path.join(here, '..'), path.join(here, '..', 'lib'),
                   path.join(here, '..', '..'),
                   path.join(here, '..', '..', 'lib')]) {
    cands.push(path.join(d, 'live2d.min.js'));
  }
  // 开发机兜底
  cands.push('D:\\work\\puppet\\webgal_games\\asset_library\\lib\\live2d.min.js');
  for (const c of cands) {
    try {
      if (c && fs.existsSync(c)) return c;
    } catch (e) { /* ignore */ }
  }
  return null;
}

const LIB = resolveLib();
const HEADER_SIZE = 34;
const MAGIC = Buffer.from('MUPF', 'ascii');
const PROTO_VER = 1;

// 共享内存传帧（v3.11.2）
const SHM_HDR = 64;
const SHM_MAGIC = 0x4D55504D;    // 'MUPM'
let shmFd = null;                // 打开的文件描述符
let shmSlots = 2;
let shmPayload = 0;              // 每帧字节数
let shmSeq = 0;                  // 已写帧数（同时是序列号）
let shmPx = null;
let shmHdr = null;

// ── 浏览器垫片 ──────────────────────────────────────────────
let GL = null;
let W = 0, H = 0;

function buildEnv(w, h) {
  GL = createGL(w, h, { preserveDrawingBuffer: true, alpha: true });
  if (!GL) throw new Error('headless-gl 创建失败');
  GL.canvas = { width: w, height: h };

  const fakeCanvas = {
    width: w, height: h, style: {},
    getContext: (t) => (t === 'webgl' || t === 'experimental-webgl') ? GL : null,
    addEventListener() {}, removeEventListener() {},
  };
  const win = {};
  global.window = win;
  global.document = {
    createElement: (tag) => (tag === 'canvas' ? fakeCanvas : {}),
    querySelector: () => fakeCanvas, querySelectorAll: () => [fakeCanvas],
    getElementById: () => fakeCanvas,
    addEventListener() {}, body: { appendChild() {}, style: {} },
  };
  global.navigator = { userAgent: 'node', platform: 'Win32' };
  global.requestAnimationFrame = (cb) => setTimeout(() => cb(0), 16);

  const vm = require('vm');
  // ★★ 关键：live2d.min.js 启动时会 console.log 打印
  //      "Live2D 2.1.00_1" / "profile : Desktop" 等调试信息，
  //      这些**走 stdout**，会污染二进制帧通道。
  //      必须在执行前把 console 重定向到 stderr。
  const silentConsole = {
    log: (...a) => process.stderr.write('[sdk] ' + a.join(' ') + '\n'),
    info: (...a) => process.stderr.write('[sdk] ' + a.join(' ') + '\n'),
    warn: (...a) => process.stderr.write('[sdk:W] ' + a.join(' ') + '\n'),
    error: (...a) => process.stderr.write('[sdk:E] ' + a.join(' ') + '\n'),
    debug: () => {},
  };
  const ctx = vm.createContext({
    window: win, document: global.document, navigator: global.navigator,
    console: silentConsole,
    Math, Date, Array, Object, String, Number, Boolean, JSON,
    Error, TypeError, RangeError,
    Float32Array, Int32Array, Uint8Array, Uint16Array, Uint32Array,
    Int16Array, Int8Array, Uint8ClampedArray, Float64Array,
    ArrayBuffer, DataView, parseInt, parseFloat, isNaN, isFinite,
    setTimeout, clearTimeout, setInterval, clearInterval,
    requestAnimationFrame: global.requestAnimationFrame,
  });
  if (!LIB) {
    // 明确报错而不是让 readFileSync 抛 "path must be a string"：
    // 用户看到「找不到 live2d.min.js」才知道该怎么办。
    throw new Error(
      'live2d.min.js 未找到。请设置 MUPPET_L2D_SDK 指向该文件，'
      + '或把 live2d.min.js 放到 node/lib/ 下。'
      + '（也检查素材库路径是否配置正确）');
  }
  vm.runInContext(fs.readFileSync(LIB, 'utf8'), ctx, { filename: 'live2d.min.js' });
  // ★ v3.11.1：SDK 加载后校验关键符号。
  // live2d.min.js 是混淆过的，不同版本的导出符号可能不同；只要
  // Live2DModelWebGL 缺失，后面所有渲染都会以难懂的方式失败。
  // 在这里一次性给出可操作的错误。
  if (!win.Live2DModelWebGL) {
    const keys = Object.keys(win).filter((k) => /live|model/i.test(k));
    throw new Error(
      'live2d.min.js 里没有找到 Live2DModelWebGL 符号'
      + '（SDK 版本不兼容）。\n'
      + '  file: ' + LIB + '\n'
      + '  window 上相关的键: ' + (keys.length ? keys.join(', ') : '（无）')
      + '\n  -> 请换用与木偶工作室配套的 live2d.min.js；'
      + '或用 MUPPET_L2D_SDK 指向正确的文件');
  }
  return { win, LW: win.Live2DModelWebGL, L2D: win.Live2D };
}

// 纹理非透明像素比例（用于健康检查）
function _alphaRatio(png) {
  const d = png.data;
  const n = png.width * png.height;
  if (!n) return 0;
  let nz = 0;
  for (let k = 3; k < d.length; k += 4) if (d[k] > 0) nz++;
  return nz / n;
}

// 手动预乘 alpha（headless-gl 的 UNPACK_PREMULTIPLY_ALPHA_WEBGL 实测无效）
function _premultiply(png) {
  const d = png.data;
  const n = png.width * png.height * 4;
  for (let k = 0; k < n; k += 4) {
    const a = d[k + 3];
    if (a === 255) continue;
    if (a === 0) { d[k] = 0; d[k + 1] = 0; d[k + 2] = 0; continue; }
    d[k]     = Math.round(d[k]     * a / 255);
    d[k + 1] = Math.round(d[k + 1] * a / 255);
    d[k + 2] = Math.round(d[k + 2] * a / 255);
  }
}


// 反预乘 alpha：把 framebuffer 的预乘数据还原给 Python（非预乘语义）。
//
// 为什么必须做（2026-12-11 实测确认）：
//   · 纹理**必须预乘**才能消除白边（四联对比：A/D 有白边，B/C 干净）
//   · 但 Python 侧 paste_layer 做的是 rgb*a + dst*(1-a) —— **非预乘**语义
//   · 所以 Node 输出前必须反预乘，否则 Python 会再乘一次 alpha -> 边缘偏暗
//
// 实测（边缘像素 alpha 20~200）：
//   B 预乘输出 + Python 混合 -> 边缘亮度 97.11（内部 179.57，差 -82）
//   C 反预乘输出 + Python 混合 -> 边缘亮度 115.57（差 -64，更接近）
// ★ v3.11.2（性能）：反预乘查表优化，**逐字节零差异**。
//
// 实测（910x910 = 3.16 MB，含真实 alpha 分布）:
//   原实现（新分配 + 每像素除法）   3.009 ms
//   本实现（Float64 查表 + 原地）   2.008 ms   1.50x
//   逐字节对比: 0 差异
//
// **为什么查表必须用 Float64Array 而不是 Float32Array**:
//   JS 的 number 就是 IEEE double，`255 / a` 是精确 double 除法。
//   Float64Array 存的就是这个精确值 -> `Math.round(px[i] * F64[a])`
//   与原式 `Math.round(px[i] * (255/a))` **得到完全相同的整数**。
//   而 Float32Array 会先损失精度 -> 实测 385/3312400 字节差 1 级
//   （与之前 astype 截断踩的是同一类坑）。
//
// 另外两项零风险改动:
//   · 原地改写（省 3.16 MB 分配 + 一次全量 set 拷贝）
//   · Uint32 读 alpha（一次读 4 字节，省三次索引运算）
//
// 语义完全保持：
//   alpha=255 -> 不改（已是非预乘值）
//   alpha=0   -> rgb 置 0
//   其他      -> round(rgb * 255/a)，钳 255
const _INV255 = (function () {
  const t = new Float64Array(256);
  t[0] = 0;
  for (let a = 1; a < 256; a++) t[a] = 255.0 / a;   // 精确 double
  return t;
})();

function _unpremultiply(px) {
  const u32 = new Uint32Array(px.buffer, px.byteOffset, px.length >>> 2);
  const n = u32.length;
  for (let p = 0; p < n; p++) {
    const a = u32[p] >>> 24;              // alpha 在高字节（RGBA 小端）
    if (a === 255) continue;              // 快路径：已是非预乘
    if (a === 0) { u32[p] = 0; continue; }
    const i = p << 2;
    const f = _INV255[a];
    let v = Math.round(px[i] * f);
    px[i] = v > 255 ? 255 : v;
    v = Math.round(px[i + 1] * f);
    px[i + 1] = v > 255 ? 255 : v;
    v = Math.round(px[i + 2] * f);
    px[i + 2] = v > 255 ? 255 : v;
  }
  return px;                              // 原地返回
}

// ★ 运行时文件的期望 SHA-256（GPT 报告 P1-A 指出：文档说是硬约束，
//   但代码里从来没计算过哈希）。
//
// 为什么这是硬约束而不是保险：
//   本方案依赖 7 个**混淆后**的内部符号（Q.getGL / C.prototype._$ZT /
//   _$Uo / setMatrix / drawParamWebGL / clipManager.getMaskRenderTexture 等）。
//   换一个 build 版本这些符号可能全变，而且是**静默失效** ——
//   JS 找不到符号只返回 undefined，不报错。
//
// 所以必须在加载前校验，不匹配直接拒绝启动。
const RUNTIME_SHA256 = 'e4ea1f18bdd44b65394ffd5a1bab16982e88757d45134d1bd0737c8a6b3ddd08';

function _verifyRuntimeHash(runtimePath, expected) {
  const crypto = require('crypto');
  const buf = fs.readFileSync(runtimePath);
  const actual = crypto.createHash('sha256').update(buf).digest('hex');
  if (actual !== expected) {
    // ★ v3.11.1：**不匹配不再直接拒绝启动**
    //
    // 原行为是 throw，理由正当：live2d.min.js 是混淆过的，内部符号
    // （Live2DModelWebGL / CubismModel 等）依赖具体版本，换一个版本
    // 符号可能全变，硬跑会得到难以诊断的错。
    //
    // 但 live2d.min.js 来自**素材库**（asset_library/lib/），不是我们
    // 随包分发的文件 —— 其他用户的素材库可能是不同版本，哈希必然不同。
    // 直接 throw 等于「换个用户就启动不了」，而且报错信息是内部的
    // hash mismatch，用户完全无从下手。
    //
    // 改成：记录警告 + 置 _SDK_HASH_OK = false，继续尝试。
    //   · 符号仍然存在  -> 正常渲染（多数版本符号是稳定的）
    //   · 符号变了      -> 后面 buildEnv 里取不到 LW 时会给出
    //                      「SDK 符号缺失」的明确错误，比 hash 更可诊断
    // 想强制严格校验：设 MUPPET_L2D_STRICT=1
    const strict = String(process.env.MUPPET_L2D_STRICT || '').trim();
    const msg = 'live2d.min.js hash 与预期不同（可能素材库版本不同）\n'
      + '  file:     ' + runtimePath + '\n'
      + '  expected: ' + expected + '\n'
      + '  actual:   ' + actual;
    if (strict === '1' || strict.toLowerCase() === 'true') {
      throw new Error(msg + '\n  -> 已设 MUPPET_L2D_STRICT，拒绝启动');
    }
    process.stderr.write('[l2d] 警告: ' + msg + '\n'
      + '[l2d] 继续尝试启动（符号不匹配会另外报错）；'
      + '要严格校验请设 MUPPET_L2D_STRICT=1\n');
    global._SDK_HASH_OK = false;
    return;
  }
  global._SDK_HASH_OK = true;
}

// ── 适配器（所有混淆符号都封在这里，业务代码不碰）──────────
class Cubism2Adapter {
  constructor(w, h) {
    // ★ P1-A：先校验运行时文件，再建任何 GL 资源
    _verifyRuntimeHash(LIB, RUNTIME_SHA256);
    const e = buildEnv(w, h);
    this.win = e.win;
    this.LW = e.LW;
    this.L2D = e.L2D;
    this.W = w; this.H = h;
    this.model = null;
    this.dp = null;
    this.sc = null;          // StateController（动作/表情）
    this.anim = null;        // Animator（呼吸/眨眼/物理/口型）
    // ★ GPT P1-1：状态代际标识
    //   每次「换 clip / 换 motion / rebuild」都递增，
    //   水位线（_highK）与它绑定 -> 换代时自动归零，不会把新 clip
    //   的 k=0 误判成「重复帧」。
    this._generation = 0;
    this._diagOn = false;
    this._diagLines = [];
    this.mj = null;          // model.json
    this.baseDir = null;

    // 校验运行时符号是否齐全（SHA-256 固定的替代：检查关键符号存在）
    this._verifyRuntime();
  }

  _verifyRuntime() {
    const need = ['Live2DModelWebGL', 'Live2D'];
    for (const k of need) {
      if (!this.win[k]) throw new Error('运行时不完整：缺 window.' + k);
    }
    const proto = this.LW.prototype;
    // 着色器初始化入口（源码里是 C.prototype._$ZT）
    if (!proto) throw new Error('Live2DModelWebGL 无 prototype');
  }

  loadModel(modelJsonPath) {
    const mj = JSON.parse(fs.readFileSync(modelJsonPath, 'utf8'));
    const baseDir = path.dirname(modelJsonPath);
    this.mj = mj;
    this.baseDir = baseDir;
    this._modelJsonPath = modelJsonPath;   // 供 _rebuild 用

    // ① glContext 必须是能按 canvas 取到 gl 的结构
    this.L2D.glContext = new Proxy({},
      { get: (t, p) => p === 'length' ? 1 : GL, has: () => true });
    this.L2D.frameBuffers = [];
    // ★ 修正（2026-12-12）：改为 false，与 B1/B5 实测一致。
    //   历史注释说「对 WebGL 路径无效」，但那是 2D Canvas 路径的结论；
    //   为保持一致性和可复现性，统一用 false。
    this.L2D.IGNORE_CLIP = false;

    // ② 加载 .moc
    const mocPath = path.join(baseDir, mj.model);
    if (!fs.existsSync(mocPath)) throw new Error('.moc 不存在: ' + mocPath);
    const buf = fs.readFileSync(mocPath);
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
    const model = this.LW.loadModel(ab);
    if (!model) throw new Error('loadModel 返回 null');

    const dp = model.drawParamWebGL;
    if (!dp) throw new Error('无 drawParamWebGL');
    if (dp.gl !== GL) dp.setGL(GL);
    dp.glno = 0;
    dp.firstDraw = true;

    // ③ clipManager
    const mc = model.getModelContext ? model.getModelContext() : model._$5S;
    const cm = mc && mc.clipManager;
    if (cm) {
      cm.curFrameNo = 0;
      const fb = GL.getParameter(GL.FRAMEBUFFER_BINDING);
      try { cm.getMaskRenderTexture(); } catch (e) { /* 某些模型无裁剪 */ }
      GL.bindFramebuffer(GL.FRAMEBUFFER, fb);
      // ★ 修正（2026-12-12，修立绘抖动）
      //
      // 原实现把 viewport 强制设成**输出尺寸**（this.W x this.H，如 910x910），
      // 但 clip mask 渲染到的是模型自己的 canvas framebuffer（2000x2500）。
      //
      // viewport 比 framebuffer 小 -> mask 只画在左下角一小块 ->
      // 裁剪区域算错 -> 立绘身上出现周期性的像素增减（抖动）。
      //
      // 实测证据（6话 0~30s）：
      //   立绘非透明像素数 NODE 103.5k~104.5k 来回跳（幅度 900）
      //   TWE  105.7k~106.1k 平稳（幅度 400）
      //   且 NODE 系统性少 1600 px（裁剪吃掉了立绘边缘）
      //
      // 正确做法：viewport 必须匹配 mask framebuffer 的实际尺寸。
      const orig = cm.setupClip;
      // 闭包捕获输出尺寸（setupClip 里的 this 不指向 adapter）
      const OUT_W = this.W, OUT_H = this.H;
      cm.setupClip = function (m, d) {
        orig.call(cm, m, d);
        // mask framebuffer 尺寸 = 模型 canvas（2000x2500），不是输出尺寸
        let mw = 0, mh = 0;
        try {
          mw = m.getCanvasWidth();
          mh = m.getCanvasHeight();
        } catch (e) { /* 忽略 */ }
        if (!mw || !mh) { mw = OUT_W; mh = OUT_H; }
        d.gl.viewport(0, 0, mw, mh);
      };
    }

    // ④ 纹理
    const texs = mj.textures || [];
    this._texStats = [];          // 纹理健康检查结果（供 load 返回）
    for (let i = 0; i < texs.length; i++) {
      const tp = path.join(baseDir, texs[i]);
      const tid = GL.createTexture();
      GL.bindTexture(GL.TEXTURE_2D, tid);
      GL.pixelStorei(GL.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      GL.pixelStorei(GL.UNPACK_FLIP_Y_WEBGL, true);
      if (fs.existsSync(tp)) {
        const png = PNG.sync.read(fs.readFileSync(tp));
        // ★ 纹理健康检查（2026-12-12，87 个模型实测后加的）
        //
        // 起因：Harmony_Parade_爱音 渲染只有 0.35% 非透明像素，
        // 查了半天渲染流程全都正常（draw calls 465、alpha 参数正常、
        // GLerr=0、zero-verts=0），最后发现是**纹理文件本身是空的**：
        //
        //   texture_00.png   18.3 KB  非透明 0.3%   （正常模型 103.6 KB / 35.3%）
        //   texture_01.png    4.1 KB  非透明 0.0%   （正常模型  65.5 KB / 24.0%）
        //
        // 而它的 _thumb.png 显示的是完整立绘（91 KB）—— 素材本身损坏。
        //
        // 这种模型如果不检查，会「成功地渲染出空白」，导出后才发现，
        // 排查成本极高。所以在加载阶段就明确报错。
        const texNz = _alphaRatio(png);
        this._texStats.push({ file: texs[i], ratio: texNz });
        if (texNz < 0.02) {
          throw new Error(
            '纹理疑似损坏: ' + texs[i] + ' 非透明仅 ' +
            (texNz * 100).toFixed(2) + '%（正常应 > 20%）。' +
            ' 该模型素材不完整，无法渲染。');
        }
        // ★ 手动预乘 alpha（2026-12-11 修白边，用户报「各组块之间有白边」）
        //
        // SDK 的 blendFunc 是 (ONE, ONE_MINUS_SRC_ALPHA) —— 预乘模式。
        // 纹理不预乘会让组块边缘过亮。
        // headless-gl 的 UNPACK_PREMULTIPLY_ALPHA_WEBGL 实测无效，只能手动做。
        //
        // 实测：内部白边 43308 px (15.74%) -> 7307 px (2.66%)，减少 83%
        _premultiply(png);
        GL.texImage2D(GL.TEXTURE_2D, 0, GL.RGBA, png.width, png.height, 0,
                      GL.RGBA, GL.UNSIGNED_BYTE, new Uint8Array(png.data));
      } else {
        throw new Error('纹理不存在: ' + tp);
      }
      GL.texParameteri(GL.TEXTURE_2D, GL.TEXTURE_MIN_FILTER, GL.LINEAR);
      GL.texParameteri(GL.TEXTURE_2D, GL.TEXTURE_MAG_FILTER, GL.LINEAR);
      GL.texParameteri(GL.TEXTURE_2D, GL.TEXTURE_WRAP_S, GL.CLAMP_TO_EDGE);
      GL.texParameteri(GL.TEXTURE_2D, GL.TEXTURE_WRAP_T, GL.CLAMP_TO_EDGE);
      model.setTexture(i, tid);
    }

    // ⑤ ★ 手动触发 initShader
    dp._$ZT();

    // ⑥ 校验（把静默失败变成显式报错）
    this._verifyShaders(dp);

    this.model = model;
    this.dp = dp;
    this.canvasW = model.getCanvasWidth();
    this.canvasH = model.getCanvasHeight();

    // ⑦ 测顶点范围（渲染一次，hook _$Uo 收集）
    this.bounds = this._measureBounds();

    // ⑧ StateController（动作/表情）
    this.sc = new StateController(
      { win: this.win, LW: this.LW, L2D: this.L2D },
      model, baseDir, mj);

    // ⑨ Animator（呼吸/眨眼/物理/口型）
    //    对齐 WebGAL ModelInternal.update 的四套机制
    this.anim = new Animator(
      { win: this.win, LW: this.LW, L2D: this.L2D },
      model, baseDir, mj);
    // 创建后立刻拨钟，避免 clock_readback 是真实墙钟
    if (this.anim && this.anim.tickClock) this.anim.tickClock();
    log('[node] animator: breath=' +
        (this.anim.breath._params.length) +
        ' blink=' + (this.anim.blink._params.length) +
        ' physics=' + (this.anim.physics.hairs.length) +
        ' mouth=' + (this.anim.lip.name));

    return { w: this.W, h: this.H,
             canvasW: this.canvasW, canvasH: this.canvasH,
             textures: texs.length, bounds: this.bounds,
             texStats: this._texStats || [] };
  }

  _verifyShaders(dp) {
    const checks = [
      ['shaderProgram', dp.shaderProgram],
      ['a_position_Loc', dp.a_position_Loc],
      ['a_texCoord_Loc', dp.a_texCoord_Loc],
      ['u_matrix_Loc', dp.u_matrix_Loc],
      ['s_texture0_Loc', dp.s_texture0_Loc],
    ];
    for (const [name, v] of checks) {
      if (v === null || v === undefined) {
        throw new Error('着色器未初始化：dp.' + name + ' 是 ' + v +
                        '（说明 _$ZT() 没生效）');
      }
    }
    const err = GL.getError();
    if (err !== 0) throw new Error('GL error = ' + err);
  }

  _measureBounds() {
    let minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9;
    let n = 0;
    const dp = this.dp;
    const orig = dp._$Uo.bind(dp);
    dp._$Uo = function (aS, aT, aL, aU, aV, aN, aM, aO) {
      n++;
      if (aU && aU.length >= 2) {
        for (let i = 0; i < aU.length; i += 2) {
          const x = aU[i], y = aU[i + 1];
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
      return orig(aS, aT, aL, aU, aV, aN, aM, aO);
    };

    // 用单位矩阵渲一次，让 _$Uo 被调用
    this.model.setMatrix(new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]));
    this.model.update(1000 / 30);
    GL.clearColor(0, 0, 0, 0);
    GL.clear(GL.COLOR_BUFFER_BIT);
    this.model.draw();

    dp._$Uo = orig;
    if (n === 0 || minX > maxX) {
      throw new Error('_$Uo 未被调用或顶点范围无效（n=' + n + '）');
    }
    // ★ 关键（2026-12-12 修抖动）：_measureBounds 里调了一次 model.update()，
    //   会推进物理。而 loadModel 之后 _lastK 是 undefined，
    //   renderFrame 又从头开始推 -> 物理比首次多走一步。
    //   重建时这会导致「重建后走 k 步 != 首次走 k 步」。
    //   这里把「已推进的步数」记下来，让 renderFrame 知道起点。
    this._boundsSteps = 1;

    return { minX, maxX, minY, maxY,
             w: maxX - minX, h: maxY - minY, drawCalls: n };
  }

  // 重建模型（回拖时用）
  //
  // 为什么必须重建而不是 reset：SDK 没有可靠的物理/参数重置接口。
  // reset 后走 1 步 != 首次走 1 步（实测 alpha 差 29,566 像素，均值 14.2）。
  // 而 l2d_pump 并行导出时会反复小幅回退 k（窗口 4*nw=16 帧），
  // 每次回退都 reset -> 姿态在两种状态间跳 -> **立绘抖动**。
  // 实测：NODE cx 标准差 0.554 vs TWE 0.362（1.53 倍）。
  //
  // 重建是慢路径（~250ms），但只在回落时发生，与 l2d_renderer.py:1342
  // 的 clearModel + 重载语义一致。
  _rebuild() {
    const t0 = Date.now();
    const oldModel = this.model;
    this._lastK = undefined;
    this._highK = -1;              // 水位线随状态换代归零
    this._generation = (this._generation || 0) + 1;
    this.sc = null;
    this.loadModel(this._modelJsonPath);
    try {
      if (oldModel && oldModel.releaseModel) oldModel.releaseModel();
    } catch (e) { /* 忽略 */ }
    log('[node] 重建模型 ' + (Date.now() - t0) + ' ms（回拖）');
  }


  // ── 诊断 CSV（GPT C0 要求：每帧记录关键状态）──
  //
  // 输出列：
  //   k, generation, steps, virtual_ms, motion_elapsed_ms,
  //   physics_ms, lip_index, lip_value, mouth_param, queue_len
  //
  // 用于验证「时钟与动作/物理/口型是否严格同步」，
  // 以及「重复帧 / 乱序 / 回退 / 换 clip」下的状态正确性。
  enableDiag(on) {
    this._diagOn = !!on;
    if (this._diagOn && !this._diagLines) this._diagLines = [];
    return this._diagOn;
  }

  _diag(k, steps) {
    if (!this._diagOn) return;
    if (!this._diagLines) this._diagLines = [];
    if (this._diagLines.length >= 20000) return;   // 防内存爆
    const a = this.anim;
    if (!a) {
      this._diagLines.push([k, this._generation || 0, steps, '', '', '',
                            '', '', '', ''].join(','));
      return;
    }
    const rb = a.lip.readback();
    const qlen = (a.sc && a.sc.qm && a.sc.qm.motions)
      ? a.sc.qm.motions.length : '';
    this._diagLines.push([
      k,
      this._generation || 0,
      steps,
      Math.round(a.tSec * 1000),
      Math.round(a.tSec * 1000),      // motion elapsed（虚拟时钟同源）
      Math.round(a.tSec * 1000),      // physics 用同一个 tSec*1000
      rb.k === null || rb.k === undefined ? '' : rb.k,
      rb.now === null || rb.now === undefined ? '' : rb.now.toFixed(4),
      rb.param || '',
      qlen,
    ].join(','));
  }

  takeDiag() {
    const lines = this._diagLines || [];
    this._diagLines = [];
    return lines;
  }

  // 口型索引用「clip 内相对帧号」，不是模型全局步号
  //
  // ★ 这是口型失效的根因：pump 传的 lip 表是按 clip 内时间排列的
  //   （第 k 个 = clip 第 k 帧），但原实现用全局 stepNo 索引 ->
  //   完全错位，几乎等于没有口型。
  _clipFrame(stepNo) {
    const base = (this._clipFrameBase === undefined)
      ? 0 : this._clipFrameBase;
    return Math.max(0, stepNo - base);
  }

  // 设置 clip 起始步号（换 clip 时由 state 命令传进来）
  setClipFrameBase(base) {
    this._clipFrameBase = Math.max(0, Number(base) || 0);
  }

  renderFrame(k) {
    const b = this.bounds;
    const s = Math.min(this.W / b.w, this.H / b.h);
    const cx = (b.minX + b.maxX) / 2, cy = (b.minY + b.maxY) / 2;
    this.model.setMatrix(new Float32Array([
      2 * s / this.W, 0, 0, 0,
      0, -2 * s / this.H, 0, 0,
      0, 0, 1, 0,
      -2 * s * cx / this.W, 2 * s * cy / this.H, 0, 1,
    ]));

    // 推进相位。
    //
    // ★ 修正 1（性能）：初版是「每帧从 0 重走到 k」，后期每帧跑 60 次
    //   update，把渲染从 5.36 ms 拖到 17.61 ms（3.3x）。改成单调推进。
    //
    // ★ 修正 2（GPT P1-B）：**回退不能只重置计数器**。
    //   初版 `target < this._lastK` 时只做 `this._lastK = 0`，然后继续
    //   往上加 update —— 模型状态并没有回到初始，物理/动作的累积仍在。
    //   这会让 seek(0) 与真正的初始帧不一致。
    //
    //   现在：回退走**重建模型**（SDK 没有可靠的参数/物理重置接口，
    //   保守做法是销毁重建）。这是慢路径，但只在回拖时发生。
    const target = Math.max(1, k + 1);

    // ★★ k 回退的正确处理（2026-12-12 第四次修正，关键）
    //
    // l2d_pump 的 k 语义（l2d_pump.py:716-718）：
    //     if (ln.grid != dt) { ln.grid = dt; ln.head = 0; }
    //     ... ln.head = k
    //
    // **k 归零 = 新 clip 开始**，是完全正常的事件，不是「回到过去」。
    // 动作切换由 motion_switch + startMotion 负责，与 k 无关。
    //
    // 我之前的逻辑把「k 回退幅度 > 16」当成换 clip 去 rebuild 模型，
    // 实测后果（trace_curve.py）：
    //     k=29  ANGLE_Y -15.94
    //     k=0   ANGLE_Y   0.00   <<< 大跳变 15.9  = 动作被重置
    //
    // 正确策略：**k 回退完全不动物理/动作**，只照常出图。
    //   · 动作按 animator 自己的累计时间走（qm.updateParam 用虚拟时钟）
    //   · 呼吸/眨眼/物理同理
    //   · 状态重置只由 motion_switch / rebuild 命令触发
    //
    // 唯一处理：k 大幅超前（>120 帧）时不追帧，直接对齐（防长耗时）。
    // ★★★ 动作推进策略（2026-12-12 第六次修正，最终版）
    //
    // ## pump 的真实行为（count_req.py 实测）
    //
    //   anim1: 300 请求 / 300 唯一 k  (1.00x)
    //   anim2: 169 请求 /  95 唯一 k  (1.78x)  <- 重复请求
    //   k 序列会乱序：0,3,2,1,4,5,...
    //   k 会回退、会因换 clip 归零
    //
    // ## 前面五次都是错的
    //
    //   ① target-lastK 追帧        -> 回退时冻结/跳变
    //   ② 回退时 rebuild           -> 动作重置
    //   ③ 回退时跳过推进            -> 冻结
    //   ④ 每请求固定 1 帧           -> 重复请求导致快进 1.19~1.78x
    //   ⑤ stopAllMotions + fade     -> 切动作重置
    //
    // ## 现在：用 k 的最大已见值（highK）做水位线
    //
    //   每次请求算 delta = k - highK：
    //     delta <= 0   -> 这个 k 已推进过（乱序/重复）-> 推进 0 帧，只出图
    //     delta >  0   -> 推进 delta 帧，highK = k
    //     delta > 120  -> 不追帧，只推 1 帧，highK = k
    //
    //   效果：
    //     · 每个 k 恰好推进一次 -> 速度精确（无快进）
    //     · k 回退/归零不打断动画 -> 无重置、无冻结
    //     · 乱序请求被正确忽略 -> 无抖动
    //
    // ## 换 clip 必须重置 highK
    //
    //   否则新 clip 的 k=0 会被判成「已走过」-> 永久冻结。
    //   由 state 命令的 motion 变化 / clip_frame_base 变化触发。

    let steps = 0;
    let highK = (this._highK === undefined) ? -1 : this._highK;

    // 换动作后的第一次推进（2026-12-22）：只有 k 回退（新 clip 的 k 归零）
    // 才从头补步；k 继续增长时只补差额，避免把 fade 一次走完。
    if (this._rewindPending) {
      this._rewindPending = false;
      if (target <= highK) {
        this._highK = -1;
        highK = -1;
      }
    }

    if (target < this._lastK) {
      // 记录回退（仅统计）
      this._smallBacks = (this._smallBacks || 0) + 1;
      this._lastBackAmount = this._lastK - target;
    }

    if (highK < 0) {
      // 首次请求：从 0 走到 k
      steps = Math.max(1, target);
    } else if (target > highK) {
      const delta = target - highK;
      if (delta > 120) {
        // 大幅超前：不追帧
        steps = 1;
        this._skips = (this._skips || 0) + 1;
      } else {
        steps = delta;
      }
    } else {
      // target <= highK：这个 k 已经推进过（乱序或重复）-> 不推进
      steps = 0;
      this._dups = (this._dups || 0) + 1;
    }

    const dtMs = this.dtMs || (1000 / 30);
    const cf0 = this._clipFrame(k);
    for (let i = 0; i < steps; i++) {
      if (this.anim) {
        this.anim.step(this.sc ? this.sc.qm : null, cf0, dtMs);
      } else if (this.sc) {
        this.sc.step(cf0, dtMs);
      } else {
        this.model.update(dtMs);
      }
    }
    // ★ steps=0（重复 k）时也要刷口型：
    //   口型是「当前 k 的直接函数」，不是时间累积量。
    //   不刷的话嘴会停在上一帧 -> 「口型没了」。
    if (steps === 0 && this.anim) {
      // ★ steps=0 时也要拨时钟（GPT P1-2）：
      //   否则 SDK 的 getUserTimeMSec 退回真实墙钟
      this.anim.tickClock();
      this.anim.refreshLip(cf0);
      this.model.update(0);        // 把参数烘进绘制数据（不推进物理）
    }

    // 更新水位线（只增不减）
    if (target > highK) {
      this._highK = target;
    }
    if (this._lastK === undefined || target > this._lastK) {
      this._lastK = target;
    }
    // 诊断 CSV
    this._diag(k, steps);

    // ── 临时分项计时（MUPPET_L2D_SPLIT=1 时开启）──
    const SPLIT = String(process.env.MUPPET_L2D_SPLIT || '') === '1';
    let T_draw = 0, T_finish = 0, T_read = 0, T_unpre = 0, T_mark = 0;
    if (SPLIT) T_mark = Number(process.hrtime.bigint());

    GL.viewport(0, 0, this.W, this.H);
    GL.clearColor(0, 0, 0, 0);
    GL.clear(GL.COLOR_BUFFER_BIT);
    let _t = SPLIT ? Number(process.hrtime.bigint()) : 0;
    this.model.draw();
    if (SPLIT) { T_draw = (Number(process.hrtime.bigint()) - _t) / 1e6; }

    const px = new Uint8Array(this.W * this.H * 4);
    if (SPLIT) {
      _t = Number(process.hrtime.bigint());
      GL.finish();
      T_finish = (Number(process.hrtime.bigint()) - _t) / 1e6;
      _t = Number(process.hrtime.bigint());
    }
    GL.readPixels(0, 0, this.W, this.H, GL.RGBA, GL.UNSIGNED_BYTE, px);
    if (SPLIT) { T_read = (Number(process.hrtime.bigint()) - _t) / 1e6; }

    // ★ 反预乘：framebuffer 是预乘数据（纹理预乘 + blendFunc 是预乘模式），
    //   但 Python 的 paste_layer 用非预乘语义（rgb*a + dst*(1-a)），
    //   不还原会导致边缘偏暗（实测差 -82 vs -64）。
    // v3.11.2：原地反预乘（省一次 3.16 MB 分配 + set 拷贝）
    if (SPLIT) {
      _t = Number(process.hrtime.bigint());
      _unpremultiply(px);
      T_unpre = (Number(process.hrtime.bigint()) - _t) / 1e6;
      const tot = (Number(process.hrtime.bigint()) - T_mark) / 1e6;
      const g = global;
      g.__L2D_SPLIT = g.__L2D_SPLIT || {draw:0,finish:0,read:0,unpre:0,tot:0,n:0};
      const S = g.__L2D_SPLIT;
      S.draw += T_draw; S.finish += T_finish; S.read += T_read;
      S.unpre += T_unpre; S.tot += tot; S.n += 1;
    } else {
      _unpremultiply(px);
    }

    // 校验：非透明比例
    let nz = 0, n = 0;
    for (let i = 3; i < px.length; i += 4 * 16) { n++; if (px[i] > 0) nz++; }
    const ratio = nz / n;
    if (ratio < 0.01) {
      throw new Error('渲染结果为空白（非透明 ' +
                      (ratio * 100).toFixed(2) + '%）');
    }
    return px;
  }
}

// ── 错误帧协议（GPT P2-A）──────────────────────────────────
//
// 初版：成功时 stdout 输出 34 字节二进制 + RGBA；失败时输出 JSON 行。
//       Python 侧固定按 34 字节头解析 -> 得到「Magic 不符」，丢失真实错误。
//
// 现在：错误也用**同一个 34 字节头**，只是 Magic 不同（"MUPE"），
//       并且 payload 是 UTF-8 错误文本。Python 先读头判断类型。

const MAGIC_ERR = Buffer.from('MUPE', 'ascii');

function makeErrorFrame(frameId, message) {
  const payload = Buffer.from(String(message || 'unknown error'), 'utf8');
  const hdr = Buffer.alloc(HEADER_SIZE);
  MAGIC_ERR.copy(hdr, 0);
  hdr.writeUInt16LE(PROTO_VER, 4);
  hdr.writeUInt32LE(frameId >>> 0, 6);
  hdr.writeUInt32LE(0, 10);            // width  = 0 表示非图像
  hdr.writeUInt32LE(0, 14);            // height
  hdr.writeUInt32LE(0, 18);            // stride
  hdr.writeUInt8(2, 22);               // fmt = 2 (UTF-8 text)
  hdr.writeUInt8(0, 23);
  hdr.writeUInt8(0, 24);
  hdr.writeUInt8(0, 25);
  hdr.writeUInt32LE(payload.length, 26);
  hdr.writeUInt32LE(zlib.crc32(payload) >>> 0, 30);
  return [hdr, payload];
}

// ── 帧头 ────────────────────────────────────────────────────
function makeHeader(frameId, w, h, payload) {
  const hdr = Buffer.alloc(HEADER_SIZE);
  MAGIC.copy(hdr, 0);
  hdr.writeUInt16LE(PROTO_VER, 4);
  hdr.writeUInt32LE(frameId >>> 0, 6);
  hdr.writeUInt32LE(w, 10);
  hdr.writeUInt32LE(h, 14);
  hdr.writeUInt32LE(w * 4, 18);
  hdr.writeUInt8(1, 22);
  hdr.writeUInt8(0, 23);
  hdr.writeUInt8(0, 24);
  hdr.writeUInt8(0, 25);
  hdr.writeUInt32LE(payload.length, 26);
  hdr.writeUInt32LE(zlib.crc32(payload) >>> 0, 30);
  return hdr;
}

// 销毁当前 adapter 的 GL context（GPT P2-C）
//
// headless-gl 提供 STACKGL_destroy_context 扩展，可主动释放。
// 不调的话只能等 GC，长时间运行会漏 GPU 资源。
function disposeAll() {
  try {
    if (GL) {
      const ext = GL.getExtension('STACKGL_destroy_context');
      if (ext && typeof ext.destroy === 'function') ext.destroy();
    }
  } catch (e) {
    log('dispose GL 失败: ' + e.message);
  }
}

// ── 主循环 ──────────────────────────────────────────────────
function log(...a) { process.stderr.write('[node] ' + a.join(' ') + '\n'); }

async function writeAsync(buf) {
  if (!process.stdout.write(buf)) {
    await new Promise(r => process.stdout.once('drain', r));
  }
}

async function main() {
  const rl = readline.createInterface({ input: process.stdin });
  let adapter = null;

  for await (const line of rl) {
    const s = line.trim();
    if (!s) continue;
    let cmd;
    try { cmd = JSON.parse(s); }
    catch (e) {
      log('JSON 解析失败: ' + s.slice(0, 80));
      continue;
    }

    // ★ stats 命令（GPT 批次 B 评审 P1-1 的修法）：
    //
    // 原来 soak 测试靠「每帧 stderr 日志带 heap=」采集内存，但
    // Python 侧有 20000 条上限 -> 约 7 分钟就填满 -> 之后读旧值，
    // 后 23 分钟的 heap 数据无效。
    //
    // 第一次改成走 stdout 返回 JSON，但**和渲染抢同一个管道**：
    // 渲染线程正在等 34 字节帧头，stats 的 JSON 行被它读走 -> 双输。
    //
    // 现在的做法：stats 走 **stderr**（有独立排空线程，不与帧数据混），
    // 用固定前缀 `STATS|` 标记，Python 侧在 stderr 里按前缀解析。
    // ★ state 命令（兼容层，2026-12-12）
    //
    // 对应 L2DRenderer._apply_state(ref, mo, ex, mid, ...) 的语义：
    // 把动作/表情/口型状态设到模型上，但不推进相位。
    //
    // 与 render 的关系：
    //   state 只「设状态」，render/advance 才「推进 + 出图」。
    if (cmd.cmd === 'state') {
      try {
        if (!adapter || !adapter.sc) throw new Error('no model');
        const r = adapter.sc.setState({
          motion: cmd.motion,
          expression: cmd.expression,
          lip: cmd.lip,          // 只用于换表检测/清理
          lip_gain: cmd.lip_gain,
          lip_tag: cmd.lip_tag,
          motion_switch: cmd.motion_switch,
        });
        // ★★ 表情：用完整 Cubism 2 语义（calc mult/set/add + fade）
        //
        // 原来的 _applyExpressionFile 把 calc:"mult" 当赋值处理，
        // 导致「该半闭的表情全半闭」「与眨眼打架」。
        // 现在交给 animator.expr（独立 fade 状态机）。
        if (adapter.anim && cmd.expression !== undefined) {
          const exName = String(cmd.expression || '');
          const anim = adapter.anim;
          if (exName !== anim.expr.curName) {
            let parsed = null;
            if (exName) {
              try {
                const ep = adapter.sc._exprPath
                  ? adapter.sc._exprPath(exName) : null;
                if (ep) {
                  const M = require('./animator.js');
                  parsed = M.Expression.parse(ep, require('fs'));
                }
              } catch (e) { /* 忽略 */ }
            }
            anim.setExpression(exName, parsed);
          }
        }

        // ★ 动作变了：解析该 .mtn 驱动了哪些参数，
        //   让呼吸/眨眼跳过这些参数，避免覆盖动作姿态
        //   （修「眼睛朝向不对」）
        if (adapter.anim && cmd.motion) {
          try {
            const hasFn = !!(adapter.sc && adapter.sc._motionPath);
            const mp = hasFn
              ? adapter.sc._motionPath(cmd.motion) : null;
            log('[node] motion=' + cmd.motion +
                ' hasFn=' + hasFn +
                ' path=' + (mp ? 'OK' : 'NULL'));
            if (mp) adapter.anim.setMotionParams(mp);
          } catch (e) {
            log('[node] setMotionParams 异常: ' + e.message);
          }
        }
        // ★ 口型表交给 animator（它用 clip 内相对帧号索引）
        if (adapter.anim) {
          if (cmd.lip !== undefined) {
            adapter.anim.setLip(cmd.lip, cmd.lip_gain, cmd.lip_tag);
          }
          // clip 起始步号：换 clip 时 pump 会让 k 从 0 重新开始，
          // 这里把「模型当前已推进的总步数」记成 base，
          // 使得 clipFrame = stepNo - base 正好是 clip 内相对帧。
          if (cmd.clip_frame_base !== undefined) {
            adapter.setClipFrameBase(cmd.clip_frame_base);
          }
          // ★ 换 clip 必须重置推进水位线（否则新 clip 的 k=0 会被
          //   判成「已走过」导致永久冻结）
          const motionChanged = (cmd.motion &&
                                 String(cmd.motion) !== adapter._lastMotion);
          if (motionChanged || cmd.motion_switch) {
            // ★★ 2026-12-22 修「切动作秒切无渐变」：
            //
            // 原来这里把水位线清成 `_highK = -1, _lastK = 0`。下一次
            // advance/render 于是走 `steps = Math.max(1, target)` =
            // `k + 1` 步 —— k=30 时一帧内连推 31 步（≈1.03s），
            // SDK 的 fadeIn/fadeOut（500ms）在同一帧里跑完，
            // 画面直接从旧动作瞬移到新动作末态：观感就是「动作秒切」。
            //
            // 实测（soyo nf01->smile03, 33ms/帧）：
            //   k=3  切换（补 4 步, 133ms）-> 切后有 4 帧过渡尾巴
            //   k=15 切换（补 16 步）      -> 切点跳变 6.75，下一帧就回稳
            //   k=30 切换（补 31 步）      -> 切点跳变 4.68，下一帧就回稳
            //
            // 现在只打「换代」标记：真正需要从头补步的只有 k 归零
            //（新 clip 起点），由 renderFrame / advance 在检测到
            // target <= highK 时处理。k 继续增长时只补差额（正常为 1 步），
            // 淡入淡出按真实时间走完。
            adapter._rewindPending = true;
            adapter._lastMotion = String(cmd.motion || '');
            adapter._generation = (adapter._generation || 0) + 1;
          }
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: !r.err, ...r,
                           anim: adapter.anim ? adapter.anim.snapshot() : null,
                           snap: adapter.sc.snapshot() })
          + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ advance 命令（兼容层）
    //
    // 对应 L2DRenderer.seek(mid, k, dt_ms, ...) 的语义：
    // 单调推进到第 k 步，不出图。
    if (cmd.cmd === 'advance') {
      try {
        if (!adapter) throw new Error('no model');
        const k = Math.max(0, cmd.k || 0);
        const dtMs = cmd.dt_ms || (1000 / 30);
        const target = Math.max(1, k + 1);

        // ★★ k 回退的正确处理（2026-12-12 第四次修正，关键）
        //
        // l2d_pump 的 k 语义（l2d_pump.py:716-718）：
        //     if (ln.grid != dt) { ln.grid = dt; ln.head = 0; }
        //     ... ln.head = k
        //
        // 也就是说 **k 归零 = 新 clip 开始**，是完全正常的事件，
        // 不是「回退到过去」。动作本身由 motion_switch + startMotion 负责切换。
        //
        // 我之前的逻辑把 k 归零当成「大回退」去 rebuild 模型，
        // 实测后果：动作每 30 帧被重置一次（ANGLE_Y 从 -15.94 跳回 0）。
        //
        // 正确策略：
        //   · k 回退 -> **完全不动物理/动作状态**，只照常出图
        //     （动作按自己的时间轴走，与 k 无关；
        //      呼吸/眨眼/物理也按 animator 的累计时间走）
        //   · 真正的状态重置由 motion_switch（换动作）和 rebuild 命令负责
        //
        // 唯一需要处理的边界：k 大幅超前（比如从 0 跳到 500）时，
        // 我们不追帧（避免长耗时），直接标记 _lastK 对齐。
        // ★★★ 与 renderFrame 同一套水位线策略（见 renderFrame 的注释）
        let steps = 0;
        let highK = (adapter._highK === undefined) ? -1 : adapter._highK;

        // 同上：换动作后首次推进，只有 k 回退才从头补步
        if (adapter._rewindPending) {
          adapter._rewindPending = false;
          if (target <= highK) {
            adapter._highK = -1;
            highK = -1;
          }
        }

        if (target < adapter._lastK) {
          adapter._stats_back = (adapter._stats_back || 0) + 1;
          adapter._lastBackAmount = adapter._lastK - target;
        }

        if (highK < 0) {
          steps = Math.max(1, target);
        } else if (target > highK) {
          const delta = target - highK;
          if (delta > 120) {
            steps = 1;
            adapter._stats_skip = (adapter._stats_skip || 0) + 1;
          } else {
            steps = delta;
          }
        } else {
          steps = 0;
          adapter._stats_dup = (adapter._stats_dup || 0) + 1;
        }

        const cf0 = adapter._clipFrame(k);
        for (let i = 0; i < steps; i++) {
          if (adapter.anim) {
            adapter.anim.step(adapter.sc ? adapter.sc.qm : null,
                              cf0, dtMs);
          } else if (adapter.sc) {
            adapter.sc.step(cf0, dtMs);
          } else {
            adapter.model.update(dtMs);
          }
        }
        if (steps === 0 && adapter.anim) {
          adapter.anim.tickClock();      // ★ 同样要拨时钟
          adapter.anim.refreshLip(cf0);
          adapter.model.update(0);
        }
        if (target > highK) {
          adapter._highK = target;
        }
        if (adapter._lastK === undefined || target > adapter._lastK) {
          adapter._lastK = target;
        }
        // 诊断 CSV（advance 路径）
        adapter._diag(k, steps);
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, k: k, lastK: adapter._lastK,
                           backs: adapter._stats_back || 0,
                           skips: adapter._stats_skip || 0 })
          + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ rebuild 命令（兼容层，2026-12-12）
    //
    // 为 seek 回退提供「真重建」：对齐 l2d_renderer.py 的 clearModel + 重载。
    //
    // 为什么不能只 reset_phase：
    //   reset_phase 只清 _lastK，SDK 内部物理/姿态累积仍在 ->
    //   回退后走 k 步 != 首次走 k 步（实测 alpha 差 29,566 像素）-> 抖动。
    if (cmd.cmd === 'rebuild') {
      try {
        if (!adapter) throw new Error('no model');
        const t0 = Date.now();
        adapter._rebuild();
        const ms = Date.now() - t0;
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, ms: ms,
                           bounds: adapter.bounds }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ reset_phase 命令（兼容层，2026-12-12）
    //
    // 为 hard_reset_for_segment 提供轻量复位：
    //   · 把 _lastK 归零（下一帧可以重新从 k=0 推进）
    //   · 停掉所有动作
    //   · 清口型
    //
    // 为什么不用「重新 load」：实测集成时 hard_reset 被每帧调用，
    // 重载模型（250ms）导致 60 帧导出花 29.6 秒。
    // 轻量复位 < 1ms，效果等价（相位归零 + 物理从默认值重算）。
    if (cmd.cmd === 'reset_phase') {
      try {
        if (adapter) {
          if (adapter.sc) {
            try { adapter.sc.qm.stopAllMotions(); } catch (e) {}
            adapter.sc.lip = null;
            adapter.sc.lipGain = 1.0;
            adapter.sc.curLipTag = '';
            adapter.sc.curMotion = '';
            adapter.sc.curExpression = '';
            adapter.sc._lastMouth = null;      // 口型回读也清
          }
          adapter._lastK = 0;
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, lastK: adapter ? adapter._lastK : -1 })
          + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ toggle_animator 命令（2026-12-12，A/B 验证用）
    //
    // 临时关掉呼吸/眨眼/物理/口型，用于证明这些机制真的影响画面。
    if (cmd.cmd === 'toggle_animator') {
      try {
        if (!adapter || !adapter.anim) throw new Error('no animator');
        const on = !!cmd.enabled;
        adapter.anim.breath.enabled = on;
        adapter.anim.blink.enabled = on;
        adapter.anim.physics.enabled = on;
        // 口型单独控制（A/B 时需要它一致）
        adapter.anim._lipDisabled = !on;
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, enabled: on }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ diag_on / diag_dump 命令（2026-12-12，C0 诊断用）
    if (cmd.cmd === 'diag_on') {
      try {
        if (!adapter) throw new Error('no model');
        const on = adapter.enableDiag(!!cmd.on);
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, on: on }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    if (cmd.cmd === 'diag_dump') {
      try {
        if (!adapter) throw new Error('no model');
        const lines = adapter.takeDiag();
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true,
                           header: 'k,generation,steps,virtual_ms,' +
                                   'motion_elapsed_ms,physics_ms,' +
                                   'lip_index,lip_value,mouth_param,' +
                                   'queue_len',
                           lines: lines }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ probe_parts 命令（2026-12-12，P1-1 Parts 互斥测试用）
    if (cmd.cmd === 'probe_parts') {
      try {
        if (!adapter) throw new Error('no model');
        const mc = adapter.model.getModelContext
          ? adapter.model.getModelContext() : null;
        const parts = {};
        const params = {};
        if (mc && mc._$Hr) {
          for (let i = 0; i < mc._$Hr.length; i++) {
            try { parts[i] = adapter.model.getPartsOpacity(i); }
            catch (e) { parts[i] = null; }
          }
        }
        for (const n of ['PARAM_ARM_L_CHANGE', 'PARAM_ARM_R_CHANGE',
                         'PARAM_UPPER_BODY', 'PARAM_IMPORT']) {
          try { params[n] = adapter.model.getParamFloat(n); }
          catch (e) { params[n] = null; }
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, parts: parts, params: params })
          + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ draw_params 命令（2026-12-13，参数分析用）
    //
    // 语义：**设参数后立刻重画**，跳过 motion / expression / blink / physics
    // 的全部时间推进。只做两件事：
    //   ① setParamFloat 写入 cmd.vals
    //   ② model.update(0) 把参数烘进绘制数据（不推进物理/时间）
    //   ③ draw + readPixels + 反预乘，按二进制帧返回
    //
    // 这条命令是「参数 -> 像素」的纯函数通道：同样的 vals 必然得到同一张图，
    // 不受水位线（_highK）影响，也不受动作相位影响。参数扫描全靠它。
    //
    // 注意：key 名必须是 vals（与 set_params 一致），frame_id 用于二进制帧头。
    if (cmd.cmd === 'draw_params') {
      try {
        if (!adapter) throw new Error('no model');
        const vals = cmd.vals || {};
        const set = {};
        for (const k of Object.keys(vals)) {
          try {
            adapter.model.setParamFloat(k, Number(vals[k]));
            set[k] = adapter.model.getParamFloat(k);
          } catch (e) { set[k] = null; }
        }
        // ★ 必须与 renderFrame 用同一套视图矩阵，否则画到屏幕外
        //   （实测漏掉这一步 -> readPixels 全 0，alpha>8 的像素数 = 0）
        const b3 = adapter.bounds;
        const s3 = Math.min(adapter.W / b3.w, adapter.H / b3.h);
        const cx3 = (b3.minX + b3.maxX) / 2;
        const cy3 = (b3.minY + b3.maxY) / 2;
        adapter.model.setMatrix(new Float32Array([
          2 * s3 / adapter.W, 0, 0, 0,
          0, -2 * s3 / adapter.H, 0, 0,
          0, 0, 1, 0,
          -2 * s3 * cx3 / adapter.W, 2 * s3 * cy3 / adapter.H, 0, 1,
        ]));

        // 烘焙（0 表示不推进时间，只把当前参数写进绘制缓冲）
        adapter.model.update(0);

        const W3 = adapter.W, H3 = adapter.H;
        GL.viewport(0, 0, W3, H3);
        GL.clearColor(0, 0, 0, 0);
        GL.clear(GL.COLOR_BUFFER_BIT);
        adapter.model.draw();

        const px3 = new Uint8Array(W3 * H3 * 4);
        GL.readPixels(0, 0, W3, H3, GL.RGBA, GL.UNSIGNED_BYTE, px3);
        _unpremultiply(px3);

        // 把实际写入值通过 stderr 打点（stdout 只走二进制帧，绝不能混 JSON）
        log('draw_params ' + JSON.stringify(set));

        const buf3 = Buffer.from(px3.buffer, px3.byteOffset, px3.byteLength);
        const hdr3 = makeHeader(cmd.frame_id || 0, W3, H3, buf3);
        await writeAsync(hdr3);
        await writeAsync(buf3);
      } catch (e) {
        log('draw_params 失败: ' + e.message);
        const [eh3, ep3] = makeErrorFrame(cmd.frame_id || 0, e.message);
        await writeAsync(eh3);
        await writeAsync(ep3);
      }
      continue;
    }

    // ★ set_params 命令（2026-12-12，直接写多个参数）
    if (cmd.cmd === 'set_params') {
      try {
        if (!adapter) throw new Error('no model');
        const vals = cmd.vals || {};
        const n = {};
        for (const k of Object.keys(vals)) {
          try {
            adapter.model.setParamFloat(k, Number(vals[k]));
            n[k] = true;
          } catch (e) { n[k] = false; }
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, set: n }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ probe_ranges 命令（2026-12-12）
    // 返回指定参数的 min/max/def，用于确定正确的驱动范围
    if (cmd.cmd === 'probe_ranges') {
      try {
        if (!adapter) throw new Error('no model');
        const list = Array.isArray(cmd.params) ? cmd.params : [];
        const out = {};
        const mc = adapter.model.getModelContext
          ? adapter.model.getModelContext() : null;
        const pb = mc && mc._$pb;
        if (pb) {
          for (let i = 0; i < pb.length; i++) {
            const p = pb[i];
            if (!p) continue;
            let id = null;
            try {
              id = p.getParamID ? p.getParamID() : (p._$wL || p.id);
            } catch (e) {}
            if (typeof id !== 'string') continue;
            if (list.length && list.indexOf(id) < 0) continue;
            let mn = null, mx = null, dv = null;
            try { mn = p.getMinValue ? p.getMinValue() : p._$GT; } catch (e) {}
            try { mx = p.getMaxValue ? p.getMaxValue() : p._$LT; } catch (e) {}
            try { dv = p.getDefaultValue ? p.getDefaultValue() : p._$FS; } catch (e) {}
            out[id] = { min: mn, max: mx, def: dv, idx: i };
          }
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, ranges: out }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ probe_params 命令（2026-12-12，验证四套机制用）
    //
    // 直接返回模型参数的当前值，用于客观验证呼吸/眨眼/物理/口型是否生效。
    // 不参与正常导出路径，只在诊断时调用。
    if (cmd.cmd === 'probe_params') {
      try {
        if (!adapter) throw new Error('no model');
        const list = Array.isArray(cmd.params) ? cmd.params : [];
        const vals = {};
        for (const name of list) {
          try {
            vals[name] = adapter.model.getParamFloat(name);
          } catch (e) {
            vals[name] = null;
          }
        }
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, vals: vals }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ lip_readback 命令（兼容层，2026-12-12）
    //
    // 对应 L2DRenderer._LIP_READBACK 台账。video_export 靠它检查
    // 「口型表是否真的落地」：
    //   ① has=False          没有表
    //   ② skipped=="stale"   相位不匹配被跳过
    //   ③ now != expect      表在、但写进去的不是它该有的值
    if (cmd.cmd === 'lip_readback') {
      try {
        const a = adapter && adapter.anim;
        const sc = adapter && adapter.sc;
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true,
                           rb: a ? a.readback()
                                 : (sc ? sc.lipReadback() : null) })
          + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ★ snap 命令（兼容层，2026-12-12）
    //
    // 与 stats 的区别：
    //   stats 走 stderr（专给 soak 做内存采样，不污染 stdout）
    //   snap  走 stdout（给调用方同步查询状态，需要请求-响应配对）
    if (cmd.cmd === 'snap') {
      try {
        const sc = adapter && adapter.sc;
        const out = {
          ok: true,
          lastK: adapter ? (adapter._lastK || 0) : -1,
          state: sc ? sc.snapshot() : null,
          anim: (adapter && adapter.anim)
            ? adapter.anim.snapshot() : null,
        };
        await writeAsync(Buffer.from(JSON.stringify(out) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    if (cmd.cmd === 'stats') {
      const mu = process.memoryUsage();
      const out = {
        ok: true,
        ts: Date.now(),
        heapUsed: mu.heapUsed,
        heapTotal: mu.heapTotal,
        external: mu.external,
        arrayBuffers: mu.arrayBuffers || 0,
        rss: mu.rss,
        frameId: adapter ? (adapter._lastK || 0) : -1,
        uptimeS: process.uptime(),
      };
      log('STATS|' + JSON.stringify(out));
      // ★ 绝不能在 stdout 回任何东西（哪怕是 ACK）：
      //   渲染线程正在等 34 字节帧头，任何非帧数据都会被它读走 -> magic 错误。
      continue;
    }

    if (cmd.cmd === 'quit') {
      log('收到 quit');
      // ★ P2-C：退出前显式销毁 GL context（GPT 指出只 process.exit 会泄漏）
      disposeAll();
      break;
    }

    if (cmd.cmd === 'load') {
      try {
        const t0 = Date.now();
        // ★ P2-C：重复 load 前先销毁旧的，避免 GL context 滞留
        if (adapter) {
          disposeAll();
          adapter = null;
        }
        adapter = new Cubism2Adapter(cmd.width || 910, cmd.height || 910);
        const info = adapter.loadModel(cmd.path);
        const el = Date.now() - t0;
        log('loadModel 耗时 ' + el + ' ms, canvas ' +
            info.canvasW + 'x' + info.canvasH +
            ', 纹理 ' + info.textures +
            ', 顶点范围 X[' + info.bounds.minX.toFixed(0) + ',' +
            info.bounds.maxX.toFixed(0) + ']');
        info.texStats = adapter._texStats || [];
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, load_ms: el, ...info }) + '\n'));
      } catch (e) {
        log('load 失败: ' + e.message);
        // load 用文本行响应（Python 侧 read_json_line），保持原样
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    // ══════════════════════════════════════════════════════
    //  共享内存传帧（v3.11.2，借鉴 WebVideo+ 的 SharedBuffer 设计）
    // ══════════════════════════════════════════════════════
    //
    // 为什么：实测 pipe 写 3.16 MB 要 8.59 ms（368 MB/s），
    // 而 readPixels 只要 1.03 ms、定位写文件 0.45 ms（6027 MB/s）。
    // pipe 是内存带宽的 1/44，是导出耗时的主因。
    //
    // 协议：预分配文件 + 双缓冲 + 头部序列号。
    //   seq 最后写 -> Python 读到新 seq 时数据一定已就绪。

    // ★ split_stats（临时诊断）
    if (cmd.cmd === 'split_stats') {
      const S = global.__L2D_SPLIT || {n:0};
      const n = Math.max(1, S.n || 1);
      await writeAsync(Buffer.from(JSON.stringify({
        ok: true, n: S.n || 0,
        draw: (S.draw||0)/n, finish: (S.finish||0)/n,
        read: (S.read||0)/n, unpre: (S.unpre||0)/n,
        total: (S.tot||0)/n,
      }) + '\n'));
      continue;
    }

    if (cmd.cmd === 'shm_open') {
      try {
        if (shmFd !== null) { try { fs.closeSync(shmFd); } catch (e) {} shmFd = null; }
        const p = String(cmd.path || '');
        if (!p) throw new Error('shm_open: path 为空');
        shmFd = fs.openSync(p, 'r+');
        shmSlots = Math.max(2, parseInt(cmd.slots || 2, 10) || 2);
        shmPayload = 0;                    // 收到第一个 shm_render 时按模型尺寸算
        shmSeq = 0;
        shmPx = null;
        // 头模板（w/h 在 shm_render 里填）
        shmHdr = Buffer.alloc(SHM_HDR);
        shmHdr.writeBigUInt64LE(BigInt(SHM_MAGIC), 8);
        shmHdr.writeUInt32LE(1, 24);       // fmt=1 RGBA
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, slots: shmSlots,
                           hdr: SHM_HDR }) + '\n'));
      } catch (e) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    if (cmd.cmd === 'shm_close') {
      try {
        if (shmFd !== null) { try { fs.closeSync(shmFd); } catch (e) {} }
      } catch (e) {}
      shmFd = null; shmPx = null; shmHdr = null;
      await writeAsync(Buffer.from(
        JSON.stringify({ ok: true }) + '\n'));
      continue;
    }

    if (cmd.cmd === 'shm_render') {
      try {
        if (!adapter) throw new Error('no model');
        if (shmFd === null) throw new Error('shm 未打开（先发 shm_open）');
        const W2 = adapter.W, H2 = adapter.H;
        const nb = W2 * H2 * 4;
        if (nb !== shmPayload) {           // 首次或尺寸变化：重算
          shmPayload = nb;
          shmPx = Buffer.alloc(nb);
          shmHdr.writeUInt32LE(W2, 16);
          shmHdr.writeUInt32LE(H2, 20);
          shmHdr.writeBigUInt64LE(BigInt(nb), 32);
        }
        const DIAG = String(process.env.MUPPET_L2D_SHM_DIAG || '') === '1';
        let _tMark = process.hrtime.bigint();
        const _acc = {};
        // 手动内联 renderFrame 的分项（renderFrame 内部改动太多，
        // 这里只在它前后打点，配合 renderFrame 自己的日志）
        const t0 = process.hrtime.bigint();
        const px = adapter.renderFrame(cmd.k || 0);
        const tRender = Number(process.hrtime.bigint() - t0) / 1e6;
        // px 是 Uint8Array 视图，直接写出去
        const slot = shmSeq % shmSlots;
        const off = SHM_HDR + slot * shmPayload;
        // 把 px 写进共享文件的 slot（一次 writeSync，无中间拷贝）
        const _tw = process.hrtime.bigint();
        fs.writeSync(shmFd, px, px.byteOffset, shmPayload, off);
        const tWrite = Number(process.hrtime.bigint() - _tw) / 1e6;
        shmSeq += 1;
        // 更新头：先写 slot/len/err，最后写 seq（保证 Python 看到新 seq
        // 时数据已完整）
        shmHdr.writeUInt32LE(slot, 28);
        shmHdr.writeUInt32LE(0, 40);       // err_len = 0
        fs.writeSync(shmFd, shmHdr, 0, 48, 0);
        const seqb = Buffer.alloc(8);
        seqb.writeBigUInt64LE(BigInt(shmSeq));
        fs.writeSync(shmFd, seqb, 0, 8, 0);
        const ms = Number(process.hrtime.bigint() - t0) / 1e6;
        if (String(process.env.MUPPET_L2D_SHM_VERBOSE || '').trim() === '1') {
          log('[shm] k=' + (cmd.k || 0) + ' seq=' + shmSeq +
              ' slot=' + slot + ' ' + ms.toFixed(2) + ' ms');
        }
        // 只回小 JSON（帧数据在共享内存里）
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: true, seq: shmSeq, slot: slot,
                           nbytes: shmPayload, ms: ms,
                           t_render: (typeof tRender === 'number' ? tRender : -1),
                           t_write: (typeof tWrite === 'number' ? tWrite : -1),
                           trace: (function () {
                             if (process.env.MUPPET_L2D_TRACE !== '1') return null;
                             const a = global.__TRACE || [];
                             global.__TRACE = [];
                             return a;
                           })(),
                           trace2: (function () {
                             if (process.env.MUPPET_L2D_TRACE !== '2') return null;
                             const a = global.__TRACE2 || [];
                             global.__TRACE2 = [];
                             return a;
                           })() }) + '\n'));
      } catch (e) {
        // 错误也写进共享内存头（err_len>0），Python 侧据此报错
        try {
          if (shmFd !== null && shmHdr) {
            const eb = Buffer.from(String(e.message || e), 'utf8');
            const cap = Math.min(eb.length, 512);
            const eoff = SHM_HDR + shmSlots * Math.max(1, shmPayload);
            fs.writeSync(shmFd, eb, 0, cap, eoff);
            shmHdr.writeUInt32LE(cap, 40);
            fs.writeSync(shmFd, shmHdr, 0, 48, 0);
            shmSeq += 1;
            const seqb2 = Buffer.alloc(8);
            seqb2.writeBigUInt64LE(BigInt(shmSeq));
            fs.writeSync(shmFd, seqb2, 0, 8, 0);
          }
        } catch (e2) {}
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: e.message }) + '\n'));
      }
      continue;
    }

    if (cmd.cmd === 'render') {
      if (!adapter) {
        await writeAsync(Buffer.from(
          JSON.stringify({ ok: false, err: 'no model' }) + '\n'));
        continue;
      }
      try {
        const t0 = process.hrtime.bigint();
        const px = adapter.renderFrame(cmd.k || 0);
        const tRender = Number(process.hrtime.bigint() - t0) / 1e6;

        const buf = Buffer.from(px.buffer, px.byteOffset, px.byteLength);
        const hdr = makeHeader(cmd.frame_id || 0, adapter.W, adapter.H, buf);
        await writeAsync(hdr);
        await writeAsync(buf);

        // heap= 供 soak 测试采样（GPT 要求记录 Node heapUsed）
        log('render k=' + (cmd.k || 0) +
            ' heap=' + (process.memoryUsage().heapUsed / 1048576).toFixed(1) +
            'MB 渲染 ' +
            tRender.toFixed(2) + ' ms, ' + (buf.length / 1048576).toFixed(2) +
            ' MB');
      } catch (e) {
        log('render 失败: ' + e.message);
        // ★ P2-A：用统一的二进制错误帧，不再混 JSON
        const [eh, ep] = makeErrorFrame(cmd.frame_id || 0, e.message);
        await writeAsync(eh);
        await writeAsync(ep);
      }
      continue;
    }

    log('未知命令: ' + cmd.cmd);
  }

  process.exit(0);
}

main().catch(e => {
  log('致命错误: ' + (e && e.stack || e));
  process.exit(1);
});
