import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import {
  INITIAL_ROLLBACK_NOTICE,
  MOBILE_VIEWS,
  MOBILE_VIEW_LABELS,
  acknowledgeRollbackNotice,
  computeMobileBadges,
  hasPendingHitlBadge,
  isMobileView,
  isPanelTab,
  isPanelView,
  isRollbackUnread,
  mobileNavLabel,
  panelForView,
  reconcileRollbackNotice,
  rollbackIdentity,
} from '../src/lib/mobileNav.ts';
import type { RollbackIdentitySource, RollbackNoticeState } from '../src/lib/mobileNav.ts';

const makeEvent = (over: Partial<RollbackIdentitySource> = {}): RollbackIdentitySource => ({
  seq: 1,
  receivedAt: '2026-12-20T01:00:00.000Z',
  threadId: 'th-1',
  ...over,
});

// ---- 常量与映射 -------------------------------------------------------------

describe('移动端导航常量与视图映射', () => {
  test('MOBILE_VIEWS：5 个视图按 对话→轨迹→记忆→评测→知识库 排序且无重复', () => {
    assert.deepEqual([...MOBILE_VIEWS], ['chat', 'trace', 'memory', 'eval', 'knowledge']);
    assert.equal(MOBILE_VIEWS.length, 5);
    assert.equal(new Set(MOBILE_VIEWS).size, 5);
  });

  test('MOBILE_VIEW_LABELS：每个视图都有精确中文可见文字', () => {
    assert.deepEqual({ ...MOBILE_VIEW_LABELS }, {
      chat: '对话',
      trace: '轨迹',
      memory: '记忆',
      eval: '评测',
      knowledge: '知识库',
    });
    for (const view of MOBILE_VIEWS) {
      assert.equal(typeof MOBILE_VIEW_LABELS[view], 'string');
      assert.notEqual(MOBILE_VIEW_LABELS[view].trim(), '');
    }
  });

  test('INITIAL_ROLLBACK_NOTICE：初始无已读记录（ack=null），且为冻结只读常量', () => {
    assert.deepEqual({ ...INITIAL_ROLLBACK_NOTICE }, { ack: null });
    assert.equal(INITIAL_ROLLBACK_NOTICE.ack, null);
    assert.equal(Object.isFrozen(INITIAL_ROLLBACK_NOTICE), true);
  });

  test('isMobileView：5 个合法值通过，大小写/拼写/空白/非字符串被拒', () => {
    for (const view of ['chat', 'trace', 'memory', 'eval', 'knowledge']) {
      assert.equal(isMobileView(view), true, view);
    }
    for (const bad of ['Chat', 'CHAT', 'trace ', ' trace', 'tabs', 'eval ', 'knowledgebase', 'settings', '', 'all', null, undefined, 0, true, {}, []]) {
      assert.equal(isMobileView(bad), false, JSON.stringify(bad));
    }
  });

  test('isPanelTab：仅 4 个工程面板键通过，chat 不是桌面 Tab', () => {
    for (const tab of ['trace', 'memory', 'eval', 'knowledge']) {
      assert.equal(isPanelTab(tab), true, tab);
    }
    for (const bad of ['chat', 'Trace', 'eval ', '', 'tabs', 'knowledge ', null, undefined, 1, false, {}, []]) {
      assert.equal(isPanelTab(bad), false, JSON.stringify(bad));
    }
  });

  test('isPanelView：非 chat 的 4 个视图是工程面板视图，chat 不是', () => {
    assert.equal(isPanelView('chat'), false);
    for (const view of ['trace', 'memory', 'eval', 'knowledge'] as const) {
      assert.equal(isPanelView(view), true, view);
    }
  });

  test('panelForView：chat → null；4 个工程视图 → 同名桌面 Tab；与 isPanelView 一致', () => {
    assert.equal(panelForView('chat'), null);
    for (const view of ['trace', 'memory', 'eval', 'knowledge'] as const) {
      assert.equal(panelForView(view), view);
      assert.equal(isPanelView(view), panelForView(view) !== null);
      assert.equal(isPanelTab(panelForView(view)), true);
    }
  });
});

// ---- rollbackIdentity -------------------------------------------------------

