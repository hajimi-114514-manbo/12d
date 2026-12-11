# Live2D 原生化：Node + headless-gl 渲染（已验证可行）

> 2026-12-11
> 状态：**渲染管线已验证，端到端收益待验证（含 IPC）**
> 一句话：L2D 渲染本身从 63.82 ms → 5.36 ms（同 ROI），但**管道传输成本未测**

---

## 〇、重要修正（2026-12-11，经 GPT 评估后）

**本文档初版有一处方法性错误，已修正：**

初版写「5.3 倍」，依据是「Node 14.35 ms（960×1080 全画布 + 写文件）」
对比「现状 76.67 ms（ROI 约 910×910）」。**这两个数字不同口径**：

| 差异 | 现状 | Node 初版探针 |
|---|---|---|
| 分辨率 | ROI 约 910×910 | 960×1080（面积大 25%） |
| 传输 | base64 + QWebChannel + Python 解码 | **写文件**（不含 IPC） |
| 编码 | 浏览器原生 PNG | 无（裸 RGBA） |

**已重做同口径测试**（`bench_fair.js`，910×910 真实 ROI）：

```
Node 纯渲染（update + draw + readPixels）  5.36 ms（中位）  12.51 ms（p95）
现状 seek + sag_all（渲染 + 抓图）         63.82 ms
────────────────────────────────────────────────────────────
同口径差 11.9x，省约 58 ms/帧
```

**但端到端收益取决于 IPC**：

```
如果 IPC 1 ms   -> 省 57.5 ms/帧
如果 IPC 10 ms  -> 省 48.5 ms/帧
如果 IPC 30 ms  -> 省 28.5 ms/帧   <- 仍值得
```

**「管道约 2~4 ms」是推测，不是实测。必须做真管道才能定论。**

---

## 一、为什么做这件事

现状瓶颈（4话 200~205s，150 帧，parallel=1 实测）：

```
子进程每帧 182.87 ms
├─ compose.collect    79.61 ms
├─ compose.wait_both  81.94 ms
│   └ fig.exec        81.82
│       └ src_fig     77.10
│           └ pump.serve 76.67   ← 页面渲染一帧
│               ├ seek        3.45  (4.5%)
│               └ sag_all    60.37  (78.7%，PNG 抓图链路)
└─ write/sub/cvt       9.8 ms
```

**`pump.serve` 76.67 ms 里 78.7% 是 PNG 抓图链路**（toDataURL + base64 + QWebChannel + Python 解码）。

之前试过并**已证伪**的方案：
- `readPixels` + `fetch` 传裸数据 → 实测慢 156%（PNG 压缩 160:1，传 51 KB 比传 8 MB 快）
- WebP / Worker 压缩 → 更慢
- 一次渲染抓两块 → ROI 重叠 15.6%，`_solo` 是正确性必需

**这些都是在「QtWebEngine 内部」打转。原生化是跳出这个框架。**

---

## 二、验证结论

### 2.1 能渲染

```
512x640  非透明 7545~99722 像素（视矩阵而定）
960x1080 非透明 30.35%
1920x1080 非透明 15.17%
已保存 live2d_fitted.png，肉眼确认是完整角色
```

### 2.2 性能（**已修正为同口径**）

⚠️ 初版这里用「960×1080 全画布」的 14.35 ms 对比「ROI 910×910」的 76.67 ms，
口径不一致。**已用 `bench_fair.js` 在真实 ROI 尺寸重测**：

```
同口径对照（910×910，= 现状实测的平均 ROI 面积 828783 像素）：

分辨率              中位ms   p95ms   传输MB  非透明
910x910（ROI 实测）  5.36   12.51    3.16   27.0%
512x640             4.53    5.61    1.25   33.7%
960x1080            5.43    6.85    3.96   30.3%
```

**与现状的诚实对照：**

```
Node 纯渲染（update + draw + readPixels）    5.36 ms
现状 render.seek + render.sag_all          63.82 ms
  （seek = 纯 JS 渲染 3.45；sag_all = 含 toDataURL + 解码 60.37）
──────────────────────────────────────────────────────
同口径差 11.9x，省约 58 ms/帧
```

**但端到端收益取决于 IPC（未实测）：**

