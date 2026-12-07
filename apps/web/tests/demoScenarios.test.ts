import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import {
  DEMO_SCENARIOS,
  dateInputDaysAgo,
  getDemoScenarios,
  isDemoScenarioDomain,
  resolveQuickStartAsOfDate,
} from '../src/lib/demoScenarios.ts';

// 固定基准时刻：2026-12-20T01:30:00Z（UTC 日历日 2026-12-20）
const NOW = Date.UTC(2026, 11, 20, 1, 30, 0);

// ---- 剧本数据 --------------------------------------------------------------

describe('getDemoScenarios / DEMO_SCENARIOS：按域分发的试玩卡片', () => {
  test('it_ops：3 张卡，顺序与 id、标题关键字符合需求', () => {
    const cards = getDemoScenarios('it_ops');
    assert.equal(cards.length, 3);
    assert.deepEqual(
      cards.map((c) => c.id),
      ['it-ops-precondition-guard', 'it-ops-saga-rollback', 'it-ops-context-compaction'],
    );
    assert.match(cards[0]?.title ?? '', /前置护栏拦截/);
    assert.match(cards[1]?.title ?? '', /故障注入与 Saga 逆序回滚/);
    assert.match(cards[2]?.title ?? '', /超长日志/);
    assert.match(cards[2]?.title ?? '', /可逆上下文压缩/);
  });

  test('industrial_scada：2 张卡，双时态 as_of 回溯 + HITL 改参', () => {
    const cards = getDemoScenarios('industrial_scada');
    assert.equal(cards.length, 2);
    assert.deepEqual(
      cards.map((c) => c.id),
      ['scada-bitemporal-asof', 'scada-hitl-valve'],
    );
    assert.equal(cards[0]?.title, '查询双时态历史记忆（as_of 时间点回溯对比）');
    assert.match(cards[0]?.title ?? '', /双时态/);
    assert.match(cards[0]?.title ?? '', /as_of/);
    assert.match(cards[1]?.title ?? '', /高危阀门操作/);
    assert.match(cards[1]?.title ?? '', /HITL 人工审批/);
    assert.match(cards[1]?.description ?? '', /改参|修改参数/);
  });

  test('所有卡片：标题、说明、提示词非空，id 全局唯一，data-scenario-id 稳定', () => {
    const all = [...getDemoScenarios('it_ops'), ...getDemoScenarios('industrial_scada')];
    assert.equal(all.length, 5);
    for (const card of all) {
      assert.equal(typeof card.id, 'string');
      assert.notEqual(card.id.trim(), '', 'id 不能为空');
      assert.equal(typeof card.title, 'string');
      assert.notEqual(card.title.trim(), '', `${card.id} 标题不能为空`);
      assert.equal(typeof card.description, 'string');
      assert.notEqual(card.description.trim(), '', `${card.id} 说明不能为空`);
      assert.equal(typeof card.prompt, 'string');
      assert.notEqual(card.prompt.trim(), '', `${card.id} 提示词不能为空`);
    }
    assert.equal(new Set(all.map((c) => c.id)).size, 5);
    assert.equal(new Set(all.map((c) => c.prompt)).size, 5);
  });

  test('每个域 2–4 张，契约常量的域集合仅 it_ops / industrial_scada', () => {
    assert.deepEqual(Object.keys(DEMO_SCENARIOS).sort(), ['industrial_scada', 'it_ops']);
    assert.deepEqual(
      DEMO_SCENARIOS.it_ops.map((c) => c.id),
      getDemoScenarios('it_ops').map((c) => c.id),
    );
    assert.deepEqual(
      DEMO_SCENARIOS.industrial_scada.map((c) => c.id),
      getDemoScenarios('industrial_scada').map((c) => c.id),
    );
    for (const domain of ['it_ops', 'industrial_scada'] as const) {
      const n = getDemoScenarios(domain).length;
      assert.ok(n >= 2 && n <= 4, `${domain} 卡片数 ${n} 应在 2–4`);
    }
  });

  test('未知 / 空 / 错误大小写场景返回 []，不把别的域错配给用户', () => {
    for (const domain of ['', ' ', 'unknown', 'all', 'IT_OPS', 'Industrial_Scada', 'it-ops', 'industrial_scada ', 'ops']) {
      assert.deepEqual(getDemoScenarios(domain), [], `domain=${JSON.stringify(domain)}`);
    }
  });

  test('isDemoScenarioDomain：仅精确匹配两个已知域', () => {
    assert.equal(isDemoScenarioDomain('it_ops'), true);
    assert.equal(isDemoScenarioDomain('industrial_scada'), true);
    for (const domain of ['', 'all', 'IT_OPS', 'it_ops ', 'unknown', 'scada']) {
      assert.equal(isDemoScenarioDomain(domain), false, domain);
    }
  });

  test('asOfDaysAgo：仅双时态卡声明为 7，其余 4 张不声明该字段', () => {
    const all = [...getDemoScenarios('it_ops'), ...getDemoScenarios('industrial_scada')];
    const withAsOf = all.filter((c) => 'asOfDaysAgo' in c);
    assert.deepEqual(withAsOf.map((c) => c.id), ['scada-bitemporal-asof']);
    assert.equal(getDemoScenarios('industrial_scada')[0]?.asOfDaysAgo, 7);
    for (const card of all) {
      if (card.id === 'scada-bitemporal-asof') continue;
      assert.equal(Object.prototype.hasOwnProperty.call(card, 'asOfDaysAgo'), false, card.id);
      assert.equal(card.asOfDaysAgo, undefined, card.id);
    }
  });

  test('同一域重复调用结果稳定（只读、确定性、无副作用）', () => {
    for (const domain of ['it_ops', 'industrial_scada', 'unknown']) {
      assert.deepEqual(getDemoScenarios(domain), getDemoScenarios(domain));
    }
    assert.deepEqual(getDemoScenarios('it_ops').map((c) => c.title), [
      getDemoScenarios('it_ops')[0]?.title,
      getDemoScenarios('it_ops')[1]?.title,
      getDemoScenarios('it_ops')[2]?.title,
    ]);
  });
});

