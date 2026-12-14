// animator.js —— Cubism 2 的四套参数驱动机制
//
// 对齐 WebGAL 的 ModelInternal.update 顺序（stage_preview.html:434-441）：
//
//     motionManager.update()      <- 动作曲线写参数
//     coreModel.saveParam()       <- 拍快照
//     expression / eyeBlink / focus / physics / pose   <- ★ 这四套
//     emit("beforeModelUpdate")   <- 唯一窗口（口型写在这里）
//     coreModel.update()          <- 参数烘进绘制数据
//     coreModel.loadParam()       <- 参数还原
//
// 我的 renderer.js 原来只做了 motionManager.update() + model.update()，
// 中间四套全缺 —— 所以画面「只有动作波形在动」，没有呼吸/眨眼/发丝/口型。
//
// ## 各机制的 Cubism 2 规范
//
// ### 呼吸（breath）
//   参数：PARAM_BREATH（0~1）、PARAM_ANGLE_X/Y/Z（-30~30）、
//        PARAM_BODY_ANGLE_X/Y/Z
//   周期：约 3.2 秒一个完整呼吸
//   实现：正弦波叠加到 PARAM_BREATH，
//        身体轻微上下 + 头部微转（用 ANGLE_* 模拟）
//
// ### 眨眼（blink）
//   参数：PARAM_EYE_L_OPEN / PARAM_EYE_R_OPEN（0=闭，1=开，可 >1 睁大）
//   规范：随机间隔 2~6 秒一次，闭合过程 ~80ms，睁开 ~120ms
//   实现：状态机（open -> closing -> closed -> opening -> open）
//
// ### 物理（physics）
//   用 model.json 里的 physics.json 配置，通过 PhysicsHair 驱动
//   发丝/裙摆/胸部的弹簧摆动
//   实现：解析 physics.json -> new PhysicsHair() -> setup()
//        -> addSrcParam / addTargetParam -> 每帧 update()
//
// ### 口型（lip）—— ★ 关键修正
//   参数：PARAM_MOUTH_OPEN_Y（0~1）
//   原来的 bug：用「模型全局步号」索引 lip 表，
//   但 pump 传的 lip 表是「clip 内相对帧序」-> 完全错位。
//   现在：由调用方显式传 lipIndex（clip 内的帧号）。

'use strict';

const fs = require('fs');
const path = require('path');

// 日志（写 stderr，避免污染 stdout 的二进制帧协议）
function logAnim(s) {
  try { process.stderr.write('[anim] ' + s + '\n'); } catch (e) {}
}

// ══════════════════════════════════════════════════════════
//  参数所有权表（P1-2，2026-12-12）
// ══════════════════════════════════════════════════════════
//
// ## 为什么需要
//
// GPT 评审指出：「关键帧数大于 1」不等于「这个参数应该由动作独占」。
// 反过来，只有一个关键帧也不一定代表可以被 Breath 覆盖 ——
// 它可能是动作明确指定的静态值。
//
// ## 实测证据（扫描 60 个 .mtn）
//
// 43 种参数「单关键帧但值 ≠ 默认」，当前启发式会误判：
//
//   PARAM_BODY_ANGLE_X   默认 0.00   idle01 指定 2.00     <- 会被 breath 覆盖
//   PARAM_ARM_L_CHANGE   默认 0.00   angry04 指定 1.00    <- 换装开关
//   PARAM_EYELID_L       默认 0.00   angry03 指定 -1.00   <- 表情细节
//   PARAM_BROW_R_Y       默认 0.00   cry01 指定 -0.35
//   PARAM_CHEEK2         默认 0.00   shame02 指定 1.00
//
// 呼吸相关的混合情况：
//   PARAM_BREATH        60 单帧 / 0 多帧   -> 全是常量 0
//   PARAM_ANGLE_X        2 单帧 / 58 多帧  <- 混合，最危险
//   PARAM_BODY_ANGLE_X   1 单帧 / 59 多帧  <- 混合
//
// ## 规则
//
// owner  : 该参数的「主人」，只有它能写
// blend  : 允许叠加（在主人写完之后再乘/加）的其他模块
//
// 未在表里的参数走 inferOwner() 的默认推断。

