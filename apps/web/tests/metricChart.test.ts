import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { parseChartPayload } from '../src/lib/metricChart.ts';

type Payload = Parameters<typeof parseChartPayload>[0];
const parse = (payload: unknown) => parseChartPayload(payload as Payload);

const EMPTY = { xKey: 'ts', series: [], yKeys: [], units: {}, highlight: {}, thresholds: {} };

describe('parseChartPayload：正常载荷规整', () => {
  test('完整 metric_chart 载荷：xKey/series/yKeys/units/highlight/thresholds 全部保留', () => {
    const payload = {
      x_key: 'ts',
      series: [
        { ts: '2026-12-20T01:00:00.000Z', pressure_mpa: 12.4, temperature_c: 63.5, gas_ch4_pct: null },
        { ts: '2026-12-20T01:01:00.000Z', pressure_mpa: 13.2, temperature_c: 64.1, gas_ch4_pct: 0.42 },
      ],
      y_keys: ['pressure_mpa', 'temperature_c', 'gas_ch4_pct'],
      units: { pressure_mpa: 'MPa', temperature_c: '℃', gas_ch4_pct: '%' },
      highlight: { pressure_mpa: 13.2, temperature_c: 64.1 },
      thresholds: {
        pressure_mpa: [
          { value: 9.5, label: '告警阈值', color: 'amber' },
          { value: 12.0, label: '设计极限', color: 'red' },
        ],
      },
    };
    const parsed = parse(payload);
    assert.equal(parsed.xKey, 'ts');
    assert.deepEqual(parsed.series, payload.series);
    assert.deepEqual(parsed.yKeys, payload.y_keys);
    assert.deepEqual(parsed.units, payload.units);
    assert.deepEqual(parsed.highlight, payload.highlight);
    assert.deepEqual(parsed.thresholds, {
      pressure_mpa: [
        { value: 9.5, label: '告警阈值', color: 'amber' },
        { value: 12.0, label: '设计极限', color: 'red' },
      ],
    });
    assert.equal('temperature_c' in parsed.thresholds, false);
  });

  test('x_key 非空字符串原样作为 xKey；series 的键顺序与值类型（string/number/null）保留', () => {
    const parsed = parse({
      x_key: 'time_local',
      series: [{ b: 'text', a: 0, c: null, negative: -3.5 }],
    });
    assert.equal(parsed.xKey, 'time_local');
    assert.deepEqual(parsed.series, [{ b: 'text', a: 0, c: null, negative: -3.5 }]);
    assert.equal(Object.keys(parsed.series[0] ?? {})[0], 'b');
  });
});

describe('parseChartPayload：默认值与缺失字段', () => {
  test('空对象 → 全默认（xKey=ts，其余空）', () => {
    assert.deepEqual(parse({}), EMPTY);
  });

  test('x_key 缺失 / 空串 / 非字符串 → 默认 ts', () => {
    for (const bad of [undefined, null, '', 123, false, {}, [], 'ts']) {
      const parsed = parse({ x_key: bad });
      assert.equal(parsed.xKey, 'ts', JSON.stringify(bad));
    }
  });

  test('series 非数组或缺失 → []；y_keys/units/highlight/thresholds 类型错误时安全降级为 {} 或 []', () => {
    const cases = [
      { series: 'not-array', y_keys: {}, units: [], highlight: 'x', thresholds: null },
      { series: null, y_keys: 3, units: 'MPa', highlight: [], thresholds: 0 },
      { series: {}, y_keys: true, units: {}, highlight: false, thresholds: [] },
    ];
    for (const c of cases) {
      assert.deepEqual(parse(c), EMPTY, JSON.stringify(c));
    }
  });

  test('所有字段均为 undefined 或 payload 为 null 原型对象：不抛错，返回默认结构', () => {
    assert.deepEqual(parse({ x_key: undefined, series: undefined, y_keys: undefined, units: undefined, highlight: undefined, thresholds: undefined }), EMPTY);
    const nullProto = Object.create(null) as Record<string, unknown>;
    assert.deepEqual(parse(nullProto), EMPTY);
  });
});