```
IPC 1 ms   -> 省 57.5 ms/帧
IPC 10 ms  -> 省 48.5 ms/帧
IPC 30 ms  -> 省 28.5 ms/帧   （仍值得）
```

**关键：必须传裸 RGBA，不能传 PNG。** pngjs 是纯 JS，比浏览器原生 PNG 编码
慢 3 倍（960×1080 下 PNG 编码要 80.6 ms，比现状还慢）。

### 2.3 多分辨率

```
分辨率         渲染ms    PNGms    合计ms
512x640         4.71    26.88    31.59
960x1080        5.32    80.60    85.92
1920x1080       8.16   147.10   155.26
```

**渲染本身极快（4.7~8.2 ms），成本全在「怎么把像素传出去」。**

---

## 三、完整的正确初始化序列（**这是本文档最有价值的部分**）

全部是实测踩出来的，照抄即可：

```js
// ── ① 建 WebGL context ──
const gl = createGL(W, H, { preserveDrawingBuffer: true, alpha: true });
gl.canvas = { width: W, height: H };          // ★ setupClip 读它算 viewport

// ── ② 浏览器环境垫片 ──
const fakeCanvas = {
  width: W, height: H, style: {},
  getContext: (t) => (t === 'webgl' || t === 'experimental-webgl') ? gl : null,
  addEventListener() {}, removeEventListener() {},
};
global.window = {};
global.document = {
  createElement: (tag) => (tag === 'canvas' ? fakeCanvas : {}),
  querySelector: () => fakeCanvas, querySelectorAll: () => [fakeCanvas],
  getElementById: () => fakeCanvas,
  addEventListener() {}, body: { appendChild() {}, style: {} },
};
global.navigator = { userAgent: 'node', platform: 'Win32' };
global.requestAnimationFrame = (cb) => setTimeout(() => cb(0), 16);

// ── ③ 执行 live2d.min.js（vm.runInContext，需要把常见全局传进 context）──
const vm = require('vm');
const ctx = vm.createContext({
  window, document, navigator, console, Math, Date, Array, Object,
  String, Number, Boolean, JSON, Error, TypeError, RangeError,
  Float32Array, Int32Array, Uint8Array, Uint16Array, Uint32Array,
  Int16Array, Int8Array, Uint8ClampedArray, Float64Array,
  ArrayBuffer, DataView, parseInt, parseFloat, isNaN, isFinite,
  setTimeout, clearTimeout, setInterval, clearInterval,
  requestAnimationFrame: global.requestAnimationFrame,
});
vm.runInContext(fs.readFileSync(LIB, 'utf8'), ctx, { filename: 'live2d.min.js' });
const LW = window.Live2DModelWebGL, L2D = window.Live2D;

// ── ④ ★关键：Q.glContext 必须是「按 canvas 能取到 gl」的结构 ──
// 源码：Q.getGL = function(aH) { return Q.glContext[aH]; }
// 而 loadModel 内部：new C(canvas).setGL(Q.getGL(canvas))
// canvas 做数组下标会被转成 "[object Object]" -> 拿到 undefined（静默失败）
L2D.glContext = new Proxy({}, {
  get: (t, p) => p === 'length' ? 1 : gl, has: () => true,
});
L2D.frameBuffers = [];

// ── ⑤ 加载模型 ──
const model = LW.loadModel(arrayBuffer);       // 直接吃 .moc 的 ArrayBuffer
const dp = model.drawParamWebGL;
if (dp.gl !== gl) dp.setGL(gl);                // ★ model.setGL 是空操作
dp.glno = 0;
dp.firstDraw = true;

// ── ⑥ clipManager 建 FBO ──
const mc = model.getModelContext();
const cm = mc.clipManager;
if (cm) {
  cm.curFrameNo = 0;
  const fb = gl.getParameter(gl.FRAMEBUFFER_BINDING);
  cm.getMaskRenderTexture();
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
  // setupClip 内部会 gl.viewport(0,0,256,256)，必须恢复
  const orig = cm.setupClip;
  cm.setupClip = (m, d) => { orig.call(cm, m, d); d.gl.viewport(0, 0, W, H); };
}

// ── ⑦ 上传纹理（pngjs 解码 PNG）──
for (let i = 0; i < textures.length; i++) {
  const tid = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tid);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  const png = PNG.sync.read(fs.readFileSync(texPath));
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, png.width, png.height, 0,
                gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(png.data));
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  model.setTexture(i, tid);
}

// ── ⑧ ★最隐蔽：手动调 _$ZT() 触发 initShader ──
dp._$ZT();

// ── ⑨ 矩阵：顶点是**模型坐标**（不是归一化，也不是 canvas 像素）──
// 实测 4话 mashiro 模型顶点范围：X[303.6, 1696.4] Y[408.6, 2957.7]
// 模型 canvas = 2000x2500（Y 超出是因为头发等伸出画布）
const pxW = 1392.8, pxH = 2549.1;
const s = Math.min(W / pxW, H / pxH);
const cx = (303.6 + 1696.4) / 2, cy = (408.6 + 2957.7) / 2;
model.setMatrix(new Float32Array([
  2 * s / W, 0, 0, 0,
  0, -2 * s / H, 0, 0,
  0, 0, 1, 0,
  -2 * s * cx / W, 2 * s * cy / H, 0, 1,
]));

// ── ⑩ 渲染 + 取像素 ──
model.update(1000 / 30);
gl.clearColor(0, 0, 0, 0);
gl.clear(gl.COLOR_BUFFER_BIT);
model.draw();
const px = new Uint8Array(W * H * 4);
gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, px);
// readPixels 是左下原点，Python/numpy 需要翻转 Y
```

