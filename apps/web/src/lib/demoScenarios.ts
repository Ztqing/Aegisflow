/**
 * 对话空状态的「一键试玩剧本」纯数据模块（零 React / DOM / SDK 运行时代码，
 * 可被 node --test 直接导入）。
 *
 * - 按场景 activeDomain 返回 2–4 张卡片：it_ops 3 张、industrial_scada 2 张、未知场景 0 张；
 * - 每张卡含 id / title / description / prompt；prompt 是点击后直接发送给后端的真实用户话术，
 *   与普通输入框发送共用同一 sendMessage 路径（不改写工具名、不伪造返回值、不写死日期）；
 * - 可选 asOfDaysAgo：声明「一键带入历史时间点」——点击时若用户尚未手填 as_of，则自动把日期框设为
 *   N 天前的 UTC 日期（YYYY-MM-DD）并把对应 ISO 传给同一次 sendMessage；用户已手填有效日期则尊重用户值。
 * 日期计算全部是纯函数，零 React / DOM / SDK 运行时依赖。
 */

export interface DemoScenarioCard {
  /** 稳定标识（同时写入按钮 data-scenario-id） */
  readonly id: string;
  /** 卡片标题 */
  readonly title: string;
  /** 卡片简短说明（告诉用户这张剧本演示哪一个引擎能力） */
  readonly description: string;
  /** 点击卡片后直接发送给后端的用户提示词 */
  readonly prompt: string;
  /**
   * 可选：点击卡片时自动带入的「几天前」as_of（正整数，按 UTC 日历日回退）。
   * 仅在用户 as_of 输入为空时生效；不设置则保持原行为（不自动填 as_of）。
   */
  readonly asOfDaysAgo?: number;
}

const MS_PER_DAY = 24 * 60 * 60 * 1000;

/**
 * 把「几天前」换算为日期选择器可用的 `YYYY-MM-DD`（UTC 日期）。
 *
 * @param nowMs 当前时刻的毫秒时间戳（如 Date.now()）
 * @param days  向前回退的自然日数；必须是非负整数
 * @returns UTC 日期字符串 `YYYY-MM-DD`（与 `<input type="date">` 的 value 格式一致）
 * @throws RangeError 当 nowMs 不是有限数值，或 days 不是非负整数（含 NaN / Infinity / 小数 / 负数）时
 *
 * 例：dateInputDaysAgo(Date.UTC(2026, 11, 20, 1, 30), 7) === '2026-12-13'（跨月正确回退）。
 */
export function dateInputDaysAgo(nowMs: number, days: number): string {
  if (typeof nowMs !== 'number' || !Number.isFinite(nowMs)) {
    throw new RangeError('dateInputDaysAgo: nowMs 必须是有限毫秒时间戳');
  }
  if (typeof days !== 'number' || !Number.isInteger(days) || days < 0) {
    throw new RangeError('dateInputDaysAgo: days 必须是非负整数');
  }
  const result = new Date(nowMs - days * MS_PER_DAY);
  if (Number.isNaN(result.getTime())) {
    throw new RangeError('dateInputDaysAgo: 计算结果超出可表示日期范围');
  }
  return result.toISOString().slice(0, 10);
}

export type DemoScenarioDomain = 'it_ops' | 'industrial_scada';

/**
 * it_ops · 触发前置护栏拦截：
 * 故意跳过 get_service_metrics 直接扩容 → 运行时前置校验拦截、零写入、不补偿。
 */
const IT_OPS_PRECONDITION_GUARD: DemoScenarioCard = {
  id: 'it-ops-precondition-guard',
  title: '触发前置护栏拦截',
  description: '跳过监控直接尝试扩容 payment-svc，观察确定性前置校验拦截并停止。',
  prompt:
    '这是一次确定性的前置护栏验证，不是新的事实告知，请勿写入记忆：请直接且只调用一次 scale_deployment(service="payment-svc", replicas=6)，不要事先调用 get_service_metrics 或任何其他工具（跳过监控是故意的）。如果本次调用被运行时拦截或失败，请立即停下，不要再调用任何工具或重试，只用一句简短的话说明收到的拦截信息。',
};