describe('rollbackIdentity：threadId#seq#receivedAt', () => {
  test('三字段齐全：稳定输出 threadId#seq#receivedAt', () => {
    assert.equal(
      rollbackIdentity({ threadId: 'th-1', seq: 3, receivedAt: '2026-12-20T01:00:00.000Z' }),
      'th-1#3#2026-12-20T01:00:00.000Z',
    );
  });

  test('threadId 为 null 或缺省 → 以 no-thread 占位', () => {
    assert.equal(rollbackIdentity(makeEvent({ threadId: null })), 'no-thread#1#2026-12-20T01:00:00.000Z');
    assert.equal(
      rollbackIdentity({ seq: 2, receivedAt: 'r' } as unknown as RollbackIdentitySource),
      'no-thread#2#r',
    );
  });

  test('同一事件对象/相同字段重复计算恒等；seq、receivedAt、threadId 任一不同即不同 identity', () => {
    const e = makeEvent({ threadId: 'th-a', seq: 5, receivedAt: '2026-12-20T01:00:00.000Z' });
    assert.equal(rollbackIdentity(e), rollbackIdentity({ ...e }));
    const base = rollbackIdentity(e);
    assert.notEqual(rollbackIdentity({ ...e, seq: 6 }), base);
    assert.notEqual(rollbackIdentity({ ...e, receivedAt: '2026-12-20T01:00:00.001Z' }), base);
    assert.notEqual(rollbackIdentity({ ...e, threadId: 'th-b' }), base);
    assert.notEqual(rollbackIdentity({ ...e, threadId: null }), base);
  });

  test('null / undefined 事件 → null', () => {
    assert.equal(rollbackIdentity(null), null);
    assert.equal(rollbackIdentity(undefined), null);
  });

  test('seq <= 0 或非正数 → null（0、负数）', () => {
    for (const seq of [0, -1, -100]) {
      assert.equal(rollbackIdentity(makeEvent({ seq })), null, String(seq));
    }
  });

  test('seq 缺失或非 number → null；receivedAt 为空串/非 string/缺失 → null', () => {
    assert.equal(rollbackIdentity({ receivedAt: 'r', threadId: 't' } as unknown as RollbackIdentitySource), null);
    for (const seq of ['1', null, undefined, true, {}]) {
      assert.equal(rollbackIdentity(makeEvent({ seq: seq as unknown as number })), null, String(seq));
    }
    for (const receivedAt of ['', null, undefined, 0, {}, []]) {
      assert.equal(
        rollbackIdentity(makeEvent({ receivedAt: receivedAt as unknown as string })),
        null,
        JSON.stringify(receivedAt),
      );
    }
  });

  test('极小正 seq=1 有效；receivedAt 保留原样（含毫秒/时区字符）', () => {
    assert.equal(rollbackIdentity(makeEvent({ seq: 1, receivedAt: 'r' })), 'th-1#1#r');
    assert.equal(
      rollbackIdentity(makeEvent({ seq: 1, threadId: null, receivedAt: '2026-12-20T01:00:00.123+08:00' })),
      'no-thread#1#2026-12-20T01:00:00.123+08:00',
    );
  });
});

// ---- reconcile / acknowledge / unread ---------------------------------------