describe('parseChartPayload：series 过滤非法样本与非数据值', () => {
  test('仅保留 string / number / null 值；boolean、对象、数组、嵌套对象、undefined 被丢弃', () => {
    const parsed = parse({
      series: [
        { ts: 't1', n: 1.5, s: 'ok', nil: null, flag: true, off: false, obj: { a: 1 }, arr: [1, 2], undef: undefined },
      ],
    });
    assert.deepEqual(parsed.series, [{ ts: 't1', n: 1.5, s: 'ok', nil: null }]);
  });

  test('非 plain object 的样本（null/数字/字符串/布尔/数组/函数）整条跳过', () => {
    const parsed = parse({
      series: [null, 1, 'text', true, [1, 2, 3], () => 1, { ok: 1 }, 0, ''],
    });
    assert.deepEqual(parsed.series, [{ ok: 1 }]);
  });

  test('空对象样本保留为空对象 {}；空数组 series → []', () => {
    assert.deepEqual(parse({ series: [{}] }).series, [{}]);
    assert.deepEqual(parse({ series: [] }).series, []);
  });

  test('异常值不炸：函数、Symbol、BigInt 值被忽略，正常数值保留', () => {
    const sample: Record<string, unknown> = { ts: 't', fn: () => 1, bi: 10n };
    sample['sym'] = Symbol('s');
    sample['good'] = 7;
    const parsed = parse({ series: [sample] });
    assert.deepEqual(parsed.series, [{ ts: 't', good: 7 }]);
  });
});

describe('parseChartPayload：y_keys / units / highlight 过滤规则', () => {
  test('y_keys 只保留 string，保持顺序、允许重复与空串；数字/null/对象被丢弃', () => {
    const parsed = parse({ y_keys: ['a', 1, null, 'b', { x: 1 }, true, ['c'], 'a', ''] });
    assert.deepEqual(parsed.yKeys, ['a', 'b', 'a', '']);
  });

  test('y_keys 中 undefined / false 等非字符串丢弃', () => {
    assert.deepEqual(parse({ y_keys: [undefined, false, 'ok', NaN] }).yKeys, ['ok']);
  });

  test('units 只保留 string 值；数字/null/对象等被丢弃', () => {
    const parsed = parse({ units: { pressure: 'MPa', temperature: '℃', badNum: 3, badNull: null, badObj: { v: 'x' }, badBool: true } });
    assert.deepEqual(parsed.units, { pressure: 'MPa', temperature: '℃' });
  });

  test('highlight 只保留 number 值（含 0 与负数）；数字字符串、null、布尔被丢弃', () => {
    const parsed = parse({ highlight: { a: 14.2, zero: 0, negative: -1.5, str: '14.2', nil: null, bool: true } });
    assert.deepEqual(parsed.highlight, { a: 14.2, zero: 0, negative: -1.5 });
  });
});

