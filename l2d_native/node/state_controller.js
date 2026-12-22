// Live2D Node 渲染后端的协议扩展（兼容层）
//
// 目标：让 Node 进程支持与 L2DRenderer 等价的命令集，
//       使 l2d_pump.py 等调用方**一行不改**就能切换后端。
//
// ## 现有命令（已实现）
//   {"cmd":"load", "path":..., "width":..., "height":...}
//   {"cmd":"render", "frame_id":..., "k":..., "width":..., "height":...}
//   {"cmd":"stats"}
//   {"cmd":"quit"}
//
// ## 新增命令（兼容层）
//   {"cmd":"state", "motion":"anon/nf05", "expression":"anon/default",
//    "lip":[...], "lip_gain":1.0, "lip_tag":"...", "motion_switch":true}
//      -> 应用动作/表情/口型状态，返回 {"ok":true, "changed":{...}}
//
//   {"cmd":"advance", "k":43}
//      -> 推进到第 k 步（单调），每步走 updateParam -> writeMouth -> update
//
//   {"cmd":"seek_grab", "k":43, "dt_ms":33.33, "roi":[x,y,w,h],
//    "max_steps":64, "allow_restart":true}
//      -> 等价于 L2DRenderer.seek_and_grab：推进会 + 抓图
//      -> 返回二进制帧（MUPF）
//
// ## 关键时序（从实测与文档确认）
//
//   queueManager.updateParam(model);   // 1. 动作曲线写参数
//   writeMouth(lip[k]);                // 2. 口型覆盖（必须在 1 之后）
//   model.update(dt_ms);               // 3. 物理 + 顶点变形
//   model.draw();                      // 4. 画
//
// 注意 model.update() 不会重新应用动作曲线（曲线已写进参数），
// 所以口型在它之前写是正确的。

'use strict';

const fs = require('fs');
const path = require('path');

// 去掉角色前缀（`soyo/smile03` -> `smile03`）。仅用于**双方都只剩裸名**
// 的比较：完整键优先命中（见 _motionArr），只有完整键找不到时才退到裸名。
function _stripPrefix(name) {
  const s = String(name || '');
  const idx = s.lastIndexOf('/');
  return idx < 0 ? s : s.slice(idx + 1);
}

// ══════════════════════════════════════════════════════════
//  StateController：管理动作 / 表情 / 口型
// ══════════════════════════════════════════════════════════

class StateController {
  /**
   * @param {object} env   buildEnv 的返回（含 win/LW/L2D）
   * @param {object} model Live2D 模型
   * @param {string} baseDir 模型目录（解析 .mtn 用）
   * @param {object} mj    model.json
   */
  constructor(env, model, baseDir, mj) {
    this.env = env;
    this.model = model;
    this.baseDir = baseDir;
    this.mj = mj;

    this.MQM = env.win.MotionQueueManager;
    if (!this.MQM) throw new Error('MotionQueueManager 缺失');
    this.L2DMotion = env.win.Live2DMotion;
    if (!this.L2DMotion) throw new Error('Live2DMotion 缺失');

    this.qm = new this.MQM();

    // 动作切换的交叉淡化时长（毫秒）
    //
    // 为什么需要显式设：.mtn 里常见 fadein=0（idle01 就是），
    // 那等于关掉渐变，切动作时姿态会瞬间跳。
    // 这里统一给 500ms（Cubism 2 官方示例常用 500~1000）。
    this.fadeInMs = 500;
    this.fadeOutMs = 500;

    // 当前状态
    this.curMotion = '';
    this.curExpression = '';
    this.curLipTag = '';
    this.lip = null;          // 按帧的开口度序列
    this.lipGain = 1.0;

    // 动作缓存（避免重复 loadMotion）
    this._motionCache = new Map();     // group -> motion 对象
    this._exprCache = new Map();       // expr name -> motion 对象

    // 口型参数索引（懒探测）
    this._mouthIdx = null;
    this._mouthName = null;

    // 口型回读（对应 L2DRenderer._LIP_READBACK）
    this._lastMouth = null;

    // 统计
    this.stats = {
      state_calls: 0,
      motion_loads: 0,
      motion_switches: 0,
      expr_loads: 0,
      lip_writes: 0,
      lip_misses: 0,
    };
  }