---

## 三点五、白边问题（2026-12-11 修复，用户发现并确认）

### 现象

用户看图后指出：**「各个组块之间有白边」**，并进一步明确：
**「整圈外轮廓都有白边，不只是组件之间」**

### 根因：纹理未预乘 alpha

从 SDK 源码读出的混合模式：

```js
C.prototype._$Uo = function(...) {
  a6 = a0.ONE;  aX = a0.ONE_MINUS_SRC_ALPHA;
  a0.blendFuncSeparate(a6, aX, aR, aK);
};
```

**`blendFunc = (ONE, ONE_MINUS_SRC_ALPHA)` —— 这是预乘 alpha 的混合模式。**

纹理不预乘 → 混合时 RGB 被当作已预乘 → 边缘过亮 → 白边。

### 完整修法：**两步都要**

```js
// ① 纹理上传前：预乘 alpha
function _premultiply(png) {
  const d = png.data;
  for (let k = 0; k < d.length; k += 4) {
    const a = d[k + 3];
    if (a === 255) continue;
    if (a === 0) { d[k] = 0; d[k+1] = 0; d[k+2] = 0; continue; }
    d[k]     = Math.round(d[k]     * a / 255);
    d[k + 1] = Math.round(d[k + 1] * a / 255);
    d[k + 2] = Math.round(d[k + 2] * a / 255);
  }
}

// ② readPixels 之后：反预乘（还原成非预乘数据给 Python）
function _unpremultiply(px) {
  const out = new Uint8Array(px.length);
  for (let i = 0; i < px.length; i += 4) {
    const a = px[i + 3];
    if (a === 255) {
      out[i] = px[i]; out[i+1] = px[i+1]; out[i+2] = px[i+2]; out[i+3] = 255;
    } else if (a === 0) {
      out[i] = 0; out[i+1] = 0; out[i+2] = 0; out[i+3] = 0;
    } else {
      const f = 255 / a;
      out[i]   = Math.min(255, Math.round(px[i]   * f));
      out[i+1] = Math.min(255, Math.round(px[i+1] * f));
      out[i+2] = Math.min(255, Math.round(px[i+2] * f));
      out[i+3] = a;
    }
  }
  return out;
}
```

### 为什么第 ② 步也必须做

Python 侧的 `paste_layer` 用的是**非预乘**语义：

```python
out = rgb * a + dst * (1 - a)
```

如果 Node 直接给预乘数据，Python 会再乘一次 alpha → 边缘偏暗。

### 四联对照实验（用户判定）

四种组合，深色底合成，用户肉眼判断：

| 组合 | 纹理 | 输出 | 边缘 RGB 均值 | 用户判断 |
|---|---|---|---|---|
| A | 不预乘 | 直接存 | 120.8 | **有白边** |
| B | 预乘 | 直接存 | 41.1 | 干净（但给 Python 会偏暗） |
| C | 预乘 | 反预乘存 | 95.6 | **干净 ✔ 选它** |
| D | 不预乘 | 反预乘存 | 217.4 | **有白边** |

