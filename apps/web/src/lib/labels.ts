/** 中文标签与色调映射（纯展示层，不改变后端字段语义）。 */

export type Tone = 'slate' | 'sky' | 'emerald' | 'amber' | 'rose' | 'violet';

const DOMAIN_LABELS: Record<string, string> = {
  it_ops: 'IT 运维排障',
  industrial_scada: '矿场与石油监控',
};

export function domainLabel(domainId: string): string {
  return DOMAIN_LABELS[domainId] ?? domainId;
}

const NODE_LABELS: Record<string, string> = {
  context_loader: '加载上下文',
  agent_planner: '规划决策',
  tool_executor: '工具执行',
  saga_rollback_node: 'Saga 回滚',
  final_responder: '强制收敛',
  memory_writer: '记忆写入与收尾',
  runtime: '运行时',
};

export function nodeLabel(node: string): string {
  return NODE_LABELS[node] ?? node;
}

const TOOL_LABELS: Record<string, string> = {
  get_service_metrics: '查询服务指标',
  fetch_service_logs: '拉取服务日志',
  create_incident_ticket: '创建故障工单',
  cancel_incident_ticket: '撤销故障工单',
  scale_deployment: '调整副本数',
  apply_config_patch: '下发配置补丁',
  rollback_config_patch: '回滚配置补丁',
  read_artifact_blob: '回读压缩原文',
  read_sensor_telemetry: '读取井口遥测',
  check_safety_interlock: '检查安全联锁',
  log_inspection_event: '记录巡检事件',
  delete_inspection_event: '撤销巡检事件',
  set_well_valve_state: '调整井口阀门状态',
};

export function toolLabel(tool: string): string {
  return TOOL_LABELS[tool] ?? tool;
}

const RISK_LABELS: Record<string, string> = {
  READ: '只读',
  WRITE_REVERSIBLE: '可逆写',
  IRREVERSIBLE: '不可逆高危',
};

export function riskLabel(risk: string): string {
  return RISK_LABELS[risk] ?? risk;
}

export function riskTone(risk: string): Tone {
  switch (risk) {
    case 'READ':
      return 'sky';
    case 'WRITE_REVERSIBLE':
      return 'amber';
    case 'IRREVERSIBLE':
      return 'rose';
    default:
      return 'slate';
  }
}

const SAGA_STATUS_LABELS: Record<string, string> = {
  RUNNING: '执行中',
  COMMITTED: '已提交',
  COMPENSATING: '补偿中',
  ROLLED_BACK: '已回滚',
  FAILED: '回滚失败',
};

export function sagaStatusLabel(status: string): string {
  return SAGA_STATUS_LABELS[status] ?? status;
}

export function sagaStatusTone(status: string): Tone {
  switch (status) {
    case 'COMMITTED':
      return 'emerald';
    case 'ROLLED_BACK':
    case 'FAILED':
      return 'rose';
    case 'COMPENSATING':
      return 'amber';
    case 'RUNNING':
      return 'sky';
    default:
      return 'slate';
  }
}

const SAGA_STEP_LABELS: Record<string, string> = {
  EXECUTED: '已执行',
  COMPENSATED: '已补偿',
  COMPENSATE_FAILED: '补偿失败',
};

export function sagaStepLabel(status: string): string {
  return SAGA_STEP_LABELS[status] ?? status;
}

export function sagaStepTone(status: string): Tone {
  switch (status) {
    case 'COMPENSATED':
      return 'emerald';
    case 'COMPENSATE_FAILED':
      return 'rose';
    case 'EXECUTED':
      return 'slate';
    default:
      return 'slate';
  }
}

const RUN_STATUS_LABELS: Record<string, string> = {
  idle: '待命',
  streaming: '流式生成中',
  awaiting_hitl: '等待审批',
  completed: '已完成',
  failed: '失败',
  interrupted: '已中断',
};

export function runStatusLabel(status: string): string {
  return RUN_STATUS_LABELS[status] ?? status;
}

export function runStatusTone(status: string): Tone {
  switch (status) {
    case 'streaming':
      return 'sky';
    case 'awaiting_hitl':
      return 'amber';
    case 'completed':
      return 'emerald';
    case 'failed':
      return 'rose';
    case 'interrupted':
      return 'slate';
    case 'idle':
    default:
      return 'slate';
  }
}

const ERROR_HINTS: Record<string, string> = {
  THREAD_INTERRUPTED: '当前会话等待人工审批，请先处理审批卡；或当前事务已中断。',
  THREAD_NOT_INTERRUPTED: '当前没有待审批操作。',
  RATE_LIMIT_EXCEEDED: '请求过于频繁，请稍后重试。',
  EVAL_RUNNER_UNAVAILABLE: '评测尚未接入。',
  NETWORK_ERROR: '网络异常，请确认后端服务与代理。',
  STREAM_ENDED_WITHOUT_TERMINAL: '事件流提前结束，已尝试从轨迹同步。',
  HITL_PENDING: '当前会话有待审批的高危操作，请先完成审批。',
  STREAM_PROTOCOL_ERROR: '事件流返回了无法解析的数据。',
  INVALID_ARGUMENTS: '请求参数不合法，请检查输入。',
  THREAD_NOT_FOUND: '线程不存在或已失效。',
  CHECKPOINT_NOT_FOUND: '检查点不存在，无法基于它分叉。',
  EMBEDDING_ERROR: '向量化失败，请确认 Embedding 服务可用。',
  NO_ACTIVE_THREAD: '当前还没有可操作的会话线程。',
  INVALID_DOMAIN: '场景标识无效。',
};

export function errorHint(code: string): string | null {
  return ERROR_HINTS[code] ?? null;
}

const ACTION_LABELS: Record<string, string> = {
  loadDomains: '加载场景',
  sendMessage: '发送消息',
  submitHitlDecision: '提交人工审批',
  forkFromCheckpoint: '检查点 Fork',
  refreshTrace: '刷新轨迹',
  loadMemories: '加载记忆',
  fetchMemoryTimeline: '查询记忆版本链',
  uploadKnowledge: '上传知识库',
  loadEvalLatest: '加载评测历史',
  runEvaluation: '运行离线评测',
};

export function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? action;
}