const PARAM_OWNER = {
  // ── 呼吸独占 ──
  'PARAM_BREATH':        { owner: 'breath', blend: [] },

  // ── 动作独占（头部/身体朝向：呼吸不写）──
  //
  // 早期我把这些给 breath 用了 ±3 振幅，导致：
  //   idle01.mtn 的 ANGLE_Y=-16.08 / ANGLE_Z=-6 被覆盖成 ±2
  //   -> 头部朝向被改 -> 眼球相对头的方向错误（用户报「眼睛朝向不对」）
  'PARAM_ANGLE_X':       { owner: 'motion', blend: [] },
  'PARAM_ANGLE_Y':       { owner: 'motion', blend: [] },
  'PARAM_ANGLE_Z':       { owner: 'motion', blend: [] },
  'PARAM_BODY_ANGLE_X':  { owner: 'motion', blend: [] },
  'PARAM_BODY_ANGLE_Y':  { owner: 'motion', blend: [] },
  'PARAM_BODY_ANGLE_Z':  { owner: 'motion', blend: [] },

  // ── 眼睛开合：动作拥有，表情乘、眨眼乘 ──
  'PARAM_EYE_L_OPEN':    { owner: 'motion', blend: ['expr', 'blink'] },
  'PARAM_EYE_R_OPEN':    { owner: 'motion', blend: ['expr', 'blink'] },

  // ── 眼睑/眉/颊/嘴形：动作或表情拥有（表情可 set 覆盖）──
  'PARAM_EYELID_L':      { owner: 'motion', blend: ['expr'] },
  'PARAM_EYELID_R':      { owner: 'motion', blend: ['expr'] },
  'PARAM_EYE_L_SMILE':   { owner: 'motion', blend: ['expr'] },
  'PARAM_EYE_R_SMILE':   { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_L_Y':      { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_R_Y':      { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_L_X':      { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_R_X':      { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_L_ANGLE':  { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_R_ANGLE':  { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_L_FORM':   { owner: 'motion', blend: ['expr'] },
  'PARAM_BROW_R_FORM':   { owner: 'motion', blend: ['expr'] },
  'PARAM_CHEEK':         { owner: 'motion', blend: ['expr'] },
  'PARAM_CHEEK2':        { owner: 'motion', blend: ['expr'] },
  'PARAM_MOUTH_FORM_01': { owner: 'motion', blend: ['expr'] },
  'PARAM_MOUTH_FORM_Y':  { owner: 'motion', blend: ['expr'] },
  'PARAM_MOUTH_SCALE':   { owner: 'motion', blend: ['expr'] },

  // ── 嘴部开合：口型独占（覆盖动作与表情）──
  'PARAM_MOUTH_OPEN_Y':  { owner: 'lip', blend: [] },

  // ── 换装/部件切换：动作独占（绝不能给 breath）──
  'PARAM_ARM_L_CHANGE':  { owner: 'motion', blend: [] },
  'PARAM_ARM_R_CHANGE':  { owner: 'motion', blend: [] },

  // ── 物理目标参数：物理独占 ──
  'PARAM_CLOTHES_A':     { owner: 'physics', blend: [] },
  'PARAM_HAIR_BACK':     { owner: 'physics', blend: [] },
  'PARAM_HAIR_FRONT':    { owner: 'physics', blend: [] },
  'PARAM_HAIR_SIDE':     { owner: 'physics', blend: [] },
};

/**
 * 推断某参数的所有权（用于表里没有的参数）。
 *
 * @param {string} name 参数 id
 * @param {object} info {count: 关键帧数, first: 第一个值, def: 默认值}
 * @returns {{owner: string, blend: string[]}}
 *
 * 规则（按优先级）：
 *   ① 表里有 -> 用表
 *   ② 动作多关键帧 -> motion 拥有
 *   ③ 动作单关键帧但值 != 默认 -> motion 拥有（★ 关键修复）
 *   ④ 动作单关键帧且值 == 默认 -> 视为无意图，breath 可写
 *   ⑤ 动作没出现 -> breath 可写
 */
function inferOwner(name, info) {
  if (PARAM_OWNER[name]) return PARAM_OWNER[name];
  const cnt = (info && info.count) || 0;
  if (cnt > 1) {
    return { owner: 'motion', blend: [] };
  }
  if (cnt === 1) {
    // ★ 关键修复：单关键帧但值非默认 -> 动作明确指定了静态值
    const first = (info && info.first);
    const def = (info && info.def !== undefined) ? info.def : 0.0;
    if (first !== undefined && Math.abs(first - def) > 1e-6) {
      return { owner: 'motion', blend: [] };
    }
    // 值是默认值：动作没表达意图，可以给 breath
    return { owner: 'breath', blend: [] };
  }
  // 动作没出现：breath 可写
  return { owner: 'breath', blend: [] };
}

// ══════════════════════════════════════════════════════════
//  呼吸
// ══════════════════════════════════════════════════════════
class Breath {
  constructor(model) {
    this.model = model;
    // Cubism 2 的呼吸周期：3.2345 秒（官方 SDK 默认值）
    this.cycle = 3.2345;
    this.enabled = true;
    // 动作驱动的参数集合（由 Animator.setMotionParams 设置）
    this._motionParams = null;
    // P1-2：参数详情 {name: {count, first}}，供 inferOwner 判断所有权
    this._motionInfo = null;
    // 诊断：本帧跳过/写入了多少个
    this._skipped = 0;
    this._written = 0;
    // 探测模型支持哪些参数
    this._params = [];
    // 探测模型支持哪些参数
    //
    // ★ 振幅必须按 Cubism 2 的**规范范围**给（2026-12-12 修正）
    //
    //     PARAM_ANGLE_X/Y/Z       -30 ~ 30     头部朝向
    //     PARAM_BODY_ANGLE_X/Y/Z  -10 ~ 10     身体朝向
    //     PARAM_BREATH              0 ~ 1      呼吸量
    //
    // 我早先只给 ±1.5（ANGLE）和 ±0.5（BREATH），相对规范范围只有 5%
    // 强度 —— 肉眼完全看不出呼吸，而且 ANGLE 太小也带不动眉毛/眼球。
    //
    // 现在：BREATH 用 0~1 全幅（呼吸主参数），ANGLE 用 ±3（规范范围
    //       的 10%，柔和但有感），BODY_ANGLE 用 ±1.5（规范 ±10）。
    const cands = [
      ['PARAM_BREATH', 0.5, 0.5],          // 0~1 全幅
      ['PARAM_ANGLE_X', 0, 3.0],           // 规范 ±30，实际用 3
      ['PARAM_ANGLE_Y', 0, 2.0],
      ['PARAM_ANGLE_Z', 0, 1.5],
      ['PARAM_BODY_ANGLE_X', 0, 1.5],      // 规范 ±10，实际用 1.5
      ['PARAM_BODY_ANGLE_Y', 0, 1.0],
    ];
    for (const [name, c, amp] of cands) {
      try {
        const idx = model.getParamIndex(name);
        if (idx !== null && idx !== undefined && idx >= 0) {
          this._params.push({ name, center: c, amp });
        }
      } catch (e) { /* 无此参数 */ }
    }
  }

  /**
   * @param {number} tSec 该模型已推进的秒数（不是墙钟，保证可复现）
   */
  /** 由 Animator 转发：解析 .mtn 的参数集合 */
  setMotionParams(mtnPath) {
    this._motionParams = null;
    try {
      if (!mtnPath) { logAnim('setMotionParams: 路径为空'); return; }
      if (!fs.existsSync(mtnPath)) {
        logAnim('setMotionParams: 文件不存在 ' + mtnPath);
        return;
      }
      const txt = fs.readFileSync(mtnPath, 'utf8');
      // ★ P1-2：同时记录「关键帧数」和「第一个值」
      //
      // 三代实现的演进：
      //   ① 只看「参数出现过」        -> BREATH 被常量 0 压制，呼吸消失
      //   ② 只看「关键帧数 > 1」      -> BODY_ANGLE_X=2.00（单帧）被误覆盖
      //   ③ 按 inferOwner() 判断所有权（现在） -> 表里查不到时，
      //      还要看「单关键帧的值是否等于默认」
      const active = new Set();     // 动作真正在驱动的参数（关键帧>1）
      const info = {};              // param -> {count, first}
      const re = /^([A-Za-z_][A-Za-z0-9_]*)=(.*)$/gm;
      let m;
      while ((m = re.exec(txt)) !== null) {
        const n = m[1];
        if (n.indexOf('PARAM_') !== 0) continue;
        const body = (m[2] || '').trim();
        const parts = body ? body.split(',') : [];
        let first = undefined;
        let cnt = 0;
        for (const p of parts) {
          const t = p.trim();
          if (!t) continue;
          cnt++;
          if (first === undefined) {
            const v = parseFloat(t);
            if (!isNaN(v)) first = v;
          }
        }
        info[n] = { count: cnt, first: first };
        if (cnt > 1) active.add(n);
      }
      this._motionParams = active;
      this._motionInfo = info;

      // 统计所有权判定结果
      let ownedByMotion = 0;
      let ownedByBreath = 0;
      for (const name of Object.keys(info)) {
        const o = inferOwner(name, info[name]);
        if (o.owner === 'motion') ownedByMotion++;
        else if (o.owner === 'breath') ownedByBreath++;
      }
      logAnim('setMotionParams: ' + active.size + ' 动态, ' +
              Object.keys(info).length + ' 总数 ' +
              '(motion ' + ownedByMotion +
              ', breath 可写 ' + ownedByBreath + ')  <- ' +
              path.basename(mtnPath));
    } catch (e) {
      logAnim('setMotionParams 失败: ' + e.message);
      this._motionParams = null;
    }
  }

  update(tSec) {
    if (!this.enabled) return;
    const ph = (tSec % this.cycle) / this.cycle;      // 0~1
    const a = Math.sin(ph * Math.PI * 2);
    const a2 = Math.sin(ph * Math.PI * 2 + 0.7);      // 相位错开，更自然
    this._skipped = 0;
    this._written = 0;
    for (const p of this._params) {
      // ★★ P1-2：按「参数所有权」决定能否写（不再只看关键帧数）
      //
      // 旧规则：this._motionParams.has(p.name) -> 跳过
      //   问题：只看「关键帧数 > 1」，漏判
      //         「单关键帧但值非默认」= 动作明确指定了静态值
      //   实测案例：idle01 的 PARAM_BODY_ANGLE_X = 2.00（单帧）
      //             旧规则会认为可覆盖 -> 呼吸抹掉动作指定的姿态
      //
      // 新规则：inferOwner(name, info)
      //   owner == 'motion' -> 跳过
      //   owner == 'breath' -> 写
      const o = inferOwner(p.name,
                           (this._motionInfo && this._motionInfo[p.name])
                           || null);
      if (o.owner !== 'breath') {
        this._skipped++;
        continue;
      }
      let v;
      if (p.name === 'PARAM_BREATH') {
        v = p.center + a * p.amp;
      } else if (p.name === 'PARAM_ANGLE_X' ||
                 p.name === 'PARAM_BODY_ANGLE_X') {
        v = p.center + a2 * p.amp;
      } else {
        v = p.center + a * p.amp * 0.5;
      }
      try {
        this.model.setParamFloat(p.name, v);
        this._written++;
      } catch (e) {}
    }
  }


  val(name) {
    try { return this.model.getParamFloat(name); } catch (e) { return 0; }
  }
}

// ══════════════════════════════════════════════════════════
//  眨眼
// ══════════════════════════════════════════════════════════
class EyeBlink {
  constructor(model) {
    this.model = model;
    this.enabled = true;
    this._params = [];
    for (const name of ['PARAM_EYE_L_OPEN', 'PARAM_EYE_R_OPEN']) {
      try {
        const idx = model.getParamIndex(name);
        if (idx !== null && idx !== undefined && idx >= 0) {
          this._params.push(name);
        }
      } catch (e) {}
    }
    // 状态机
    this.factor = 1.0;         // 本帧眨眼系数（由 Animator 统一施加）
    this.state = 'open';       // open | closing | closed | opening

    // ★ v3.11.4 修 bug：动作结束后眨眼导致 EYE_OPEN 指数衰减
    //
    // 原实现每帧 `cur = getParamFloat(name); setParamFloat(name, cur * v)`。
    // 这依赖「动作每帧都重写这个参数」。
    //
    // 动作播放完毕后没人写了，眨眼的 multiplication 就作用在
    // 自己上一帧的输出上 -> 指数衰减 -> 眼睛永久闭合。
    //
    // 实测（tomori/serious01，mtn 135 帧，clip 11.52 秒）：
    //   k=200 (超出 66 帧)  EYE=1.0000
    //   k=210 (超出 76 帧)  EYE=0.0002   ← 掉下去
    //   k=280 (超出 146 帧) EYE=0.0001   ← 永久卡死
    //
    // 修法：维护「动作基线」`_base` 与「上一帧自己的输出」`_prevOut`。
    //   · 若当前值 != 上一帧自己写的输出 -> 说明动作写了 -> 更新基线
    //   · 若相等 -> 动作没写 -> 沿用历史基线（不衰减）
    this._base = {};
    this._prevOut = {};
    this.tState = 0;           // 当前状态已持续时间（秒）
    this.nextIn = this._randInterval();
    this._t = 0;
    // 眨眼时眼睛开度的极值
    this.CLOSED = 0.06;
    // 时长（秒）—— Cubism 2 官方 EyeBlink 的量级
    this.T_CLOSE = 0.08;
    this.T_CLOSED = 0.03;
    this.T_OPEN = 0.12;
  }

  _randInterval() {
    // 2~6 秒随机，确定性伪随机（用固定种子序列，保证可复现）
    // 用简单的 LCG，避免 Math.random 破坏可复现性
    if (this._seed === undefined) this._seed = 12345;
    this._seed = (this._seed * 1103515245 + 12345) & 0x7fffffff;
    const u = (this._seed % 10000) / 10000.0;      // 0~1
    return 2.0 + u * 4.0;                          // 2~6 秒
  }

  /**
   * 捕获「动作写出的基线值」（v3.11.5）。
   *
   * 必须在 `qm.updateParam()` 之后、本类 `update()` 之前调用，
   * 且**只在动作仍在播放时**调用（动作播完就冻结基线）。
   */
  captureBase() {
    if (!this._params.length) return;
    // ★★ v3.11.6（关键修复）：只在眨眼 open 状态捕获基线
    //
    // 数学依据：
    //   open 状态     factor = 1.0  ->  模型里的值 == 基线本身
    //   closing 等状态 factor < 1.0  ->  模型里的值 = 基线 × factor（被污染）
    //
    // 若在非 open 状态捕获，会把「眨眼压过的值」当成基线，
    // 下一帧再乘 factor -> 指数衰减 -> 眼睛永久闭合。
    //
    // 实测 bug（V3 之前）：anon/nf01 动作末帧 EYE=1.00，
    // 但渲染 k=206 起 1.00 -> 0.61 -> 0.14 -> 0.0013 并永久卡死。
    // 根因就是 captureBase 在 closing 状态把 0.61 当成了新基线。
    if (this.state !== 'open') return;
    for (const name of this._params) {
      try {
        const v = this.model.getParamFloat(name);
        if (typeof v === 'number' && !isNaN(v)) {
          this._base[name] = v;
        }
      } catch (e) {}
    }
  }

  update(tSec) {
    if (!this.enabled || !this._params.length) return;
    const dt = Math.max(0, tSec - this._t);
    this._t = tSec;
    this.tState += dt;

    let v = 1.0;
    switch (this.state) {
      case 'open':
        v = 1.0;
        if (this.tState >= this.nextIn) {
          this.state = 'closing';
          this.tState = 0;
        }
        break;
      case 'closing': {
        const p = Math.min(1, this.tState / this.T_CLOSE);
        v = 1.0 + (this.CLOSED - 1.0) * p;
        if (p >= 1) { this.state = 'closed'; this.tState = 0; }
        break;
      }
      case 'closed':
        v = this.CLOSED;
        if (this.tState >= this.T_CLOSED) {
          this.state = 'opening';
          this.tState = 0;
        }
        break;
      case 'opening': {
        const p = Math.min(1, this.tState / this.T_OPEN);
        v = this.CLOSED + (1.0 - this.CLOSED) * p;
        if (p >= 1) {
          this.state = 'open';
          this.tState = 0;
          this.nextIn = this._randInterval();
        }
        break;
      }
    }
    // ★ 眨眼：读当前值（表情已乘过）再乘本帧系数
    //
    // 顺序保证（Animator.step）：
    //   motion.updateParam()  -> 动作写眼睛 = 1.0
    //   expr.captureBase()    -> 记下基线 1.0
    //   expr.update()         -> 眼睛 = 1.0 × 0.75 = 0.75（表情）
    //   blink.update()        -> 眼睛 = 0.75 × 眨眼系数
    // ★ v3.11.5：用「Animator 捕获的动作基线」而不是当前值做乘法
    //
    // V1 曾尝试在 Blink 内部用「cur == 上一帧输出」判断动作是否写了值，
    // 但有反例：动作写 1.0、眨眼 v=1.0 时输出也是 1.0，无法区分。
    // 结果 nf01 在 k>=220 掉到 0.02 永久卡死（动作末 30 帧明明全是 1.00）。
    //
    // 现在基线由 Animator.step() 在 qm.updateParam() 之后显式捕获，
    // 动作播完后停止捕获（冻结基线），彻底消除衰减。
    for (const name of this._params) {
      try {
        const base = (this._base[name] !== undefined)
          ? this._base[name]
          : 1.0;
        this.model.setParamFloat(name, base * v);
      } catch (e) {}
    }
    this.factor = v;
  }
}

// ══════════════════════════════════════════════════════════
//  物理（PhysicsHair）
// ══════════════════════════════════════════════════════════
class Physics {
  /**
   * @param {object} win   buildEnv 的 window（含 PhysicsHair）
   * @param {object} model Live2D 模型
   * @param {string} baseDir 模型目录（找 physics.json）
   * @param {object} mj   model.json（可能含 physics 字段）
   */
  constructor(win, model, baseDir, mj) {
    this.model = model;
    this.hairs = [];
    this.enabled = true;
    this.file = null;
    this.parsed = 0;

    const PH = win.PhysicsHair;
    if (!PH) { this.enabled = false; return; }

    // 找 physics.json：model.json 的 physics 字段（实测是 '.chara/physics.json'）
    let pj = null;
    const cands = [];
    if (mj && mj.physics) cands.push(mj.physics);
    cands.push('.chara/physics.json', 'physics.json',
               'data/physics.json');
    for (const c of cands) {
      const p = path.normalize(path.join(baseDir, c));
      if (fs.existsSync(p)) { pj = p; break; }
    }
    if (!pj) { this.enabled = false; return; }
    this.file = pj;

    let cfg;
    try {
      cfg = JSON.parse(fs.readFileSync(pj, 'utf8'));
    } catch (e) { this.enabled = false; return; }

    const phys = cfg.physics_hair || cfg.PhysicsHair || [];
    for (const item of phys) {
      try {
        const hair = new PH();
        const s = item.setup || {};
        // setup(length, resist, mass) —— physics.json 用 regist/mass
        hair.setup(Number(s.length) || 1.0,
                   Number(s.regist) || Number(s.resist) || 0.2,
                   Number(s.mass) || Number(s.weight) || 1.0);
        // source / target 参数
        const srcs = item.src || item.sources || [];
        for (const sp of srcs) {
          const id = sp.id || sp.Id;
          const ptype = sp.ptype || sp.pType || sp.type || 'x';
          const scale = Number(sp.scale);
          const weight = Number(sp.weight);
          hair.addSrcParam(
            this._ptype(PH, ptype, true), id,
            isNaN(scale) ? 1 : scale,
            isNaN(weight) ? 1 : weight);
        }
        const tgts = item.targets || item.target || [];
        for (const tp of tgts) {
          const id = tp.id || tp.Id;
          const ptype = tp.ptype || tp.pType || tp.type || 'angle';
          const scale = Number(tp.scale);
          const weight = Number(tp.weight);
          hair.addTargetParam(
            this._ptype(PH, ptype, false), id,
            isNaN(scale) ? 1 : scale,
            isNaN(weight) ? 1 : weight);
        }
        this.hairs.push(hair);
        this.parsed++;
      } catch (e) {
        // 单个 hair 失败不影响其他
      }
    }
    if (!this.hairs.length) this.enabled = false;
  }

  /**
   * 把 physics.json 的 ptype 字符串映射成 SDK 常量。
   *
   * ★ 实测 SDK 的真实常量名（反混淆查出来的）：
   *     PhysicsHair.Src    = { SRC_TO_X, SRC_TO_Y, SRC_TO_G_ANGLE }
   *     PhysicsHair.Target = { TARGET_FROM_ANGLE, TARGET_FROM_ANGLE_V }
   *
   * 而不是我以为的 S.X / S.Y / T.ANGLE / T.SCALE / T.POSITION。
   * 用错的常量会导致 addSrcParam/addTargetParam 拿到 undefined ->
   * 物理链根本建不起来 -> PARAM_CLOTHES_A 恒为 0。
   */
  _ptype(PH, name, isSrc) {
    const S = PH.Src || {};
    const T = PH.Target || {};
    const n = String(name || '').toLowerCase();
    if (isSrc) {
      if (n === 'x') return S.SRC_TO_X;
      if (n === 'y') return S.SRC_TO_Y;
      if (n === 'angle' || n === 'g_angle') return S.SRC_TO_G_ANGLE;
      return S.SRC_TO_X;
    }
    if (n === 'angle') return T.TARGET_FROM_ANGLE;
    if (n === 'angle_v' || n === 'v') return T.TARGET_FROM_ANGLE_V;
    return T.TARGET_FROM_ANGLE;
  }

  /**
   * ★ 关键（2026-12-12 查 SDK 源码确认）：
   *   PhysicsHair.update(model, currentTimeMs)
   *   第二个参数是**累计毫秒时间戳**，不是时间增量！
   *
   * 源码（反混淆后）：
   *   update = function(model, tMs) {
   *     if (this._\ == 0) {             // 首次调用
   *       this._\ = this._\ = tMs;    // 只记时间
   *       this._\ = <两点距离>;
   *       return;                          // ★ 不计算，直接返回
   *     }
   *     var dtSec = (tMs - this._\) / 1000;
   *     ...
   *   }
   *
   * 我原来传 dtSec（0.0333）：
   *   · 首次调用后 _\ = 0.0333
   *   · 第二次传 0.0333 -> dtSec = (0.0333-0.0333)/1000 = 0 -> 永远不更新
   *
   * @param {number} tMs 累计毫秒时间戳
   */
  update(tMs) {
    if (!this.enabled) return;
    for (const h of this.hairs) {
      try { h.update(this.model, tMs); } catch (e) {}
    }
  }
}

// ══════════════════════════════════════════════════════════
//  口型（★ 修正索引 bug）
// ══════════════════════════════════════════════════════════
class LipMouth {
  constructor(model) {
    this.model = model;
    this.name = null;
    this.table = null;
    this.gain = 1.0;
    this.tag = '';
    this.lastWritten = null;
    // 探测嘴部参数
    for (const c of ['PARAM_MOUTH_OPEN_Y', 'PARAM_MOUTH_OPEN',
                     'PARAM_MOUTH']) {
      try {
        const idx = model.getParamIndex(c);
        if (idx !== null && idx !== undefined && idx >= 0) {
          this.name = c;
          break;
        }
      } catch (e) {}
    }
  }

  set(table, gain, tag) {
    this.table = Array.isArray(table) ? table : null;
    this.gain = (gain === undefined || gain === null) ? 1.0 : Number(gain);
    this.tag = String(tag || '');
    return this.name;
  }

  /**
   * ★ 用 clip 内的相对帧号索引表，而不是模型全局步号。
   * @param {number} clipFrame clip 内的第几帧（0 开始）
   */
  update(clipFrame) {
    if (!this.table || !this.table.length || !this.name) {
      this.lastWritten = null;
      return;
    }
    let i = Math.floor(clipFrame);
    if (i < 0) i = 0;
    if (i >= this.table.length) i = this.table.length - 1;
    const raw = Number(this.table[i]) || 0;
    const v = Math.max(0, Math.min(1, raw * this.gain));
    try {
      this.model.setParamFloat(this.name, v);
      this.lastWritten = { idx: i, raw: raw, written: v,
                           gain: this.gain, tag: this.tag,
                           len: this.table.length };
    } catch (e) {
      this.lastWritten = { err: String(e.message || e) };
    }
  }

  readback() {
    const lw = this.lastWritten;
    return {
      tag: this.tag,
      has: !!(this.table && this.table.length),
      now: (lw && lw.written !== undefined) ? lw.written : null,
      expect: (lw && lw.written !== undefined) ? lw.written : null,
      k: (lw && lw.idx !== undefined) ? lw.idx : null,
      len: this.table ? this.table.length : 0,
      param: this.name,
      detail: lw || null,
    };
  }
}

// ══════════════════════════════════════════════════════════
//  虚拟时钟（★ 修「动作快」与「没有渐变」）
// ══════════════════════════════════════════════════════════
//
// SDK 源码（live2d.min.js @33914）：
//     getUserTimeMSec = function() {
//       return (P._$CS == P._$W2) ? P.getSystemTimeMSec() : P._$CS;
//     };
//     setUserTimeMSec = function(v) { P._$CS = v; };
//
// MotionQueueManager.updateParam 里的关键代码：
//     var t = P.getUserTimeMSec();
//     if (ent._$z2 < 0) { ent._$z2 = t; ent._$bs = t; ... }
//     var fadeIn  = (this._$dP == 0) ? 1 : calc((t - ent._$bs) / this._$dP);
//     var fadeOut = ...
//     this.updateParamExe(model, t, alpha, ent);
//
// **动作相位和 fade 全用这个 t。** 不接管就是真实墙钟：
//   · 导出 9.7fps，动作按真实时间跑 -> 看起来快进约 3 倍
//   · fade 在真实时间里瞬间完成 -> 看不到渐变
//
// 接管后：每帧 setUserTimeMSec(虚拟毫秒)，动作与 fade 都按我们的帧走。

class VirtualClock {
  constructor(L2D) {
    // UtSystem 实际挂在 window 上，通过 L2D 的引用拿到
    this.Ut = null;
    this.L2D = L2D;
    try {
      // Live2D 命名空间下通常有 UtSystem 的引用；
      // 兜底：从 window 全局找
      this.Ut = (typeof window !== 'undefined' && window.UtSystem)
        ? window.UtSystem : null;
    } catch (e) {}
    this.tMs = 0;
    this.enabled = !!(this.Ut && typeof this.Ut.setUserTimeMSec === 'function');
  }

  /** 每次推进前把时钟设为虚拟毫秒 */
  set(tMs) {
    this.tMs = tMs;
    if (!this.enabled) return false;
    try {
      this.Ut.setUserTimeMSec(tMs);
      return true;
    } catch (e) {
      return false;
    }
  }

  /** 读回（确认生效） */
  get() {
    if (!this.enabled) return null;
    try { return this.Ut.getUserTimeMSec(); } catch (e) { return null; }
  }
}

// ══════════════════════════════════════════════════════════
//  表情（Cubism 2 expression，完整语义）
// ══════════════════════════════════════════════════════════
//
// ## 为什么不能简单 setParamFloat
//
// 实测 .exp.json（tomori/angry01）：
//     {"id":"PARAM_EYE_R_OPEN","val":0.75,"calc":"mult"}
//     {"id":"PARAM_EYELID_R","val":-0.3}
//
// `calc:"mult"` 是**乘法**：眼睛开合度 × 0.75。
// 当赋值会：① 眼睛被强制 0.75（该半闭的表情全半闭）
//          ② 与眨眼冲突（眨眼写 1.0，表情又设 0.75）
//          ③ 表情的层级叠加丢失。
//
// ## 三态
//
//   set   : 直接赋值（无 calc 字段）
//   mult  : val × 当前值（眼睛/嘴开合度）
//   add   : 当前值 + val（部分模型用）
//
// ## fade
//
//   fade_in / fade_out（毫秒）：切换表情时线性过渡。
//   实现：记录 from/to 两组参数值 + 起止时间，update 时按进度插值。
class Expression {
  constructor(model, L2D) {
    this.model = model;
    this.enabled = true;
    this.curName = '';
    this.curFile = null;
    // 当前生效的表情参数定义（数组）
    this.params = [];
    // fade 状态
    this.fadeMs = 0;
    this.fadeT = 0;          // 已流逝（秒）
    this.fading = false;
    // 快照（fade 起点值）
    this._snap = null;
    this._base = null;       // 动作阶段写出的基线值（mult 用）
    // ★ 历史见过的所有 mult 参数 id（v3.11.3）
    //
    // 为什么需要：captureBase() 原来遍历 this.params（当前表情的参数），
    // 表情清空后 this.params = [] -> _base 不再刷新 -> 陈旧值污染。
    // 实测后果：切回空表情后 EYE_OPEN 永久卡在 0.0002，
    // 之后所有表情都失效（眼睛永远闭着）。
    this._baseKeys = null;
    this._applied = new Set();   // 本表情实际写过的 mult 参数 id
    this.stats = { loads: 0, applies: 0, mult: 0, set: 0, add: 0 };
  }

  /**
   * 解析 .exp.json -> 参数定义数组。
   * @returns {{params: Array, fadeIn: number, fadeOut: number}|null}
   */
  static parse(filePath, fs) {
    try {
      const raw = fs.readFileSync(filePath, 'utf8');
      const j = JSON.parse(raw);
      const arr = j.params || j.Params || [];
      const out = [];
      for (const it of arr) {
        const id = it.id || it.Id || '';
        if (!id) continue;
        let val = it.val !== undefined ? it.val
                : (it.Val !== undefined ? it.Val : undefined);
        if (val === undefined) continue;
        val = Number(val);
        if (isNaN(val)) continue;
        const calc = String(it.calc || it.Calc || 'set').toLowerCase();
        out.push({ id: id, val: val,
                   calc: (calc === 'mult') ? 'mult'
                       : (calc === 'add') ? 'add' : 'set' });
      }
      return {
        params: out,
        fadeIn: Number(j.fade_in || j.fadeIn || 500) || 0,
        fadeOut: Number(j.fade_out || j.fadeOut || 500) || 0,
      };
    } catch (e) {
      return null;
    }
  }

  /**
   * 捕获「动作阶段写出的基线值」。
   *
   * 必须在 motionManager.updateParam() 之后、本类 update() 之前调用。
   * 这样 mult 计算永远基于动作值，不会累积表情自己的输出。
   *
   * 实测教训：连续切表情 angry01(×0.75) -> angry02(×0.47) -> smile01(×0.8)
   * 若 base 取当前值，会变成 1.0×0.75=0.75，0.75×0.47=0.353，0.353×0.8=0.28
   * 逐次衰减，最终眼睛全闭（serious01 实测到 0.000）。
   */
  captureBase() {
    if (!this._base) this._base = {};
    if (!this._baseKeys) this._baseKeys = new Set();
    // ★ 只捕获「动作刚写的值」。
    //
    // 时序保证（Animator.step）：
    //   qm.updateParam()   -> 动作写参数（眼睛 = 1.0）
    //   expr.captureBase() -> 此刻读到的就是动作值
    //   expr.update()      -> 乘/设为表情值
    //
    // 所以 captureBase 必须在 expr.update 之前，且**每帧都做**。
    //
    // ★★ v3.11.3 修 bug：遍历 `_baseKeys` 而不是 `this.params`
    //
    // 原来遍历 this.params（当前表情的参数列表）。切回空表情时
    // set('', null) 把 this.params = []，于是整个循环跳过，
    // _base 停留在「上一帧表情输出」的污染值上。
    //
    // 实测后果（连续切表情）：
    //   起始 nf01     EYE 1.0000
    //   切 smile02    EYE 0.0000
    //   切回空        EYE 0.0002   ← 应该 1.0
    //   切 angry01    EYE 0.0088
    //   切回空2       EYE 0.0000   ← 永久卡死，后续所有表情失效
    //
    // 现在维护 `_baseKeys`（历史见过的所有 mult 参数），即使当前表情
    // 为空也持续刷新基线。
    const keys = (this.params && this.params.length)
      ? this.params.map(p => p.id)
      : Array.from(this._baseKeys);
    for (const id of keys) {
      try {
        let v = this.model.getParamFloat(id);
        if (typeof v !== 'number' || isNaN(v)) v = 1.0;
        // mult 参数的合法范围通常是 0~2，超出说明被污染了
        if (v < -0.01 || v > 4) v = 1.0;
        this._base[id] = v;
        this._baseKeys.add(id);
      } catch (e) {
        this._base[id] = 1.0;
        this._baseKeys.add(id);
      }
    }
  }

  /** 设置表情（带 fade 起点快照） */
  set(name, parsed) {
    // ★ 切换表情前，把「旧表情乘过的 mult 参数」还原成基线
    //
    // 实测 bug（2026-12-12）：
    //   anon/smile02  EYE mult 0    -> 眼睛变 0
    //   anon/smile01  无眼睛参数     -> 眼睛应回到 1.0，实际是 0.038
    //   因为 smile01 不写眼睛，上一表情的 0 就残留下来了。
    //
    // 修法：切表情时用 _base（动作基线）把旧的 mult 参数写回去。
    // ★ 还原「上一个表情」写过的所有 mult 参数（不是新表情的）
    //
    // 实测 bug：anon/smile02（EYE mult 0）-> anon/smile01（无眼睛参数）
    //   smile01 的 params 里没有 EYE，所以按「新表情参数」还原不到它，
    //   眼睛残留 0.038（几乎闭上）。
    //
    // 正确：维护 _applied（本表情实际写过的 mult 参数），切换时
    // 按它还原成 _base 里的动作基线。
    if (this._applied && this._applied.size) {
      if (!this._base) this._base = {};
      for (const id of this._applied) {
        try {
          // ★ v3.11.3：_base 缺失时用「模型当前值」兜底。
          //
          // 模型当前值是「动作刚写的」，比陈旧 _base 可靠。
          // 但若当前值已被表情污染成 0，就退回 1.0（mult 的中性值）。
          let base = this._base[id];
          if (base === undefined) {
            base = this.model.getParamFloat(id);
            if (typeof base !== 'number' || isNaN(base)
                || base < -0.01 || base > 4) {
              base = 1.0;
            }
          }
          this.model.setParamFloat(id, base);
        } catch (e) {}
      }
      this._applied.clear();
    }
    this.curName = String(name || '');
    if (!parsed || !parsed.params || !parsed.params.length) {
      // 空表情：清掉（相当于 default）
      this.params = [];
      this.fading = false;
      return false;
    }
    // 拍快照：当前这些参数的现值
    const snap = {};
    for (const p of parsed.params) {
      try { snap[p.id] = this.model.getParamFloat(p.id); }
      catch (e) { snap[p.id] = 0; }
    }
    this._snap = snap;
    this.params = parsed.params;
    this.fadeMs = parsed.fadeIn || 0;
    this.fadeT = 0;
    this.fading = this.fadeMs > 0;
    this.stats.loads += 1;
    return true;
  }

  /**
   * 每帧应用。**必须在动作之后、眨眼之前调用**。
   * @param {number} dtSec 本帧时长（秒）
   */
  update(dtSec) {
    if (!this.enabled || !this.params.length) return;
    // fade 进度（0~1）
    let a = 1.0;
    if (this.fading) {
      this.fadeT += dtSec;
      const ms = Math.max(1, this.fadeMs);
      a = Math.min(1.0, (this.fadeT * 1000) / ms);
      if (a >= 1.0) this.fading = false;
    }
    for (const p of this.params) {
      try {
        // ★ 必须用「动作产出的基线」，不是「当前值」
        //
        // 原实现用 this.model.getParamFloat(p.id) 当 base：
        //   第 1 帧：0.75（动作值）x 0.75 = 0.5625
        //   第 2 帧：0.5625（上一帧被表情改过）x 0.75 = 0.42
        //   -> 逐帧衰减，眼睛越来越闭（实测 0.738 -> 0.562 -> 再降）
        //
        // 正确：base 应该是**动作这一帧写的值**。因为 step 的顺序是
        //   motion.updateParam()  <- 动作写 PARAM_EYE_*_OPEN = 0.75
        //   expr.update()        <- 我们乘 0.75 -> 0.5625
        //   blink.update()       <- 再乘眨眼系数
        // 所以 expr.update 只要读「当前值」就是动作值 —— 前提是
        // **每帧动作都会重写这些参数**。
        //
        // ★★★ 关键：mult 的 base 必须是「动作写入的基线」，
        //      绝不能是「上一帧表情写回的值」（会累积衰减）。
        //
        // 实测教训（2026-12-12）：
        //   连续切表情 angry01(0.75) -> angry02(0.47) -> smile01(0.8)
        //   若 base 取 current：
        //     1.0 x 0.75 = 0.750       (angry01)
        //     0.750 x 0.47 = 0.353     (angry02)  <- 应该是 0.47
        //     0.353 x 0.8 = 0.282      (smile01)  <- 应该是 0.80
        //   逐次衰减，最终眼睛全闭（实测 serious01 到 0.000）。
        //
        // 正确做法：在**动作阶段之后、表情阶段之前**，把动作写出的值
        // 存成基线（_exprBase）。表情每次都在基线上算，不读自己的输出。
        //
        // 实现：Animator.step 里在 expr.update 之前调 expr.captureBase()
        let base;
        if (p.calc === 'mult') {
          base = (this._base && this._base[p.id] !== undefined)
            ? this._base[p.id]
            : 1.0;
        } else {
          base = (this._snap && this._snap[p.id] !== undefined)
            ? this._snap[p.id] : 0.0;
        }
        let target;
        if (p.calc === 'mult') {
          target = base * p.val;
          this.stats.mult += 1;
        } else if (p.calc === 'add') {
          target = base + p.val;
          this.stats.add += 1;
        } else {
          target = p.val;
          this.stats.set += 1;
        }
        // fade：从「切换瞬间的快照」插值到 target
        const snapV = (this._snap && this._snap[p.id] !== undefined)
          ? this._snap[p.id] : base;
        const v = (a >= 1.0) ? target : (snapV + (target - snapV) * a);
        this.model.setParamFloat(p.id, v);
        if (p.calc === 'mult') {
          this._applied.add(p.id);
          if (!this._baseKeys) this._baseKeys = new Set();
          this._baseKeys.add(p.id);
        }
        this.stats.applies += 1;
      } catch (e) { /* 参数不存在 */ }
    }
  }

  clear() {
    this.params = [];
    this.curName = '';
    this._snap = null;
    this.fading = false;
  }

  readback() {
    return {
      name: this.curName,
      n_params: this.params.length,
      fading: this.fading,
      fade_ms: this.fadeMs,
      stats: Object.assign({}, this.stats),
    };
  }
}

// ══════════════════════════════════════════════════════════
//  Animator：把四套机制串进正确时序
// ══════════════════════════════════════════════════════════
class Animator {
  constructor(env, model, baseDir, mj) {
    this.model = model;
    this.breath = new Breath(model);
    this.blink = new EyeBlink(model);
    this.physics = new Physics(env.win, model, baseDir, mj);
    this.lip = new LipMouth(model);
    // ★ 表情（完整 Cubism 2 语义：calc mult/set/add + fade）
    this.expr = new Expression(model, env.L2D);
    // ★ 虚拟时钟：接管 SDK 的 getUserTimeMSec
    this.clock = new VirtualClock(env.L2D);
    this.tSec = 0;
    this.dtSec = 1 / 30;
    // 当前动作的帧长度（-1 = 未知）。动作播完后冻结眨眼基线，
    // 防止「动作不写了 -> 眨眼在自己的输出上反复相乘 -> 眼睛卡死」。
    this.motionLength = -1;
    this.stats = {
      breath_params: this.breath._params.map(p => p.name),
      blink_params: this.blink._params,
      physics_hairs: this.physics.hairs.length,
      physics_file: this.physics.file,
      mouth_param: this.lip.name,
      clock_enabled: this.clock.enabled,
    };
  }

  /**
   * 解析 .mtn，记录它驱动了哪些参数。
   * 呼吸会跳过这些参数，避免覆盖动作姿态（修「眼睛朝向不对」）。
   */
  setMotionParams(mtnPath) {
    if (!this.breath) return;
    this.breath.setMotionParams(mtnPath);
    // ★ v3.11.5：解析动作帧长度，供 step() 判断「动作是否播完」
    //
    // 动作播完后必须**冻结眨眼基线**，否则眨眼会在自己的输出上
    // 反复相乘 -> EYE_OPEN 指数衰减到 0 -> 眼睛永久闭合。
    //
    // 实测（修复前）：anon/nf01 动作末 30 帧全是 1.00，
    // 渲染 k>=220 后 EYE_OPEN 掉到 0.02 并卡死 5 秒以上。
    try {
      this.motionLength = this._parseMtnLength(mtnPath);
    } catch (e) {
      this.motionLength = -1;
    }
  }

  /**
   * 解析 .mtn 的帧数（最长曲线的值个数）。失败返回 -1（未知 = 不限制）。
   *
   * mtn 是 Live2D Animator 文本格式：
   *   $fps=30
   *   PARAM_ANGLE_X=0,0,1.2,3.4,...    <- 逗号分隔的逐帧值
   */
  _parseMtnLength(path) {
    if (!path) return -1;
    try {
      if (!fs.existsSync(path)) return -1;
      const txt = fs.readFileSync(path, 'utf8');
      let best = 0;
      const lines = txt.split(/\r?\n/);
      for (const raw of lines) {
        const s = raw.trim();
        if (!s || s.charAt(0) === '#' || s.charAt(0) === '$') continue;
        const eq = s.indexOf('=');
        if (eq < 0) continue;
        let n = 0;
        for (const p of s.slice(eq + 1).split(',')) {
          if (p.trim()) n += 1;
        }
        if (n > best) best = n;
      }
      return best > 0 ? best : -1;
    } catch (e) {
      return -1;
    }
  }

  /** 设置表情（parsed 由 Animator.setExpressionFile 解析后传入） */
  setExpression(name, parsed) {
    return this.expr.set(name, parsed);
  }

  setLip(table, gain, tag) {
    return this.lip.set(table, gain, tag);
  }

  /**
   * 推进一帧。**顺序必须与 WebGAL ModelInternal.update 一致**：
   *   motionManager.updateParam()   <- 由调用方先做
   *   breath / blink / physics      <- 这里
   *   lip（beforeModelUpdate 窗口）  <- 这里
   *   model.update()                <- 由调用方最后做
   *
   * @param {object} qm  MotionQueueManager
   * @param {number} clipFrame clip 内相对帧号（口型索引用）
   * @param {number} dtMs 时间步长
   */
  step(qm, clipFrame, dtMs) {
    const dt = (dtMs || 33.333) / 1000;
    this.tSec += dt;
    this.dtSec = dt;

    // ⓪ ★ 先把 SDK 的用户时钟拨到本帧的虚拟时刻
    //
    // 不拨的话，动作相位与 fade 用真实墙钟：
    //   · 导出 9.7fps 而目标 30fps -> 动作看起来快进约 3 倍
    //   · fade in/out 在真实时间里瞬间完成 -> 没有渐变
    this.clock.set(this.tSec * 1000);

    // ① 动作曲线写参数
    if (qm) {
      try { qm.updateParam(this.model); } catch (e) {}
    }
    // ①-b ★ 捕获眨眼基线（v3.11.5）
    //
    // 必须在动作之后立刻做：此刻参数 = 动作写出的值。
    // 动作播完后（clipFrame > motionLength）**停止捕获**，
    // 让基线冻结在最后一个有效值，避免被眨眼自己的输出污染。
    //
    // 实测 bug（修复前）：anon/nf01 动作末 30 帧全是 1.00，
    // 但渲染 k>=220 后 EYE_OPEN 掉到 0.02 并永久卡死。
    if (this.blink && this.blink.captureBase) {
      // ★ v3.11.6：交给 captureBase 内部按「眨眼状态」判断
      //   （原来的 clipFrame > motionLength 判据从未成立，
      //     导致基线被眨眼输出污染 -> 眼睛永久闭合）
      this.blink.captureBase();
    }

    // ★ 临时打点（MUPPET_L2D_TRACE=1）
    if (process.env.MUPPET_L2D_TRACE === '1') {
      try {
        const v = this.model.getParamFloat('PARAM_EYE_L_OPEN');
        (global.__TRACE = global.__TRACE || []).push(
          {s: 'A_after_motion', v: v,
           params: this.params ? this.params.length : 0,
           cur: this.expr ? this.expr.curName : ''});
      } catch (e) {}
    }

    // ② 呼吸
    this.breath.update(this.tSec);

    // ②-b ★ 表情（必须在动作之后、眨眼之前）
    //
    // 顺序依据（WebGAL stage_preview.html:434-441）：
    //     motionManager.update()
    //     expression / eyeBlink / physics
    //     beforeModelUpdate（口型）
    //     coreModel.update()
    //
    // 表情的 PARAM_EYE_*_OPEN 是 calc:"mult"（乘算），
    // 眨眼也在写同一参数。两者相乘是**正确**语义：
    //   表情乘 0.75（半闭） × 眨眼 1.0 = 0.75（半闭，正常）
    //   表情乘 0.75（半闭） × 眨眼 0.06 = 0.045（闭眼，也正常）
    // 所以表情先写、眨眼后乘，顺序不能反。
    // ②-b-1 捕获动作写出的基线（表情 mult 必须基于它，不能基于表情输出）
    this.expr.captureBase();
    if (process.env.MUPPET_L2D_TRACE === '1') {
      try {
        const v = this.model.getParamFloat('PARAM_EYE_L_OPEN');
        const b = this.expr._base
          ? this.expr._base['PARAM_EYE_L_OPEN'] : undefined;
        (global.__TRACE = global.__TRACE || []).push(
          {s: 'B_after_base', v: v, base: b,
           keys: this.expr._baseKeys ? this.expr._baseKeys.size : -1});
      } catch (e) {}
    }
    this.expr.update(this.dtSec);
    if (process.env.MUPPET_L2D_TRACE === '1') {
      try {
        const v = this.model.getParamFloat('PARAM_EYE_L_OPEN');
        (global.__TRACE = global.__TRACE || []).push(
          {s: 'C_after_expr', v: v,
           applied: this.expr._applied ? this.expr._applied.size : -1});
      } catch (e) {}
    }

    // ③ 眨眼
    this.blink.update(this.tSec);
    if (process.env.MUPPET_L2D_TRACE === '1') {
      try {
        const v = this.model.getParamFloat('PARAM_EYE_L_OPEN');
        (global.__TRACE = global.__TRACE || []).push(
          {s: 'D_after_blink', v: v, factor: this.blink.factor,
           state: this.blink.state});
      } catch (e) {}
    }

    // ★ 诊断打点（MUPPET_L2D_TRACE=2）
    if (process.env.MUPPET_L2D_TRACE === '2') {
      try {
        const v = this.model.getParamFloat('PARAM_EYE_L_OPEN');
        const b = this.blink && this.blink._base
          ? this.blink._base['PARAM_EYE_L_OPEN'] : undefined;
        (global.__TRACE2 = global.__TRACE2 || []).push({
          s: 'E_after_blink', v: v, base: b,
          state: this.blink ? this.blink.state : '',
          factor: this.blink ? this.blink.factor : -1,
          ml: this.motionLength, cf: clipFrame,
        });
      } catch (e) {}
    }

    // ④ 物理（传累计毫秒时间戳，SDK 内部自己算增量）
    this.physics.update(this.tSec * 1000);

    // ⑤ 口型（最后写，覆盖动作对嘴的写入）
    if (!this._lipDisabled) {
      this.lip.update(clipFrame);
    }

    // ⑥ 烘焙
    this.model.update(dtMs || 33.333);
  }

  /**
   * 只刷口型，不推进动画。
   *
   * ★ 为什么需要（2026-12-12）：
   *   水位线策略下，重复 k 时 steps=0，整个 step() 不执行，
   *   于是 lip.update() 也不执行 -> 嘴停在上一帧的值 -> 「口型没了」。
   *
   *   但口型是「当前 k 的直接函数」，不是时间累积量：
   *   同一个 k 重发请求时，嘴部也应该是该 k 对应的值。
   *   所以 steps=0 时要单独刷一次嘴。
   */
  /**
   * 只拨时钟，不推进任何状态。
   *
   * ★ 为什么需要（GPT P1-2）：
   *   水位线策略下 steps=0 时 step() 不执行，
   *   于是 setUserTimeMSec 没被调用 -> SDK 的 getUserTimeMSec()
   *   退回真实墙钟 -> 任何后续 updateParam 都用错误时间。
   *   每次请求都要拨时钟，保证 SDK 看到的永远是虚拟时间。
   */
  tickClock() {
    this.clock.set(this.tSec * 1000);
  }

  refreshLip(clipFrame) {
    if (this._lipDisabled) return;
    // ★ 也要拨时钟：否则 SDK 的 getUserTimeMSec 退回真实墙钟，
    //   后续任何 updateParam 都会拿到错误时间（GPT P1-2）
    this.clock.set(this.tSec * 1000);
    this.lip.update(clipFrame);
  }

  readback() {
    return this.lip.readback();
  }

  snapshot() {
    return {
      t: this.tSec,
      clock_ms: this.clock.tMs,
      clock_enabled: this.clock.enabled,
      clock_readback: this.clock.get(),
      breath: this.breath._params.length,
      expression: this.expr.readback(),
      blink_state: this.blink.state,
      blink_next_in: this.blink.nextIn,
      physics: this.physics.hairs.length,
      lip: this.lip.readback(),
      stats: this.stats,
    };
  }
}

module.exports = { Animator, Breath, EyeBlink, Physics, LipMouth, VirtualClock, Expression };