**用户原话：「AD 都有白边，BC 都很干净」**
→ 确认「纹理预乘」是必需的。

**再比 B vs C 的边缘亮度**（模拟 Python 混合后）：

```
                    B(只预乘)    C(预乘+反预乘)
内部区亮度            179.57       179.58
边缘亮度               97.11       115.57
边缘-内部             -82.46       -64.01     ← C 更接近内部
```

→ 选 **C**。

### 最终确认

用户看图（深色底 + 3 倍放大）后：**「是的，完美」**

### ⚠️ 推翻一个错误结论：`IGNORE_CLIP` 对 WebGL 无效

排查过程中我曾以为 `IGNORE_CLIP = true` 导致白边。**这是错的。**

证据：

```
node_premul.png   MD5: BD2AE09843C644D3AF99D5795D82AB31
node_clip_on.png  MD5: BD2AE09843C644D3AF99D5795D82AB31
                  ↑ IGNORE_CLIP 分别为 true/false，产物逐字节相同
```

源码确认 `IGNORE_CLIP` 只用在 **2D Canvas 路径**：

```js
if (!Q.IGNORE_CLIP) {
  au.clip(bE, bD, ...);      // au.clip 是 2D context 的 clip
}
```

WebGL 路径（`C.prototype._$Uo`）根本不读它。

### 这解释了 T2 对比的谜团

T2 逐像素对比时发现：

```
TWE  std = 19.73（异常低，直方图 40 万像素挤在一个 bin）
Node std = 68.09（正常）
```

**原因就是 PIXI（QtWebEngine 侧）默认预乘纹理，RGB 被 alpha 压暗了。**

所以 T2 的「逐像素相关性 = -0.19」不是渲染错误，
而是两边预乘状态不同导致的基准不一致。

**Node 侧现在也预乘了，但 T2 的逐像素对比仍不可靠**
（因为构图、物理状态、抗锯齿都不同），
**最终以人工目视为准（用户已确认「完美」）**。

---

## 四、七个坑（每个都花了时间，按踩到顺序）

| # | 坑 | 症状 | 解法 |
|---|---|---|---|
| 1 | `model.setGL()` 是空操作 | `reading 'createProgram'` | `model.drawParamWebGL.setGL(gl)` |
| 2 | `gl` 没有 `.canvas` | `reading 'width'` | `gl.canvas = {width, height}` |
| 3 | `Q.glContext` 注册时机 | `reading 'framebuffer'` | loadModel **之前**设置 |
| 4 | `Q.getGL(canvas)` — canvas 当数组下标 | **静默返回 undefined** | Proxy 让任何下标返回 gl |
| 5 | `setMatrix` 要 16 元素 4×4 | 矩阵 NaN | 传 `Float32Array(16)` |
| 6 | **`_$ZT()` 没被调用** | 所有 uniform location = undefined，**静默不画** | 手动 `dp._$ZT()` |
| 7 | 矩阵坐标系搞错 | 只有零散色块（2.3% 像素） | 顶点是模型坐标，用 `2*s/W` 而非 `2*W/CW` |

### 坑 6 值得单独说

`drawElements` 被调用 163 次，`GL error = 0`，alpha 全 1.0，`drawData` 有 186 个索引 —— **一切看起来都正常，就是不画**。

原因：`initShader` 从没执行，所有 attribute/uniform 的 location 都是 `undefined`。而 **WebGL 对 `undefined` location 的处理是静默忽略**（不报错、不画）。

排查方法：检查 `dp.a_position_Loc` / `dp.u_matrix_Loc` / `dp.s_texture0_Loc` 是否为 `undefined`。

---

## 五、关键源码事实（省得下次再翻混淆代码）