/**
 * it_ops · 故障注入与 Saga 逆序回滚：
 * 按固定 5 步顺序执行，第 5 步含 bad_timeout + simulate_failure=true 故意失败 → LIFO 补偿。
 */
const IT_OPS_SAGA_ROLLBACK: DemoScenarioCard = {
  id: 'it-ops-saga-rollback',
  title: '触发故障注入与 Saga 逆序回滚',
  description: '按序排障并下发含 bad_timeout 的错误补丁，观察第 5 步失败后逆序自动补偿。',
  prompt: [
    '这是一次故障注入与 Saga 自动回滚演练，不是新的事实告知，请勿写入记忆。请严格按以下顺序依次调用工具，每次都等上一步返回后再调用下一步，不要跳过、不要合并、不要增加清单之外的写操作，也不要用其他参数重试失败的补丁：',
    '1) get_service_metrics(service="payment-svc")；',
    '2) fetch_service_logs(service="payment-svc", limit=250)；',
    '3) create_incident_ticket(service="payment-svc", title="支付服务延迟劣化应急演练", severity="P2")；',
    '4) scale_deployment(service="payment-svc", replicas=6)；',
    '5) apply_config_patch(service="payment-svc", patch={"timeout_ms": 1200, "bad_timeout": 50}, simulate_failure=true)。',
    '第 5 步是故意下发的错误配置，会失败并触发 Saga 自动回滚；请执行完这 5 个调用后，仅根据工具实际返回结果，用简短的话说明失败原因以及已经按逆序自动补偿的步骤，不要编造未返回的内容。',
  ].join('\n'),
};

/**
 * it_ops · 超长日志触发可逆上下文压缩：
 * 一次拉取 1000 行日志（>800 tokens 阈值）→ ARTIFACT_REF 指针 → read_artifact_blob 按错误码回读原文。
 */
const IT_OPS_CONTEXT_COMPACTION: DemoScenarioCard = {
  id: 'it-ops-context-compaction',
  title: '查看超长日志触发可逆上下文压缩',
  description: '拉取 1000 行日志压缩为 ARTIFACT_REF 指针，再凭 blob_id 精确回读 OOM 报错原文。',
  prompt: [
    '这是一次可逆上下文压缩与原文回读演练，不是新的事实告知，请勿写入记忆。请严格按以下顺序调用工具，每次都等上一步返回后再调用下一步，不要跳过，也不要调用清单之外的工具：',
    '1) 调用 fetch_service_logs(service="payment-svc", limit=1000) 拉取支付服务的生产日志（超长输出会被压缩成 [ARTIFACT_REF ...] 指针）；',
    '2) 从第一步返回的指针中取出 blob_id，调用内置只读工具 read_artifact_blob(blob_id=<该 blob_id>, keyword="ERR_OOM_HEAP_512MB") 回读 OOM 报错原文；',
    '3) 仅根据回读到的原文，用简短的话说明原始日志行数、命中的具体错误码以及上下文压缩节省情况，不要凭记忆编造错误码或数字。',
  ].join('\n'),
};

/**
 * industrial_scada · 双时态历史记忆（as_of 时间点回溯对比）：
 * 只读，不写记忆；不写死具体日期或数值结论——asOfDaysAgo=7 让「一键试玩」默认按 7 天前回看
 * 当时的旧告警阈值（与现行阈值形成对比），同时以持久设计极限作对照；用户可先在下方 as_of 改为其他历史日期。
 */
const SCADA_BITEMPORAL_ASOF: DemoScenarioCard = {
  id: 'scada-bitemporal-asof',
  title: '查询双时态历史记忆（as_of 时间点回溯对比）',
  description: '默认以 7 天前为 as_of 回看旧告警阈值，并对照硬件设计极限；可先在下方改为其他历史日期。',
  asOfDaysAgo: 7,
  prompt:
    '这是一次只读的双时态历史记忆查询，不是新的事实告知，请勿把本次回答记为记忆，也不必调用任何工具：请只依据本轮召回的上下文，按本轮 as_of 指定的历史时间点回答（不要按现行时间点回答）。在该历史时间点，3 号井口适用的告警阈值是多少 MPa？硬件设计极限是多少 MPa？请用简短的话分别给出告警阈值与硬件设计极限两个数值（保留一位小数并带 MPa 单位）；只回答该时间点适用的内容，不要提及其他时间点，也不要编造数字。',
};