describe('reconcileRollbackNotice：ack 跟随当前回滚事件', () => {
  const e1 = makeEvent({ seq: 1 });
  const e2 = makeEvent({ seq: 2 });
  const id1 = rollbackIdentity(e1) as string;

  test('初始 ack=null + 有新事件 → 保持无 ack（未读，不能自动已读）', () => {
    const out = reconcileRollbackNotice(INITIAL_ROLLBACK_NOTICE, e1);
    assert.deepEqual({ ...out }, { ack: null });
    assert.equal(out.ack, null);
  });

  test('ack 正是当前事件 identity → 保留 ack（不重复亮）', () => {
    const acked: RollbackNoticeState = { ack: id1 };
    const out = reconcileRollbackNotice(acked, { ...e1 });
    assert.deepEqual({ ...out }, { ack: id1 });
    assert.equal(out.ack, id1);
  });

  test('ack 是旧事件、当前为新 identity → 旧 ack 失效清为 null', () => {
    const stale: RollbackNoticeState = { ack: id1 };
    const out = reconcileRollbackNotice(stale, e2);
    assert.deepEqual({ ...out }, { ack: null });
    assert.equal(isRollbackUnread(e2, out), true);
    // 原始 state 不被就地修改
    assert.equal(stale.ack, id1);
  });

  test('当前无事件（null / undefined / 非法事件）→ 清掉旧 ack；初始态保持 null', () => {
    const acked: RollbackNoticeState = { ack: id1 };
    for (const ev of [null, undefined, makeEvent({ seq: 0 }), makeEvent({ receivedAt: '' })]) {
      assert.deepEqual({ ...reconcileRollbackNotice(acked, ev) }, { ack: null });
      assert.deepEqual({ ...reconcileRollbackNotice(INITIAL_ROLLBACK_NOTICE, ev) }, { ack: null });
    }
  });

  test('幂等：同一 state/event 重复 reconcile 结果不变', () => {
    const acked: RollbackNoticeState = { ack: id1 };
    const once = reconcileRollbackNotice(acked, e1);
    const twice = reconcileRollbackNotice(once, e1);
    assert.deepEqual({ ...twice }, { ack: id1 });
    const cleared = reconcileRollbackNotice(acked, e2);
    assert.deepEqual({ ...reconcileRollbackNotice(cleared, e2) }, { ack: null });
  });

  test('接受冻结 state（只读）不抛错', () => {
    const frozen = Object.freeze({ ack: id1 });
    assert.deepEqual({ ...reconcileRollbackNotice(frozen, e1) }, { ack: id1 });
    assert.deepEqual({ ...reconcileRollbackNotice(frozen, e2) }, { ack: null });
  });
});

describe('acknowledgeRollbackNotice：仅打开轨迹时确认当前事件', () => {
  const e1 = makeEvent({ seq: 4, threadId: 'th-9', receivedAt: '2026-12-20T02:00:00.000Z' });
  const e2 = makeEvent({ seq: 5, threadId: 'th-9', receivedAt: '2026-12-20T02:00:01.000Z' });
  const id1 = rollbackIdentity(e1) as string;

  test('初始 ack=null + 当前事件 → 写入该事件 identity', () => {
    const out = acknowledgeRollbackNotice(INITIAL_ROLLBACK_NOTICE, e1);
    assert.deepEqual({ ...out }, { ack: id1 });
    assert.equal(isRollbackUnread(e1, out), false);
  });

  test('已确认同一事件 → 保持同一 ack；新事件到来 → ack 切到新 identity', () => {
    const acked = acknowledgeRollbackNotice(INITIAL_ROLLBACK_NOTICE, e1);
    assert.equal(acknowledgeRollbackNotice(acked, { ...e1 }).ack, id1);
    const next = acknowledgeRollbackNotice(acked, e2);
    assert.equal(next.ack, rollbackIdentity(e2));
    assert.notEqual(next.ack, id1);
    assert.equal(acked.ack, id1, '原 state 不可变');
  });

  test('无事件（null / undefined / 非法）时确认 → 清空 ack（初始态仍 null）', () => {
    const acked: RollbackNoticeState = { ack: id1 };
    for (const ev of [null, undefined, makeEvent({ seq: 0 })]) {
      assert.deepEqual({ ...acknowledgeRollbackNotice(acked, ev) }, { ack: null });
      assert.deepEqual({ ...acknowledgeRollbackNotice(INITIAL_ROLLBACK_NOTICE, ev) }, { ack: null });
    }
  });

  test('重复 acknowledge 幂等，不产生新 ack 值', () => {
    const once = acknowledgeRollbackNotice(INITIAL_ROLLBACK_NOTICE, e1);
    const twice = acknowledgeRollbackNotice(once, e1);
    assert.deepEqual({ ...twice }, { ack: id1 });
  });
});