```js
// Live2DModelWebGL 的构造：自动挂 GL
function l(aH) {
  this.drawParamWebGL = new C(aH);              // C = WebGL drawParam
  this.drawParamWebGL.setGL(Q.getGL(aH));       // aH = canvas，被当数组下标
}

// 取 GL
Q.getGL = function(aH) { return Q.glContext[aH]; };

// 初始化着色器（唯一入口）
C.prototype._$ZT = function() {
  var aH = this.gl;
  if (this.firstDraw) {
    this.initShader();
    this.firstDraw = false;
    ...
  }
};

// draw 开头会调 _$ZT（但 preDraw 里的才关键，且要求 clipManager != null）
y.prototype.draw = function(aM) {
  if (this._$Ws == null) { ... return; }
  aM._$ZT();
  ...
};

// 真正的绘制（alpha < 0.01 直接 return）
C.prototype._$Uo = function(aS,aT,aL,aU,aV,aN,aM,aO) {
  if (aN < 0.01 && this.clipBufPre_clipContextMask == null) { return; }
  ...
  a0.drawElements(a0.TRIANGLES, aJ, a0.UNSIGNED_SHORT, 0);
};

// 矩阵
C.prototype.setMatrix = function(aH) {
  for (var aI = 0; aI < 16; aI++) { this.matrix4x4[aI] = aH[aI]; }
};

// 全局配置对象（window.Live2D === Q）
Q.glContext = new Array();
Q.frameBuffers = new Array();
Q.IGNORE_CLIP = false;          // 只影响 2D 路径，对 WebGL 无效
Q.clippingMaskBufferSize = 256; // setupClip 会把 viewport 改成这个尺寸
```

---

## 六、可抄的资源（调研结论）

| 资源 | 内容 | 可抄性 |
|---|---|---|
| `live2d.min.js`（项目自带，129 KB） | Cubism 2 完整 WebGL 运行时 | ✅ 直接用 |
| `pixi-live2d-display`（npm 0.4.0） | 未压缩 `cubism2.js`（75.8 KB） | ✅ **读它的 `updateWebGLContext` 就能拿到正确序列** |
| `L2DW`（B站整合包里的 7z） | Unity 编译产物，无源码 | ❌ 只能看行为 |
| `see-through/scrap_model.py` | 读 PNG drawable + meta.json，不解析 .moc | ❌ 不是渲染器 |

**`pixi-live2d-display` 的 `updateWebGLContext` 是这次突破的关键参考**：

```js
updateWebGLContext(gl, glContextID) {
  const drawParamWebGL = this.coreModel.drawParamWebGL;
  drawParamWebGL.firstDraw = true;
  drawParamWebGL.setGL(gl);
  drawParamWebGL.glno = glContextID;
  for (const prop in drawParamWebGL) { /* 清 WebGLBuffer */ }
  const clipManager = this.coreModel.getModelContext().clipManager;
  clipManager.curFrameNo = glContextID;
  const framebuffer = gl.getParameter(gl.FRAMEBUFFER_BINDING);
  clipManager.getMaskRenderTexture();
  gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
}
```

---

## 七、待做的集成工作

| 项 | 工作量 | 风险 | 备注 |
|---|---|---|---|
| Python ↔ Node 通信 | 2~3 天 | 低 | 管道（stdout 传裸 RGBA）或共享内存 |
| 动作/表情/口型移植 | 3~5 天 | 中 | 把 `_apply_state` 翻成 JS |
| 多模型管理 | 2~3 天 | 低 | 一进程多模型 or 多进程 |
| 与导出流程对接 | 3~5 天 | 中 | 替换 `l2d_renderer.py` 的取帧路径 |
| 物理/呼吸/眨眼验证 | 1~2 天 | 低 | SDK 自带，调 `model.update(dt)` 就会跑 |

**总计 2~3 周。**

---

## 八、三个必须提前说清的风险

### ① `gl` 原生模块的部署

```
gl 8.1.6 需要 node-gyp + VS BuildTools 2022 编译
Windows 首次安装 5~10 分钟
用户机器没有 VS BuildTools 就装不上
```

**解法**：预编译 `.node` 随程序分发（像 ffmpeg.exe 那样）。但要为每个 Node 大版本 + 架构各编一份。

**已实测**：本机用 `D:\Tools\...` 的 node-gyp 10.3.1 + VS BuildTools 2022 + Windows SDK 10.0.26100 编译成功，产物 `webgl.node` 可用。

### ② 裸 RGBA 传输的真实成本还没测（**最大的未知数**）

已测的全部是「不含 IPC」的数字：
- 纯渲染 5.36 ms（910×910）
- 加写文件 14.35 ms（960×1080）

**管道 / 共享内存的真实成本完全未知。**

GPT 评估时指出一个关键数据量：

```
960×1080 RGBA  = 3.96 MiB/帧
1920×1080 RGBA = 7.91 MiB/帧
4 进程 × 30 fps × 3.96 MiB ≈ 475 MiB/s
```