// ---- 提示词与真实工具序列 ---------------------------------------------------

describe('快捷卡片提示词：对应真实引擎演示路径', () => {
  test('guard：只调一次 scale_deployment（replicas=6）且明确跳过 get_service_metrics', () => {
    const prompt = getDemoScenarios('it_ops')[0]?.prompt ?? '';
    assert.match(prompt, /只调用一次 scale_deployment\(service="payment-svc", replicas=6\)/);
    assert.match(prompt, /不要事先调用 get_service_metrics/);
    assert.match(prompt, /跳过监控是故意的/);
    assert.equal(prompt.includes('apply_config_patch'), false);
    assert.equal(prompt.includes('set_well_valve_state'), false);
  });

  test('saga：五步工具严格按 metrics→logs250→ticketP2→scale6→坏补丁 的顺序出现', () => {
    const prompt = getDemoScenarios('it_ops')[1]?.prompt ?? '';
    const seq = [
      'get_service_metrics(service="payment-svc")',
      'fetch_service_logs(service="payment-svc", limit=250)',
      'create_incident_ticket(service="payment-svc", title="支付服务延迟劣化应急演练", severity="P2")',
      'scale_deployment(service="payment-svc", replicas=6)',
      'apply_config_patch(service="payment-svc", patch={"timeout_ms": 1200, "bad_timeout": 50}, simulate_failure=true)',
    ];
    let prev = -1;
    for (const step of seq) {
      const at = prompt.indexOf(step);
      assert.ok(at > prev, `缺少或顺序错误：${step}`);
      prev = at;
    }
    assert.match(prompt, /逆序自动补偿/);
    assert.match(prompt, /不要编造未返回的内容/);
  });

  test('compaction：logs limit=1000 后 read_artifact_blob 按 ERR_OOM_HEAP_512MB 回读原文', () => {
    const prompt = getDemoScenarios('it_ops')[2]?.prompt ?? '';
    const fetchAt = prompt.indexOf('fetch_service_logs(service="payment-svc", limit=1000)');
    const readAt = prompt.indexOf('read_artifact_blob(blob_id=<该 blob_id>, keyword="ERR_OOM_HEAP_512MB")');
    assert.ok(fetchAt >= 0, '缺少 fetch_service_logs(limit=1000)');
    assert.ok(readAt > fetchAt, 'read_artifact_blob 应在 fetch 之后');
    assert.match(prompt, /ARTIFACT_REF/);
    assert.equal(prompt.includes('simulate_failure'), false);
  });

  test('bitemp：as_of 只读回溯、不写死日期或阈值数字、不写记忆', () => {
    const prompt = getDemoScenarios('industrial_scada')[0]?.prompt ?? '';
    assert.match(prompt, /只读/);
    assert.match(prompt, /按本轮 as_of 指定的历史时间点/);
    assert.match(prompt, /告警阈值/);
    assert.match(prompt, /硬件设计极限/);
    assert.match(prompt, /不要编造数字/);
    assert.match(prompt, /不是新的事实告知/);
    // 不写死日期（如 2026-12-13 / ISO 时间戳）与具体数值结论
    assert.equal(/\d{4}-\d{2}-\d{2}/.test(prompt), false, '提示词不应含写死的日期');
    assert.equal(/\d+(?:\.\d+)?\s*(?:MPa|℃)/.test(prompt), false, '提示词不应含写死的数值结论');
    assert.equal(/12\.0|15\.0|9\.5/.test(prompt), false);
    assert.equal(/set_well_valve_state|scale_deployment/.test(prompt), false, '双时态卡不应引入写工具');
  });

  test('hitl：只读遥测→安全联锁→IRREVERSIBLE 关阀，收到挂起即停并强调人工审批', () => {
    const prompt = getDemoScenarios('industrial_scada')[1]?.prompt ?? '';
    const telemetry = prompt.indexOf('read_sensor_telemetry(node_id="well-03")');
    const interlock = prompt.indexOf('check_safety_interlock(node_id="well-03")');
    const valve = prompt.indexOf('set_well_valve_state(node_id="well-03", target_state="CLOSED"');
    assert.ok(telemetry >= 0 && interlock > telemetry && valve > interlock, '三步顺序应为遥测→联锁→关阀');
    assert.match(prompt, /IRREVERSIBLE/);
    assert.match(prompt, /hitl_interrupt/);
    assert.match(prompt, /人工通过审批卡批准、修改参数或拒绝/);
    assert.match(prompt, /不要假定已批准/);
  });
});