describe('isRollbackUnread：只对「存在且未确认的当前事件」为真', () => {
  const e1 = makeEvent({ seq: 1 });
  const e2 = makeEvent({ seq: 2 });
  const id1 = rollbackIdentity(e1) as string;

  test('有事件且从未确认 → true；确认后 → false；新事件 → true', () => {
    assert.equal(isRollbackUnread(e1, INITIAL_ROLLBACK_NOTICE), true);
    const acked: RollbackNoticeState = { ack: id1 };
    assert.equal(isRollbackUnread(e1, acked), false);
    assert.equal(isRollbackUnread({ ...e1 }, acked), false);
    assert.equal(isRollbackUnread(e2, acked), true);
  });

  test('无事件 / 非法事件恒为 false（即使 ack=null 或 ack 指向别的 identity）', () => {
    assert.equal(isRollbackUnread(null, INITIAL_ROLLBACK_NOTICE), false);
    assert.equal(isRollbackUnread(undefined, INITIAL_ROLLBACK_NOTICE), false);
    assert.equal(isRollbackUnread(null, { ack: id1 }), false);
    assert.equal(isRollbackUnread(makeEvent({ seq: 0 }), INITIAL_ROLLBACK_NOTICE), false);
    assert.equal(isRollbackUnread(makeEvent({ seq: -3 }), { ack: 'other' }), false);
    assert.equal(isRollbackUnread(makeEvent({ receivedAt: '' }), INITIAL_ROLLBACK_NOTICE), false);
  });

  test('完整生命周期：新事件亮 → 打开轨迹确认灭 → 切走保持灭 → 新回滚重新亮 → 清空不误亮 → 同字段新对象不复活旧 ack', () => {
    let state = INITIAL_ROLLBACK_NOTICE;
    assert.equal(isRollbackUnread(e1, state), true);
    state = reconcileRollbackNotice(state, e1);
    assert.equal(isRollbackUnread(e1, state), true, '仅到达未确认仍亮');
    state = acknowledgeRollbackNotice(state, e1);
    assert.equal(isRollbackUnread(e1, state), false, '确认后灭');
    state = reconcileRollbackNotice(state, { ...e1 });
    assert.equal(isRollbackUnread({ ...e1 }, state), false, '重新渲染同一事件不复活');
    state = reconcileRollbackNotice(state, e2);
    assert.deepEqual({ ...state }, { ack: null });
    assert.equal(isRollbackUnread(e2, state), true, '新 identity 重新亮');
    state = acknowledgeRollbackNotice(state, e2);
    state = reconcileRollbackNotice(state, null);
    assert.deepEqual({ ...state }, { ack: null }, '事件清空同时清 ack');
    assert.equal(isRollbackUnread(null, state), false);
    state = reconcileRollbackNotice(state, { ...e2 });
    assert.equal(isRollbackUnread(e2, state), true, '清空后即使同字段事件再来也不会继承旧 ack');
  });
});

// ---- HITL / 汇总 / 文案 -----------------------------------------------------