  // ── 口型参数探测 ─────────────────────────────
  //
  // Cubism 2 的嘴型参数名可能是 PARAM_MOUTH_OPEN_Y（最常见），
  // 也可能是别的。探测一次缓存起来。
  _detectMouthParam() {
    if (this._mouthIdx !== null) return this._mouthIdx;
    const cands = ['PARAM_MOUTH_OPEN_Y', 'PARAM_MOUTH_OPEN', 'PARAM_MOUTH'];
    for (const name of cands) {
      try {
        const idx = this.model.getParamIndex(name);
        if (idx !== null && idx !== undefined && idx >= 0) {
          this._mouthIdx = idx;
          this._mouthName = name;
          return idx;
        }
      } catch (e) { /* 参数不存在 */ }
    }
    this._mouthIdx = -1;      // 标记「查过了，没有」
    return -1;
  }

  // ── 动作组名 -> .mtn 绝对路径 ────────────────
  _motionPath(group) {
    const arr = this._motionArr(group);
    if (!arr || !arr.length) return null;
    const f = arr[0].file;
    if (!f) return null;
    const p = path.normalize(path.join(this.baseDir, f));
    return fs.existsSync(p) ? p : null;
  }

  // ★ v3.11.27：**角色前缀回退**（工程用 soyo/smile03，模型是裸键 smile03）
  //
  // 素世等模型的 model.json 用**裸键**（`smile03`），而工程 clip 与全局
  // 动作表用**角色前缀**（`soyo/smile03`）。原来按 group 直接查表 ->
  // 查不到 -> 动作不播 -> 立绘冻在默认姿势（用户看到的「木桩」）。
  //
  // 规则与 Python 侧 cubism_keys.normalize_key 一致：
  //   ① 完整键命中 -> 原样用（anon/tomori 等带前缀模型不受影响）
  //   ② 未命中且斜杠后的裸名在模型里 -> 用裸名
  //   ③ 都不在 -> 返回 null（保持既有「未知动作」语义）
  _motionArr(group) {
    const motions = this.mj.motions || {};
    const hit = motions[group];
    if (hit) return hit;
    const idx = String(group || '').lastIndexOf('/');
    if (idx < 0) return null;
    const short = String(group).slice(idx + 1);
    const byShort = motions[short];
    return byShort || null;
  }

  // ── 表情名 -> .mtn/.exp 绝对路径 ─────────────
  _exprPath(name) {
    const arr = (this.mj.expressions || []);
    // ① 精确匹配优先
    for (const it of arr) {
      const n = it.name || it.Name || '';
      if (n === name) {
        const f = it.file || it.File || '';
        if (!f) return null;
        const p = path.normalize(path.join(this.baseDir, f));
        return fs.existsSync(p) ? p : null;
      }
    }
    // ② 精确没命中才退到「裸名相同」（工程 soyo/smile03 vs 模型 smile03）
    const want = _stripPrefix(name);
    for (const it of arr) {
      const n = it.name || it.Name || '';
      if (n && _stripPrefix(n) === want) {
        const f = it.file || it.File || '';
        if (!f) return null;
        const p = path.normalize(path.join(this.baseDir, f));
        return fs.existsSync(p) ? p : null;
      }
    }
    return null;
  }

  // ── 加载动作（带缓存） ───────────────────────
  _loadMotion(group) {
    if (this._motionCache.has(group)) return this._motionCache.get(group);
    const p = this._motionPath(group);
    if (!p) return null;
    try {
      const md = fs.readFileSync(p);
      // ★ loadMotion 内部用 getUint8()，必须 DataView
      const dv = new DataView(md.buffer, md.byteOffset, md.byteLength);
      const mo = this.L2DMotion.loadMotion(dv);
      if (mo) {
        this._motionCache.set(group, mo);
        this.stats.motion_loads++;
      }
      return mo;
    } catch (e) {
      return null;
    }
  }