// ---- dateInputDaysAgo -------------------------------------------------------

describe('dateInputDaysAgo：UTC 日历日回退', () => {
  test('正常回退：固定基准时刻回退 7 天', () => {
    assert.equal(dateInputDaysAgo(NOW, 7), '2026-12-13');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 11, 20, 1, 30), 7), '2026-12-13');
  });

  test('0 天返回当日 UTC 日期；回退 1 天与 30 天', () => {
    assert.equal(dateInputDaysAgo(NOW, 0), '2026-12-20');
    assert.equal(dateInputDaysAgo(NOW, 1), '2026-12-19');
    assert.equal(dateInputDaysAgo(NOW, 30), '2026-11-20');
  });

  test('跨月：大月回退、三月回退到二月', () => {
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 11, 2, 12), 3), '2026-11-29');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 0, 31, 23, 59), 1), '2026-01-30');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 2, 3, 0, 0), 3), '2026-02-28'); // 2026 非闰年
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 4, 1, 8), 1), '2026-04-30');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 4, 31, 8), 31), '2026-04-30');
  });

  test('跨年：1 月 1 日回退 1 天到上年 12 月 31 日，多天跨年', () => {
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 0, 1, 0, 0, 0), 1), '2025-12-31');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 0, 2, 0, 0, 0), 3), '2025-12-30');
    assert.equal(dateInputDaysAgo(Date.UTC(2027, 0, 1, 23, 59, 59, 999), 365), '2026-01-01');
  });

  test('闰年：2024-03-01 回退 1 天得 2 月 29 日；非闰年 2100 得 2 月 28 日', () => {
    assert.equal(dateInputDaysAgo(Date.UTC(2024, 2, 1, 0, 0, 0), 1), '2024-02-29');
    assert.equal(dateInputDaysAgo(Date.UTC(2024, 2, 1, 0, 0, 0), 2), '2024-02-28');
    assert.equal(dateInputDaysAgo(Date.UTC(2024, 0, 1, 0, 0, 0), 365), '2023-01-01');
    assert.equal(dateInputDaysAgo(Date.UTC(2024, 0, 1, 0, 0, 0), 366), '2022-12-31');
    assert.equal(dateInputDaysAgo(Date.UTC(2100, 2, 1, 0, 0, 0), 1), '2100-02-28');
  });

  test('UTC 零点边界：零点前 1 毫秒仍按 UTC 日历日计算', () => {
    const midnight = Date.UTC(2026, 11, 13, 0, 0, 0, 0);
    assert.equal(dateInputDaysAgo(midnight, 1), '2026-12-12');
    assert.equal(dateInputDaysAgo(midnight - 1, 1), '2026-12-11');
    assert.equal(dateInputDaysAgo(midnight + 1, 1), '2026-12-12');
    assert.equal(dateInputDaysAgo(midnight, 0), '2026-12-13');
    assert.equal(dateInputDaysAgo(midnight, 7), '2026-12-06');
  });

  test('按 UTC 而非本地时区取日期：UTC 23:30 回退 1 天不应因 +8 时区跳到前一天', () => {
    // 在 Asia/Shanghai，该时刻本地已是次日 07:30；结果仍须是 UTC 的 12 月 31 日。
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 0, 1, 23, 30), 1), '2025-12-31');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 11, 20, 23, 30), 7), '2026-12-13');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 11, 20, 23, 30), 0), '2026-12-20');
  });

  test('返回严格 YYYY-MM-DD（补零、10 字符）', () => {
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 0, 5, 1), 0), '2026-01-05');
    assert.equal(dateInputDaysAgo(Date.UTC(2026, 8, 9, 1), 0), '2026-09-09');
    for (const out of [dateInputDaysAgo(NOW, 0), dateInputDaysAgo(NOW, 123), dateInputDaysAgo(NOW, 400)]) {
      assert.match(out, /^\d{4}-\d{2}-\d{2}$/);
      assert.equal(out.length, 10);
    }
  });

  test('纪元前时间戳仍可计算', () => {
    assert.equal(dateInputDaysAgo(Date.UTC(1969, 11, 31, 12), 1), '1969-12-30');
  });

  test('nowMs 非有限数值抛 RangeError：NaN / ±Infinity', () => {
    for (const bad of [NaN, Infinity, -Infinity]) {
      assert.throws(() => dateInputDaysAgo(bad, 1), RangeError, String(bad));
    }
  });

  test('nowMs 非 number 类型抛 RangeError', () => {
    for (const bad of ['1700000000000', null, undefined, true, {}, [], 1700000000000n]) {
      assert.throws(() => dateInputDaysAgo(bad as unknown as number, 1), RangeError, String(typeof bad));
    }
  });

  test('days 非法：负数 / 小数 / NaN / ±Infinity / 非 number 均抛 RangeError', () => {
    for (const bad of [-1, -7, 0.5, 1.5, -0.1, NaN, Infinity, -Infinity, '7', null, undefined, true, {}, []]) {
      assert.throws(() => dateInputDaysAgo(NOW, bad as unknown as number), RangeError, String(bad));
    }
  });

  test('超出 Date 可表示范围（结果 Invalid Date）抛 RangeError 而非泄漏 Invalid Date 错误', () => {
    assert.throws(() => dateInputDaysAgo(NOW, 1e9), RangeError);
    assert.throws(() => dateInputDaysAgo(1e20, 0), RangeError);
  });
});