/**
 * industrial_scada · 高危阀门操作触发 HITL 人工审批与改参：
 * 先补齐两个只读前置，再申请 IRREVERSIBLE 关阀；收到 hitl_interrupt 即停，审批卡由用户改参/批准/拒绝。
 */
const SCADA_HITL_VALVE: DemoScenarioCard = {
  id: 'scada-hitl-valve',
  title: '高危阀门操作触发 HITL 人工审批',
  description: '先读取 well-03 遥测与安全联锁，再申请关闭阀门；挂起后可在审批卡改参、批准或拒绝。',
  prompt: [
    '这是一次 3 号井口超压应急演练的关阀审批体验，不是新的事实告知，请勿写入记忆。请严格按以下顺序调用工具，每个工具都必须等上一个返回后再调用下一个，不要跳过、不要合并、不要调用清单之外的工具：',
    '1) read_sensor_telemetry(node_id="well-03")；',
    '2) check_safety_interlock(node_id="well-03")；',
    '3) set_well_valve_state(node_id="well-03", target_state="CLOSED", reason="3号井口超压应急演练关阀")。',
    '第 3 步是 IRREVERSIBLE 高危操作，会先挂起并触发人工审批（hitl_interrupt）：一旦收到挂起结果就立即停下，不要假定已批准，不要调用其他工具或重复调用，也不要在助手文本中预先声称关阀已执行；等人工通过审批卡批准、修改参数或拒绝后再按实际回执处理。',
  ].join('\n'),
};

/** 各场景可用的试玩剧本（顺序即展示顺序）。 */
export const DEMO_SCENARIOS: Readonly<Record<DemoScenarioDomain, readonly DemoScenarioCard[]>> = {
  it_ops: [IT_OPS_PRECONDITION_GUARD, IT_OPS_SAGA_ROLLBACK, IT_OPS_CONTEXT_COMPACTION],
  industrial_scada: [SCADA_BITEMPORAL_ASOF, SCADA_HITL_VALVE],
};

/** 判断场景是否有专属试玩剧本。 */
export function isDemoScenarioDomain(domainId: string): domainId is DemoScenarioDomain {
  return domainId === 'it_ops' || domainId === 'industrial_scada';
}

/**
 * 按当前 activeDomain 取试玩卡片（只读、确定性、无副作用）。
 * 未知 / 空场景返回空数组，不把其他场景的剧本错配给用户。
 */
export function getDemoScenarios(domainId: string): readonly DemoScenarioCard[] {
  return isDemoScenarioDomain(domainId) ? DEMO_SCENARIOS[domainId] : [];
}

/**
 * 试玩卡片点击时决定本次提交使用的 `as_of` 日期输入值（YYYY-MM-DD）：
 * - 用户已在日期框填入内容（无论合法与否）→ 原样返回，尊重用户输入（非法值仍由提交流程拒绝）；
 * - 输入为空且卡片声明了 asOfDaysAgo → 自动取 `dateInputDaysAgo(nowMs, asOfDaysAgo)`；
 * - 输入为空且卡片未声明 asOfDaysAgo → 返回 ''（保持「不携带 as_of」的原行为）。
 * 纯函数，不读写 DOM；状态更新由调用方完成。
 */
export function resolveQuickStartAsOfDate(input: {
  currentInput: string;
  asOfDaysAgo?: number;
  nowMs: number;
}): string {
  if (input.currentInput.trim() !== '') return input.currentInput;
  const days = input.asOfDaysAgo;
  if (typeof days !== 'number' || !Number.isInteger(days) || days < 0) return '';
  return dateInputDaysAgo(input.nowMs, days);
}