  // ── 设置状态 ─────────────────────────────────
  /**
   * @param {object} st {motion, expression, lip, lip_gain, lip_tag,
   *                     motion_switch}
   * @returns {object} {changed: {...}, err: null|string}
   */
  setState(st) {
    this.stats.state_calls++;
    const out = { changed: {}, err: null };
    try {
      const mo = String(st.motion || '');
      const ex = String(st.expression || '');
      const lipVal = st.lip;
      const lipGain = Number(st.lip_gain) || 1.0;
      const lipTag = String(st.lip_tag || '');
      const forceSwitch = !!st.motion_switch;

      // ① 动作
      if (mo && (mo !== this.curMotion || forceSwitch)) {
        const m = this._loadMotion(mo);
        if (m) {
          // ★ 动作切换的平滑处理（2026-12-12 修「切换会重置而不是平滑」）
          //
          // 原来这里调了 `this.qm.stopAllMotions()` —— 它把整个队列清空，
          // 旧动作立即消失，新动作独占权重 -> 姿态瞬间跳到新动作第 0 帧，
          // 观感就是「重置」而不是「平滑切换」。
          //
          // SDK 的 startMotion 本身就有交叉淡化机制（live2d.min.js @103130）：
          //     startMotion = function(motion) {
          //       for (每个已有 motion)
          //         motion._$qS(motion._$w0.getFadeOut());  // 让旧动作 fade out
          //       ...
          //       this.motions.push(newEnt);                // 新动作入队
          //     }
          // 而 MotionQueueManager.updateParam 会让队列里**所有** motion
          // 各自 updateParam，按各自的 alpha（fadeIn/fadeOut）加权混合。
          //
          // 所以正确做法是：**不清空**，直接 startMotion，
          // 旧动作会按自己的 getFadeOut() 淡出，新动作按 fadeIn 淡入。
          //
          // 另外要显式 setFadeIn：.mtn 里常有 `$fadein=0`（idle01 就是），
          // 那会让新动作立刻全权重，同样看不到渐变。
          try {
            if (typeof m.setFadeIn === 'function') {
              m.setFadeIn(this.fadeInMs);
            }
            if (typeof m.setFadeOut === 'function') {
              m.setFadeOut(this.fadeOutMs);
            }
          } catch (e) { /* 忽略 */ }

          const mid = this.qm.startMotion(m);
          this.curMotion = mo;
          this.stats.motion_switches++;
          out.changed.motion = {
            group: mo, motionId: mid,
            fadeIn: this.fadeInMs, fadeOut: this.fadeOutMs,
            queue: this.qm.motions ? this.qm.motions.length : -1,
          };
        } else {
          out.changed.motion = { group: mo, err: 'loadMotion 失败' };
        }
      }

      // ② 表情（2026-12-22 修「表情切换硬切」）
      //
      // 原来这里调 _applyExpressionFile(ep) 用 setParamFloat 直接硬写表情参数；
      // 紧接着 renderer.js 的 state 命令又调 animator.expr.setExpression()，
      // 后者拍 fade 起点快照时读到的已经是**硬写后的新表情值**，
      // 于是 fade 从 target 到 target，500ms 渐变被完全抵消 -> 硬切。
      // 更糟的是它把 calc:"mult" 当赋值、也不还原旧表情的 set 参数。
      //
      // 现在表情参数**完全交给 animator.js 的 Expression 状态机**
      // （支持 calc mult/set/add + fade_in 平滑 + 旧参数淡出），
      // 这里只维护 curExpression 供 snapshot/诊断使用，不再碰模型参数。
      if (ex !== this.curExpression) {
        const ep = ex ? this._exprPath(ex) : null;
        this.curExpression = ex;
        if (ex && !ep) {
          out.changed.expression = { name: ex, err: '文件不存在' };
        } else {
          this.stats.expr_loads++;
          out.changed.expression = { name: ex, ok: !!ep, via: 'animator.expr' };
        }
      }

      // ③ 口型
      if (lipVal !== null && lipVal !== undefined) {
        // 新表（tag 变了）或者第一次
        if (lipTag !== this.curLipTag || this.lip === null) {
          this.curLipTag = lipTag;
          out.changed.lip = { tag: lipTag, n: lipVal.length || 0 };
        }
        if (Array.isArray(lipVal)) {
          this.lip = lipVal;
          this.lipGain = lipGain;
          // ★ 收到口型时立刻探测嘴部参数（而不是等第一次 writeMouth）。
          //   否则 snap 查询会看到 mouth_param=null，虽然功能正常但
          //   调用方无法确认「口型究竟写到哪个参数上」。
          this._detectMouthParam();
        }
      } else if (lipVal === null) {
        // 显式关闭
        this.lip = null;
        this.curLipTag = '';
        out.changed.lip = { off: true };
      }
    } catch (e) {
      out.err = String(e && e.message ? e.message : e);
    }
    return out;
  }