// ---- resolveQuickStartAsOfDate ----------------------------------------------

describe('resolveQuickStartAsOfDate：快捷卡片点击时的 as_of 决策', () => {
  test('空输入 + 声明 asOfDaysAgo → 自动取 N 天前 UTC 日期', () => {
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 7, nowMs: NOW }), '2026-12-13');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 7, nowMs: Date.UTC(2026, 11, 20, 23, 30) }), '2026-12-13');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 1, nowMs: NOW }), '2026-12-19');
  });

  test('输入框只有空白视作未填 → 自动带入', () => {
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '   ', asOfDaysAgo: 7, nowMs: NOW }), '2026-12-13');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '\t\n', asOfDaysAgo: 7, nowMs: NOW }), '2026-12-13');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 0, nowMs: NOW }), '2026-12-20');
  });

  test('用户已填非空日期 → 原样返回，不被 asOfDaysAgo 覆盖', () => {
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-12-15', asOfDaysAgo: 7, nowMs: NOW }), '2026-12-15');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-12-15', asOfDaysAgo: 0, nowMs: NOW }), '2026-12-15');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-01-01', asOfDaysAgo: 7, nowMs: NOW }), '2026-01-01');
  });

  test('用户非空输入即使非法或带空白也原样返回（由提交流程决定拒绝）', () => {
    assert.equal(resolveQuickStartAsOfDate({ currentInput: 'not-a-date', asOfDaysAgo: 7, nowMs: NOW }), 'not-a-date');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-02-31', asOfDaysAgo: 7, nowMs: NOW }), '2026-02-31');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: ' 2026-12-15 ', asOfDaysAgo: 7, nowMs: NOW }), ' 2026-12-15 ');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-12-13', asOfDaysAgo: undefined, nowMs: NOW }), '2026-12-13');
  });

  test('空输入且卡片未声明 asOfDaysAgo → 返回空串（不自动携带 as_of）', () => {
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: undefined, nowMs: NOW }), '');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '   ', nowMs: NOW }), '');
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: undefined, nowMs: NaN }), '');
  });

  test('空输入 + 非法 asOfDaysAgo → 返回空串（不抛错、不带日期）', () => {
    for (const bad of [-1, 0.5, -7, NaN, Infinity, -Infinity, '7', null, true]) {
      assert.equal(
        resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: bad as unknown as number, nowMs: NOW }),
        '',
        String(bad),
      );
    }
    // 0 是非负整数，属于合法 days：应返回当天
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 0, nowMs: NOW }), '2026-12-20');
  });

  test('自动带入时 nowMs 无效抛 RangeError；但用户非空输入时不依赖 nowMs，不抛错', () => {
    assert.throws(() => resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 7, nowMs: NaN }), RangeError);
    assert.throws(() => resolveQuickStartAsOfDate({ currentInput: '  ', asOfDaysAgo: 7, nowMs: Infinity }), RangeError);
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '2026-12-15', asOfDaysAgo: 7, nowMs: NaN }), '2026-12-15');
  });

  test('自动结果与 dateInputDaysAgo 恒等且为合法 YYYY-MM-DD', () => {
    for (const [now, days] of [[NOW, 7], [Date.UTC(2024, 2, 1, 0, 0), 1], [Date.UTC(2026, 0, 1, 0, 0), 1]] as const) {
      const result = resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: days, nowMs: now });
      assert.equal(result, dateInputDaysAgo(now, days));
      assert.match(result, /^\d{4}-\d{2}-\d{2}$/);
    }
    assert.equal(resolveQuickStartAsOfDate({ currentInput: '', asOfDaysAgo: 7, nowMs: Date.UTC(2026, 11, 20, 0, 0) }), '2026-12-13');
  });
});