describe('parseChartPayload：thresholds 三级校验', () => {
  test('合法阈值对象只保留 value/label/color 三字段，忽略额外字段', () => {
    const parsed = parse({
      thresholds: {
        pressure_mpa: [
          { value: 9.5, label: '告警阈值', color: 'amber', extra: 'drop', severity: 3 },
          { value: 12, label: '设计极限', color: 'red' },
        ],
      },
    });
    assert.deepEqual(parsed.thresholds, {
      pressure_mpa: [
        { value: 9.5, label: '告警阈值', color: 'amber' },
        { value: 12, label: '设计极限', color: 'red' },
      ],
    });
    assert.deepEqual(Object.keys(parsed.thresholds.pressure_mpa?.[0] ?? {}), ['value', 'label', 'color']);
  });

  test('非法阈值项被跳过：非对象 / value 非 number / label 非 string / color 非 string / 缺字段', () => {
    const parsed = parse({
      thresholds: {
        p: [
          null, undefined, 'x', 3, [1],
          { value: '9.5', label: 'a', color: 'amber' },
          { value: null, label: 'a', color: 'amber' },
          { value: 9.5, label: 123, color: 'amber' },
          { value: 9.5, label: null, color: 'amber' },
          { value: 9.5, label: 'a', color: 42 },
          { value: 9.5, label: 'a' },
          { value: 9.5 },
          { label: 'a', color: 'amber' },
          { value: 9.5, label: '保留', color: 'amber' },
        ],
      },
    });
    assert.deepEqual(parsed.thresholds, { p: [{ value: 9.5, label: '保留', color: 'amber' }] });
  });

  test('阈值的 value 边界：0、负数、0.x 均有效；label/color 空串仍是 string 予以保留', () => {
    const parsed = parse({
      thresholds: {
        p: [
          { value: 0, label: 'zero', color: '' },
          { value: -2.5, label: '', color: 'amber' },
          { value: 0.1, label: 'low', color: 'red' },
        ],
      },
    });
    assert.deepEqual(parsed.thresholds.p, [
      { value: 0, label: 'zero', color: '' },
      { value: -2.5, label: '', color: 'amber' },
      { value: 0.1, label: 'low', color: 'red' },
    ]);
  });

  test('阈值的 key 值为非数组 → 整个 key 被省略', () => {
    const parsed = parse({
      thresholds: {
        p: { value: 9.5, label: 'x', color: 'amber' },
        q: 'not-array',
        r: null,
        s: 123,
        t: [{ value: 1, label: 'ok', color: 'red' }],
      },
    });
    assert.deepEqual(Object.keys(parsed.thresholds), ['t']);
    assert.deepEqual(parsed.thresholds.t, [{ value: 1, label: 'ok', color: 'red' }]);
  });

  test('阈值的数组全部非法时保留空数组；多个指标的阈值互不串扰', () => {
    const parsed = parse({
      thresholds: {
        empty: [null, {}, 'bad'],
        pressure: [{ value: 9.5, label: '告警', color: 'amber' }],
        temperature: [{ value: 80, label: '上限', color: 'red' }],
      },
    });
    assert.deepEqual(parsed.thresholds, {
      empty: [],
      pressure: [{ value: 9.5, label: '告警', color: 'amber' }],
      temperature: [{ value: 80, label: '上限', color: 'red' }],
    });
  });
});

describe('parseChartPayload：健壮性与纯函数特性', () => {
  test('结果为新对象：修改输出不影响输入，修改输入也不影响已输出结果', () => {
    const input = {
      series: [{ ts: 't', pressure: 1 }],
      y_keys: ['pressure'],
      units: { pressure: 'MPa' },
      highlight: { pressure: 1 },
      thresholds: { pressure: [{ value: 5, label: 'limit', color: 'red' }] },
    };
    const out1 = parse(input);
    out1.yKeys.push('injected');
    out1.series[0]!.pressure = 99;
    out1.units.pressure = 'kPa';
    out1.highlight.pressure = 99;
    out1.thresholds.pressure!.push({ value: 0, label: 'x', color: 'y' });
    assert.deepEqual(input.y_keys, ['pressure']);
    assert.deepEqual(input.series, [{ ts: 't', pressure: 1 }]);
    assert.deepEqual(input.thresholds.pressure, [{ value: 5, label: 'limit', color: 'red' }]);
    assert.deepEqual(parse(input), {
      xKey: 'ts',
      series: [{ ts: 't', pressure: 1 }],
      yKeys: ['pressure'],
      units: { pressure: 'MPa' },
      highlight: { pressure: 1 },
      thresholds: { pressure: [{ value: 5, label: 'limit', color: 'red' }] },
    });
  });

  test('确定性：同一输入重复解析深度相等，返回六个契约字段', () => {
    const input = { x_key: 'ts', series: [{ ts: 't', v: 1 }], y_keys: ['v'], units: { v: 'ms' }, highlight: { v: 1 }, thresholds: {} };
    const a = parse(input);
    const b = parse(input);
    assert.deepEqual(a, b);
    assert.deepEqual(Object.keys(a).sort(), ['highlight', 'series', 'thresholds', 'units', 'xKey', 'yKeys']);
  });

  test('无关扩展字段被忽略，不泄漏到输出', () => {
    const parsed = parse({ x_key: 'ts', series: [{ ts: 't', v: 1, name: 'extra sample field' }], y_keys: ['v'], title: 'ignored', block_type: 'metric_chart' });
    assert.deepEqual(Object.keys(parsed).sort(), ['highlight', 'series', 'thresholds', 'units', 'xKey', 'yKeys']);
    assert.deepEqual(parsed.series, [{ ts: 't', v: 1, name: 'extra sample field' }]);
  });
});