  // ── 应用表情文件（已停用，仅保留兼容） ──────────
  //
  // 2026-12-22：表情改由 animator.js 的 Expression 状态机统一处理
  // （calc mult/set/add + fade_in 平滑 + 旧参数淡出），本方法不再被
  // setState 调用。直接 setParamFloat 会破坏 fade 快照并造成硬切。
  _applyExpressionFile(p) {
    try {
      const raw = fs.readFileSync(p, 'utf8');
      const j = JSON.parse(raw);
      const params = j.params || j.Params || [];
      if (!params.length) return false;
      let n = 0;
      for (const it of params) {
        const id = it.id || it.Id || '';
        const val = it.val !== undefined ? it.val : it.Val;
        if (!id || val === undefined) continue;
        try {
          this.model.setParamFloat(id, Number(val));
          n++;
        } catch (e) { /* 参数不存在 */ }
      }
      return n > 0;
    } catch (e) {
      return false;
    }
  }

  // ── 每步：写口型 ─────────────────────────────
  writeMouth(step) {
    if (!this.lip || !this.lip.length) return;
    const idx = this._detectMouthParam();
    if (idx < 0) {
      this.stats.lip_misses++;
      this._lastMouth = { ok: false, reason: 'no-mouth-param', step };
      return;
    }
    // 口型序列与 k 同网格，越界用最后一个
    const i = Math.min(step, this.lip.length - 1);
    const raw = Number(this.lip[i]) || 0;
    const v = raw * this.lipGain;
    const clamped = Math.max(0, Math.min(1, v));
    try {
      this.model.setParamFloat(this._mouthName, clamped);
      this.stats.lip_writes++;
      // ★ 记录回读证据（对应 L2DRenderer._LIP_READBACK）
      this._lastMouth = {
        ok: true,
        param: this._mouthName,
        written: clamped,
        raw: raw,
        gain: this.lipGain,
        idx: i,
        step: step,
        tag: this.curLipTag || '',
        len: this.lip.length,
      };
    } catch (e) {
      this.stats.lip_misses++;
      this._lastMouth = { ok: false, reason: String(e.message || e),
                          step: step };
    }
  }

  // 口型回读（供 snap 命令返回，对应 L2DRenderer.lip_readback）
  lipReadback() {
    return {
      tag: this.curLipTag || '',
      has: !!(this.lip && this.lip.length),
      now: (this._lastMouth && this._lastMouth.ok)
            ? this._lastMouth.written : null,
      skipped: null,
      expect: (this._lastMouth && this._lastMouth.ok)
            ? this._lastMouth.written : null,
      k: (this._lastMouth ? this._lastMouth.step : null),
      len: this.lip ? this.lip.length : 0,
      detail: this._lastMouth || null,
    };
  }

  // ── 推进一帧（正确时序） ─────────────────────
  step(step, dtMs) {
    this.qm.updateParam(this.model);    // 1. 动作曲线写参数
    this.writeMouth(step);              // 2. 口型覆盖
    this.model.update(dtMs);            // 3. 物理 + 顶点
  }

  // ── 状态查询 ─────────────────────────────────
  snapshot() {
    return {
      motion: this.curMotion,
      expression: this.curExpression,
      lip_tag: this.curLipTag,
      lip_len: this.lip ? this.lip.length : 0,
      lip_gain: this.lipGain,
      mouth_param: this._mouthName,
      lip_readback: this.lipReadback(),
      stats: Object.assign({}, this.stats),
    };
  }

  dispose() {
    try { this.qm.stopAllMotions(); } catch (e) {}
    this._motionCache.clear();
    this._exprCache.clear();
    this.lip = null;
  }
}

module.exports = { StateController };