**这个量级的管道性能必须实测。** 之前文档里写的「管道约 2~4 ms」
是我的推算，**不是测量结果，已删除**。

验收建议：
```
先测单进程管道 p50/p95
再测 4 进程同时管道
只有当管道 p95 明显成为瓶颈，才考虑共享内存
```

### ③ 单模型 ≠ 408 个模型

只验证了 1 个模型（`Mashiro_2023冬校服_墨镜去腮红_v1`），而且矩阵里的
顶点范围 `X[303,1696] Y[408,2957]` 是**针对这个模型写的硬编码**。

**408 个模型的以下属性都可能不同**：
- 顶点坐标范围（影响矩阵）
- 纹理数量（1~4 张不等）
- 裁剪遮罩的复杂度
- 参数集合（有的模型没有某些 PARAM）

**「能画出一个」不等于「能画出全部」。** 必须做 10 模型适配测试。

### ④ 授权风险（GPT 列为 P0）

`live2d.min.js` 是 Live2D 的专有运行时，不是开源库。
给它构造 Node 环境垫片、绕过浏览器运行条件，**可能涉及协议中的「移植/改编」**。

**要分开核实**：
| 对象 | 需确认 |
|---|---|
| `live2d.min.js` | 来源、取得时适用的协议、能否改运行环境、能否随应用分发 |
| `.moc` 与纹理（408 个） | 来源、个人/商业使用权限、再分发权限 |
| `headless-gl` | BSD-2-Clause，按许可证保留要求处理 |
| 生成的 MP4 | 模型作者与素材授权是否允许视频用途 |

**不影响原型验证**（原型不涉及分发），但**必须在打包前解决**。

### ⑤ 逐位一致性会变

QtWebEngine 的 PIXI 渲染 vs 原生 GL 渲染，像素不会完全一致（抗锯齿、纹理过滤、浮点精度都不同）。

比 `_over_rgba` 的 1 灰阶差异**更大**。如果要保多进程分段拼接，需要单独评估。

### ⑥ 运行时混淆符号是硬依赖

`live2d.min.js` 是 129 KB 混淆代码，本方案依赖 **7 个内部符号**：

```
Q.getGL / Q.glContext / Q.frameBuffers        全局配置
C.prototype._$ZT                              初始化着色器
C.prototype._$Uo                              绘制
C.prototype.setMatrix                         矩阵
model.drawParamWebGL                          GL 挂载点
clipManager.getMaskRenderTexture              FBO
model.getModelContext().clipManager           裁剪管理
```

**换一个 build 版本这些符号可能全变，而且是静默失效**（JS 找不到符号
只返回 `undefined`，不报错）。

**所以「SHA-256 固定运行时文件」不是可选保险，是硬约束。**
适配器启动时必须校验，不匹配就明确拒绝启动。

---

## 九、建议的推进方式

**先做 3~5 天的最小原型，验证集成风险**：

```
第 1 步：Python 起 Node 子进程
第 2 步：Node 渲一帧 -> 裸 RGBA 走 stdout -> Python numpy 读
第 3 步：实测端到端耗时（含 IPC）
第 4 步：不做动作/表情，只渲静态帧

判据：
  端到端 < 20 ms/帧  -> 继续投入
  端到端 > 40 ms/帧  -> IPC 成本超预期，重新评估
```

**这个原型能回答「2~3 周的投入值不值得」，比直接开工安全。**

---

## 十、环境现状（已验证可用）

```
Node       v24.22.3   C:\Users\80715\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe
                      （DSH 自带，不需要单独装）
gl         8.1.6      已用 node-gyp + VS BuildTools 2022 编译
pngjs      7.0.0      纯 JS，无需编译
node-gyp   10.3.1     D:\scripts\temp\l2d_native_probe\node_modules\.pnpm\node-gyp@10.3.1
VS         BuildTools 2022 + Windows SDK 10.0.26100（已装）

验证脚本：D:\scripts\temp\l2d_native_probe\
  step11_success.js    最小可运行示例
  step12_fit.js        完整角色渲染 + 顶点范围分析
  bench_native.js      多分辨率基准
  bench_transfer.js    传输方式对比
  live2d_fitted.png    成功渲染的产物
```
