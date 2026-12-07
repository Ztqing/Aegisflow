/**
 * 移动端导航纯逻辑模块（零 React / DOM / SDK 运行时代码，可被 node --test 直接导入）。
 *
 * 职责：
 * 1) 定义 <1024px 的 5 个互斥全屏视图及与桌面 4 个工程 Tab 的映射；
 * 2) 定义底部导航 Badge 的语义：
 *    - HITL：store.pendingHitl 非空即有待审批（待办不会因「已读」消失，审批解决后自动消失）；
 *    - Saga 回滚：rollbackEvent 是一条「新事件」，用 (threadId, seq, receivedAt) 生成 identity；
 *      只有用户打开「轨迹」视图后才把当前 identity 记为已读 ack。新事件 identity 必不同 → 重新亮；
 *      rollbackEvent 被清空（切域 / resetThread / 新 tx 的 session_init）时旧 ack 同步清掉，不误亮。
 *    - ack 只存在于运行时内存（App 组件 state），不写 localStorage。
 */

export type MobileView = 'chat' | 'trace' | 'memory' | 'eval' | 'knowledge';

/** 桌面右侧工程面板的 Tab 键（与阶段一 TabKey 同集合）。 */
export type PanelTab = 'trace' | 'memory' | 'eval' | 'knowledge';

/** 移动端底部导航顺序：对话 → 轨迹 → 记忆 → 评测 → 知识库。 */
export const MOBILE_VIEWS: readonly MobileView[] = ['chat', 'trace', 'memory', 'eval', 'knowledge'];

/** 底部导航可见文字。 */
export const MOBILE_VIEW_LABELS: Readonly<Record<MobileView, string>> = {
  chat: '对话',
  trace: '轨迹',
  memory: '记忆',
  eval: '评测',
  knowledge: '知识库',
};

export function isMobileView(value: unknown): value is MobileView {
  return typeof value === 'string' && (MOBILE_VIEWS as readonly string[]).includes(value);
}

export function isPanelTab(value: unknown): value is PanelTab {
  return value === 'trace' || value === 'memory' || value === 'eval' || value === 'knowledge';
}

export function isPanelView(view: MobileView): view is PanelTab {
  return view !== 'chat';
}

/** 视图 → 桌面右侧面板键；chat 没有对应工程面板，返回 null。 */
export function panelForView(view: MobileView): PanelTab | null {
  return view === 'chat' ? null : view;
}

/** 生成回滚事件 identity 所需的最小结构（即 SDK 的 RollbackEventRecord 子集）。 */
export interface RollbackIdentitySource {
  seq: number;
  receivedAt: string;
  threadId: string | null;
}

/**
 * 回滚事件 identity：线程 + 事件序号 + 接收时间三者组合。
 * - seq 由 store 单调递增分配，同一线程内新回滚事件必得新 seq；
 * - receivedAt 防止不同线程/会话恰好出现相同 seq 时误判为同一事件；
 * - 同一事件对象/内容重复渲染时 identity 稳定不变。
 * 空事件或字段不完整返回 null。
 */
export function rollbackIdentity(event: RollbackIdentitySource | null | undefined): string | null {
  if (event === null || event === undefined) return null;
  if (typeof event.seq !== 'number' || typeof event.receivedAt !== 'string') return null;
  if (event.seq <= 0 || event.receivedAt === '') return null;
  return `${event.threadId ?? 'no-thread'}#${event.seq}#${event.receivedAt}`;
}

/** Saga 回滚提醒状态：ack = 已被用户打开「轨迹」确认过的回滚事件 identity；null 表示没有已读记录。 */
export interface RollbackNoticeState {
  readonly ack: string | null;
}

export const INITIAL_ROLLBACK_NOTICE: RollbackNoticeState = Object.freeze({ ack: null });

/**
 * 将 ack 与当前 rollbackEvent 对齐：
 * - 当前没有回滚事件（切域 / resetThread / 新 session_init 清空）→ 清旧 ack；
 * - 当前事件与 ack 不是同一 identity（新回滚事件到达）→ 旧 ack 失效，清为 null（新事件因此重新亮）；
 * - 当前事件正是已确认的那条 → 保留 ack（不重复亮）。
 */
export function reconcileRollbackNotice(
  state: RollbackNoticeState,
  event: RollbackIdentitySource | null | undefined,
): RollbackNoticeState {
  const id = rollbackIdentity(event);
  if (id === null || state.ack !== id) {
    return state.ack === null ? state : INITIAL_ROLLBACK_NOTICE;
  }
  return state;
}

/** 用户打开「轨迹」视图：仅确认当前这条回滚事件；没有回滚事件时为清空 ack。 */
export function acknowledgeRollbackNotice(
  state: RollbackNoticeState,
  event: RollbackIdentitySource | null | undefined,
): RollbackNoticeState {
  const id = rollbackIdentity(event);
  if (id === null) return state.ack === null ? state : INITIAL_ROLLBACK_NOTICE;
  if (state.ack === id) return state;
  return { ack: id };
}

/** 当前回滚事件是否尚未确认（决定「轨迹」底栏标记是否亮）。 */
export function isRollbackUnread(
  event: RollbackIdentitySource | null | undefined,
  state: RollbackNoticeState,
): boolean {
  const id = rollbackIdentity(event);
  return id !== null && state.ack !== id;
}

/** HITL 待审批标记：只要有 pendingHitl 就亮，不因切换视图或已读而消失。 */
export function hasPendingHitlBadge(pendingHitl: unknown): boolean {
  return pendingHitl !== null && pendingHitl !== undefined;
}

export interface MobileBadgeInput {
  pendingHitl: unknown;
  rollbackEvent: RollbackIdentitySource | null | undefined;
  rollbackNotice: RollbackNoticeState;
}

export interface MobileBadges {
  /** 「对话」图标上显示待审批红点 */
  hitl: boolean;
  /** 「轨迹」图标上显示新回滚红点 */
  rollback: boolean;
}

/** 汇总移动端底部导航的两类状态指示点。 */
export function computeMobileBadges(input: MobileBadgeInput): MobileBadges {
  return {
    hitl: hasPendingHitlBadge(input.pendingHitl),
    rollback: isRollbackUnread(input.rollbackEvent, input.rollbackNotice),
  };
}

/** 底部导航按钮的无障碍名称 / title：带状态时追加说明（可见文字仍由 MOBILE_VIEW_LABELS 提供）。 */
export function mobileNavLabel(view: MobileView, badges?: Partial<MobileBadges>): string {
  const base = MOBILE_VIEW_LABELS[view];
  if (view === 'chat' && badges?.hitl === true) return `${base}，有待审批`;
  if (view === 'trace' && badges?.rollback === true) return `${base}，有新的 Saga 回滚`;
  return base;
}