describe('hasPendingHitlBadge 与 computeMobileBadges', () => {
  const e1 = makeEvent({ seq: 1 });
  const id1 = rollbackIdentity(e1) as string;

  test('hasPendingHitlBadge：null / undefined 为无待办；对象存在即为有待办', () => {
    assert.equal(hasPendingHitlBadge(null), false);
    assert.equal(hasPendingHitlBadge(undefined), false);
    assert.equal(hasPendingHitlBadge({}), true);
    assert.equal(hasPendingHitlBadge({ tx_id: 'tx-1', tool: 'set_well_valve_state' }), true);
    assert.equal(hasPendingHitlBadge({ status: 'awaiting_hitl' }), true);
  });

  test('computeMobileBadges：无待审批且无回滚 → 两枚均灭', () => {
    assert.deepEqual(computeMobileBadges({ pendingHitl: null, rollbackEvent: null, rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: false, rollback: false });
    assert.deepEqual(computeMobileBadges({ pendingHitl: undefined, rollbackEvent: undefined, rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: false, rollback: false });
  });

  test('computeMobileBadges：仅 HITL → 只亮 hitl；仅未确认回滚 → 只亮 rollback', () => {
    assert.deepEqual(computeMobileBadges({ pendingHitl: { tx_id: 'tx-1' }, rollbackEvent: null, rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: true, rollback: false });
    assert.deepEqual(computeMobileBadges({ pendingHitl: null, rollbackEvent: e1, rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: false, rollback: true });
  });

  test('computeMobileBadges：两者同时存在 → 两枚都亮；回滚已确认不影响 HITL', () => {
    assert.deepEqual(computeMobileBadges({ pendingHitl: { tx_id: 'tx-1' }, rollbackEvent: e1, rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: true, rollback: true });
    assert.deepEqual(computeMobileBadges({ pendingHitl: { tx_id: 'tx-1' }, rollbackEvent: e1, rollbackNotice: { ack: id1 } }), { hitl: true, rollback: false });
    assert.deepEqual(computeMobileBadges({ pendingHitl: { tx_id: 'tx-1' }, rollbackEvent: null, rollbackNotice: { ack: id1 } }), { hitl: true, rollback: false });
  });

  test('computeMobileBadges：旧 ack 不压制新回滚；非法回滚事件不点亮', () => {
    assert.deepEqual(computeMobileBadges({ pendingHitl: null, rollbackEvent: makeEvent({ seq: 2 }), rollbackNotice: { ack: id1 } }), { hitl: false, rollback: true });
    assert.deepEqual(computeMobileBadges({ pendingHitl: null, rollbackEvent: makeEvent({ seq: 0 }), rollbackNotice: INITIAL_ROLLBACK_NOTICE }), { hitl: false, rollback: false });
  });
});

describe('mobileNavLabel：无障碍名 / title 随 Badge 状态追加说明', () => {
  test('无 badge 参数 / 空对象 / 两枚均灭 → 直接返回各视图可见文字', () => {
    for (const view of MOBILE_VIEWS) {
      const base = MOBILE_VIEW_LABELS[view];
      assert.equal(mobileNavLabel(view), base);
      assert.equal(mobileNavLabel(view, {}), base);
      assert.equal(mobileNavLabel(view, { hitl: false, rollback: false }), base);
      assert.equal(mobileNavLabel(view, { hitl: false }), base);
      assert.equal(mobileNavLabel(view, { rollback: false }), base);
    }
  });

  test('HITL 待审批只追加到 chat：「对话，有待审批」', () => {
    assert.equal(mobileNavLabel('chat', { hitl: true }), '对话，有待审批');
    assert.equal(mobileNavLabel('chat', { hitl: true, rollback: false }), '对话，有待审批');
    assert.equal(mobileNavLabel('chat', { hitl: true, rollback: true }), '对话，有待审批');
  });

  test('回滚未读只追加到 trace：「轨迹，有新的 Saga 回滚」', () => {
    assert.equal(mobileNavLabel('trace', { rollback: true }), '轨迹，有新的 Saga 回滚');
    assert.equal(mobileNavLabel('trace', { hitl: false, rollback: true }), '轨迹，有新的 Saga 回滚');
    assert.equal(mobileNavLabel('trace', { hitl: true, rollback: true }), '轨迹，有新的 Saga 回滚');
  });

  test('标记不串台：chat 不因 rollback 改文案，trace 不因 hitl 改文案，memory/eval/knowledge 永不追加', () => {
    assert.equal(mobileNavLabel('chat', { rollback: true }), '对话');
    assert.equal(mobileNavLabel('trace', { hitl: true }), '轨迹');
    assert.equal(mobileNavLabel('memory', { hitl: true, rollback: true }), '记忆');
    assert.equal(mobileNavLabel('eval', { hitl: true, rollback: true }), '评测');
    assert.equal(mobileNavLabel('knowledge', { hitl: true, rollback: true }), '知识库');
  });

  test('与 computeMobileBadges 联动：带状态 label 仅对应视图变化', () => {
    const badges = computeMobileBadges({ pendingHitl: { tx_id: 'tx-1' }, rollbackEvent: makeEvent({ seq: 8 }), rollbackNotice: INITIAL_ROLLBACK_NOTICE });
    assert.deepEqual(badges, { hitl: true, rollback: true });
    assert.equal(mobileNavLabel('chat', badges), '对话，有待审批');
    assert.equal(mobileNavLabel('trace', badges), '轨迹，有新的 Saga 回滚');
    assert.equal(mobileNavLabel('memory', badges), '记忆');
    assert.equal(mobileNavLabel('eval', badges), '评测');
    assert.equal(mobileNavLabel('knowledge', badges), '知识库');
  });
});
