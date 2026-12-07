import { Suspense, lazy, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Activity, Gauge, History, MessageSquare, Plus, ShieldCheck, Upload } from 'lucide-react';
import { useStore } from 'zustand';
import { sortDomainsByPreference } from '@aegisflow/agent-sdk';
import { agentStore } from './agentStore';
import { ChatWorkspace } from './components/ChatWorkspace';
import { ErrorBanner } from './components/ErrorBanner';
import { PanelLoading } from './components/PanelLoading';
import { StatusBadge } from './components/StatusBadge';
import { ThemeControl } from './components/ThemeControl';
import { shortId } from './lib/format';
import { domainLabel, runStatusLabel, runStatusTone } from './lib/labels';
import {
  INITIAL_ROLLBACK_NOTICE,
  MOBILE_VIEWS,
  MOBILE_VIEW_LABELS,
  acknowledgeRollbackNotice,
  computeMobileBadges,
  mobileNavLabel,
  reconcileRollbackNotice,
} from './lib/mobileNav';
import type { MobileBadges, MobileView, PanelTab, RollbackNoticeState } from './lib/mobileNav';
import { useIsDesktop } from './lib/useIsDesktop';

type TabKey = 'trace' | 'memory' | 'eval' | 'knowledge';

const TABS: ReadonlyArray<{ key: TabKey; label: string; icon: typeof Activity }> = [
  { key: 'trace', label: '轨迹与回滚', icon: Activity },
  { key: 'memory', label: '双时态记忆', icon: History },
  { key: 'eval', label: '上下文与评测', icon: Gauge },
  { key: 'knowledge', label: '知识库上传', icon: Upload },
];

/** 移动端底部导航图标（5 个互斥全屏视图）。 */
const MOBILE_ICONS: Record<MobileView, typeof Activity> = {
  chat: MessageSquare,
  trace: Activity,
  memory: History,
  eval: Gauge,
  knowledge: Upload,
};

/**
 * 右侧 4 个工程面板全部改为按需懒加载（命名导出映射为 default）：
 * - 只有当前选中的面板组件才会被挂载，从而只触发对应动态 import；
 * - ContextEvalBoard 与图表组件（MetricChart）是引入 Recharts 的仅有两处，入口不再包含 Recharts。
 */
const TraceSagaPanel = lazy(() =>
  import('./components/TraceSagaPanel').then((m) => ({ default: m.TraceSagaPanel })),
);
const MemoryTimeline = lazy(() =>
  import('./components/MemoryTimeline').then((m) => ({ default: m.MemoryTimeline })),
);
const ContextEvalBoard = lazy(() =>
  import('./components/ContextEvalBoard').then((m) => ({ default: m.ContextEvalBoard })),
);
const KnowledgeUploadPanel = lazy(() =>
  import('./components/KnowledgeUploadPanel').then((m) => ({ default: m.KnowledgeUploadPanel })),
);

/** 当前选中的工程面板（调用方负责包 Suspense，未选中的面板不会挂载/加载）。 */
function PanelContent({ tab }: { tab: PanelTab }): ReactNode {
  switch (tab) {
    case 'trace':
      return <TraceSagaPanel />;
    case 'memory':
      return <MemoryTimeline />;
    case 'eval':
      return <ContextEvalBoard />;
    case 'knowledge':
      return <KnowledgeUploadPanel />;
    default:
      return null;
  }
}

interface DomainSelectProps {
  compact: boolean;
  activeDomain: string;
  domains: ReadonlyArray<{ domain_id: string; display_name?: string }>;
  disabled: boolean;
  loadingDomains: boolean;
  title: string;
  onChange: (next: string) => void;
}

/** 场景选择器：桌面保持原样式；移动端紧凑版共用同一个 data-testid / option value 与标签。 */
function DomainSelect({ compact, activeDomain, domains, disabled, loadingDomains, title, onChange }: DomainSelectProps) {
  return (
    <>
      <label className="sr-only" htmlFor="domain-select">
        场景切换
      </label>
      <select
        id="domain-select"
        aria-label="场景切换"
        data-testid="domain-select"
        value={activeDomain}
        disabled={disabled}
        title={title}
        onChange={(ev) => {
          const next = ev.target.value;
          if (next !== activeDomain) onChange(next);
        }}
        className={
          compact
            ? 'h-10 min-w-0 flex-1 rounded-xl border border-strong/70 bg-surface px-2 text-xs text-primary focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-50'
            : 'h-9 shrink-0 rounded-xl border border-strong/70 bg-surface px-2.5 text-xs text-primary focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-50 sm:text-sm'
        }
      >
        {domains.length === 0 && (
          <option value={activeDomain}>
            {loadingDomains ? '加载场景中…' : domainLabel(activeDomain)}
          </option>
        )}
        {domains.map((d) => (
          <option key={d.domain_id} value={d.domain_id}>
            {d.display_name || domainLabel(d.domain_id)}
          </option>
        ))}
      </select>
    </>
  );
}

interface NewSessionButtonProps {
  compact: boolean;
  isStreaming: boolean;
  onReset: () => void;
}

/** 新建会话按钮：桌面为图标 + 文字；移动端仅图标（aria-label / title 保留语义）。 */
function NewSessionButton({ compact, isStreaming, onReset }: NewSessionButtonProps) {
  const title = isStreaming ? '流式生成中，无法新建会话' : '新建会话（清空当前线程状态）';
  return (
    <button
      type="button"
      data-testid="new-session"
      onClick={onReset}
      disabled={isStreaming}
      title={title}
      aria-label={compact ? '新建会话' : undefined}
      className={
        compact
          ? 'inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-subtle bg-surface text-primary transition hover:border-accent/50 hover:text-accent-text disabled:cursor-not-allowed disabled:opacity-40'
          : 'inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl border border-subtle bg-surface px-2.5 text-xs font-medium text-primary transition hover:border-accent/50 hover:text-accent-text disabled:cursor-not-allowed disabled:opacity-40 sm:text-sm'
      }
    >
      <Plus className="h-4 w-4" aria-hidden="true" />
      {compact ? null : '新建会话'}
    </button>
  );
}

interface RetryDomainsButtonProps {
  isLoading: boolean;
  onRetry: () => Promise<void>;
}

/** 场景加载失败后的重试按钮（桌面在顶栏；移动端放在内容区顶部，顶栏只保留四组元素）。 */
function RetryDomainsButton({ isLoading, onRetry }: RetryDomainsButtonProps) {
  return (
    <button
      type="button"
      data-testid="retry-domains-button"
      onClick={() => void onRetry()}
      disabled={isLoading}
      className="shrink-0 rounded-lg border border-tone-warning-border/60 bg-tone-warning-bg px-2.5 py-1.5 text-xs text-tone-warning-text transition hover:border-tone-warning-solid/60 disabled:opacity-40"
    >
      {isLoading ? '加载中…' : '重试加载场景'}
    </button>
  );
}

interface MobileNavProps {
  view: MobileView;
  badges: MobileBadges;
  onSelect: (view: MobileView) => void;
}

/**
 * <1024px 底部固定导航：5 个互斥全屏视图（对话 / 轨迹 / 记忆 / 评测 / 知识库）。
 * - 每个条目原生 button，可见文字 + aria-label，当前项 aria-current="page" 且 aria-pressed；
 * - 图标上的状态指示点：对话 ← 待审批 HITL（待办，不因已读消失）；轨迹 ← 新的 Saga 回滚（打开轨迹后消除）；
 * - 底部安全区 pb-[env(safe-area-inset-bottom)]；z-40 低于主题弹层 / 模态框；>=1024px 隐藏。
 */
function MobileNav({ view, badges, onSelect }: MobileNavProps) {
  return (
    <nav
      aria-label="移动端视图切换"
      data-testid="mobile-nav"
      className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 items-stretch border-t border-subtle bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
    >
      {MOBILE_VIEWS.map((item) => {
        const Icon = MOBILE_ICONS[item];
        const active = view === item;
        const showHitl = item === 'chat' && badges.hitl;
        const showRollback = item === 'trace' && badges.rollback;
        const label = mobileNavLabel(item, badges);
        return (
          <button
            key={item}
            type="button"
            data-testid={`mobile-nav-${item}`}
            aria-label={label}
            aria-current={active ? 'page' : undefined}
            aria-pressed={active}
            title={label}
            onClick={() => onSelect(item)}
            className={`relative flex min-h-[56px] w-full min-w-0 flex-col items-center justify-center gap-0.5 px-1 py-1.5 text-[11px] font-medium leading-4 transition ${
              active
                ? 'bg-accent-soft text-accent-text'
                : 'text-muted hover:bg-elevated hover:text-primary'
            }`}
          >
            <span className="relative inline-flex">
              <Icon className="h-5 w-5" aria-hidden="true" />
              {showHitl && (
                <span
                  data-testid="mobile-badge-hitl"
                  aria-hidden="true"
                  className="absolute -right-1.5 -top-1 h-2.5 w-2.5 rounded-full border-2 border-surface bg-tone-danger-solid"
                />
              )}
              {showRollback && (
                <span
                  data-testid="mobile-badge-rollback"
                  aria-hidden="true"
                  className="absolute -right-1.5 -top-1 h-2.5 w-2.5 rounded-full border-2 border-surface bg-tone-danger-solid"
                />
              )}
            </span>
            <span className="max-w-full truncate">{MOBILE_VIEW_LABELS[item]}</span>
          </button>
        );
      })}
    </nav>
  );
}

/**
 * AegisFlow 工作台总装（第二阶段）：
 * - 根容器 h-[100dvh]（移动端动态视口高度，避免地址栏遮挡）；
 * - >=1024px：桌面双栏（左 60% ChatWorkspace / 右 40% 工程面板），顶栏保留原全部元素与 4 个工程 Tab；
 * - <1024px：紧凑顶栏（品牌图标/简称 + 场景选择 + 新建会话图标 + 主题按钮）+ 底部固定 5 视图导航，
 *   同一时刻只挂载一个全屏视图；
 * - 四个工程面板 React.lazy + Suspense（轻量骨架 PanelLoading），按选中按需加载。
 */
export function App() {
  const activeDomain = useStore(agentStore, (s) => s.activeDomain);
  const domains = useStore(agentStore, (s) => s.domains);
  const isLoadingDomains = useStore(agentStore, (s) => s.isLoadingDomains);
  const isStreaming = useStore(agentStore, (s) => s.isStreaming);
  const runStatus = useStore(agentStore, (s) => s.runStatus);
  const threadId = useStore(agentStore, (s) => s.threadId);
  const error = useStore(agentStore, (s) => s.error);
  const pendingHitl = useStore(agentStore, (s) => s.pendingHitl);
  const rollbackEvent = useStore(agentStore, (s) => s.rollbackEvent);
  const loadDomains = useStore(agentStore, (s) => s.loadDomains);
  const setActiveDomain = useStore(agentStore, (s) => s.setActiveDomain);
  const resetThread = useStore(agentStore, (s) => s.resetThread);
  const clearError = useStore(agentStore, (s) => s.clearError);

  const [activeTab, setActiveTab] = useState<TabKey>('trace');
  const [mobileView, setMobileView] = useState<MobileView>('chat');
  const [rollbackNotice, setRollbackNotice] = useState<RollbackNoticeState>(INITIAL_ROLLBACK_NOTICE);
  const isDesktop = useIsDesktop();

  const badges = computeMobileBadges({ pendingHitl, rollbackEvent, rollbackNotice });

  // Saga 回滚提醒的 ack 对齐：事件被清空（切域 / resetThread / 新 tx 的 session_init）或出现新 identity 时清旧 ack
  useEffect(() => {
    setRollbackNotice((prev) => reconcileRollbackNotice(prev, rollbackEvent));
  }, [rollbackEvent]);

  // 首屏：加载场景（内部会触发 loadMemories，必需）。评测历史改为进入「评测」视图时按需拉取：
  // 桌面在首次切到 eval Tab、移动在首次打开评测视图时请求（不预加载 ContextEvalBoard / Recharts）。
  useEffect(() => {
    const s = agentStore.getState();
    void s.loadDomains();
  }, []);

  const loadedEvalRef = useRef(false);
  const ensureEvalHistory = (): void => {
    if (loadedEvalRef.current) return;
    loadedEvalRef.current = true;
    void agentStore.getState().loadEvalLatest();
  };

  const sortedDomains = sortDomainsByPreference(domains);
  const showDomainRetry = domains.length === 0 && error !== null;

  const handleDomainChange = (next: string): void => {
    void setActiveDomain(next);
  };

  const openDesktopTab = (tab: TabKey): void => {
    setActiveTab(tab);
    // 打开「轨迹与回滚」视为已读当前这条回滚事件（仅影响移动端底栏提醒；轨迹面板内的回滚展示保持不变）
    if (tab === 'trace') {
      setRollbackNotice((prev) => acknowledgeRollbackNotice(prev, agentStore.getState().rollbackEvent));
    }
    if (tab === 'eval') ensureEvalHistory();
  };

  const openMobileView = (view: MobileView): void => {
    setMobileView(view);
    if (view === 'trace') {
      setRollbackNotice((prev) => acknowledgeRollbackNotice(prev, agentStore.getState().rollbackEvent));
    }
    if (view === 'eval') ensureEvalHistory();
  };

  return (
    <div className="flex h-[100dvh] flex-col overflow-hidden bg-canvas text-primary">
      {isDesktop ? (
        <>
          {/* ================= 桌面端顶部导航栏（>=1024px，保持原有布局） ================= */}
          <header className="flex h-14 shrink-0 items-center gap-2 overflow-x-auto whitespace-nowrap border-b border-subtle bg-canvas px-3 sm:gap-3 sm:px-4">
            <div className="flex shrink-0 items-center gap-2 text-primary">
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-accent-soft text-accent-text">
                <ShieldCheck className="h-5 w-5" aria-hidden="true" />
              </span>
              <span className="text-sm font-semibold tracking-wide sm:text-base">
                AegisFlow 控制台
              </span>
            </div>

            <div className="mx-1 h-6 w-px shrink-0 bg-subtle" aria-hidden="true" />

            <DomainSelect
              compact={false}
              activeDomain={activeDomain}
              domains={sortedDomains}
              disabled={isLoadingDomains || isStreaming || domains.length === 0}
              loadingDomains={isLoadingDomains}
              title={isStreaming ? '流式生成中，暂不能切换场景' : '切换行业场景'}
              onChange={handleDomainChange}
            />

            {showDomainRetry && (
              <RetryDomainsButton isLoading={isLoadingDomains} onRetry={loadDomains} />
            )}

            <NewSessionButton compact={false} isStreaming={isStreaming} onReset={() => resetThread()} />

            <StatusBadge tone={runStatusTone(runStatus)} className="shrink-0">
              {isLoadingDomains ? '加载中…' : runStatusLabel(runStatus)}
            </StatusBadge>

            <code
              className="hidden shrink-0 rounded bg-elevated px-1.5 py-0.5 font-mono text-[11px] text-secondary md:inline"
              title={threadId ?? '尚未创建线程'}
            >
              {threadId !== null ? shortId(threadId, 12) : '未创建会话'}
            </code>

            {/* 4 个右侧视图切换 Tab（仅桌面） */}
            <div
              role="tablist"
              aria-label="右侧视图切换"
              className="ml-auto flex shrink-0 items-center gap-1 rounded-xl border border-subtle bg-surface p-1"
            >
              {TABS.map((tab) => {
                const Icon = tab.icon;
                const selected = activeTab === tab.key;
                return (
                  <button
                    key={tab.key}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    data-testid={`tab-${tab.key}`}
                    onClick={() => openDesktopTab(tab.key)}
                    className={`inline-flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] font-medium transition sm:px-2.5 sm:text-xs ${
                      selected
                        ? 'bg-elevated text-accent-text shadow-sm'
                        : 'text-muted hover:bg-elevated hover:text-primary'
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                    {tab.label}
                  </button>
                );
              })}
            </div>

            {/* 主题切换控件：Light / Dark / System + 3 套 Accent 色点 */}
            <ThemeControl />
          </header>

          {/* ================= 桌面主区：全局错误横幅 + 左右 60/40 分栏 ================= */}
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-canvas">
            {error !== null && (
              <div className="shrink-0 px-4 pt-3">
                <ErrorBanner error={error} onClose={clearError} />
              </div>
            )}

            <main className="flex min-h-0 flex-1 flex-col overflow-hidden lg:flex-row">
              {/* 左侧主区：60% */}
              <div className="flex min-h-0 w-full min-w-0 flex-1 flex-col border-b border-subtle lg:h-full lg:w-[60%] lg:flex-none lg:border-b-0 lg:border-r">
                <ChatWorkspace />
              </div>

              {/* 右侧工程面板：40%，按当前 Tab 懒加载 */}
              <aside className="scrollbar-thin min-h-0 w-full min-w-0 overflow-y-auto p-4 lg:h-full lg:w-[40%] lg:flex-none">
                <Suspense fallback={<PanelLoading />}>
                  <PanelContent tab={activeTab} />
                </Suspense>
              </aside>
            </main>
          </div>
        </>
      ) : (
        <>
          {/* ================= 移动端紧凑顶栏（<1024px）：仅 品牌 + 场景 + 新建 + 主题 四组 ================= */}
          <header className="flex h-14 shrink-0 items-center gap-2 overflow-hidden whitespace-nowrap border-b border-subtle bg-canvas px-3">
            <div className="flex shrink-0 items-center gap-2 text-primary" title="AegisFlow 控制台">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-accent-soft text-accent-text">
                <ShieldCheck className="h-5 w-5" aria-hidden="true" />
              </span>
              <span className="hidden text-sm font-semibold tracking-wide min-[360px]:inline">
                AegisFlow
              </span>
            </div>

            <DomainSelect
              compact
              activeDomain={activeDomain}
              domains={sortedDomains}
              disabled={isLoadingDomains || isStreaming || domains.length === 0}
              loadingDomains={isLoadingDomains}
              title={isStreaming ? '流式生成中，暂不能切换场景' : '切换行业场景'}
              onChange={handleDomainChange}
            />

            <NewSessionButton compact isStreaming={isStreaming} onReset={() => resetThread()} />

            {/* 移动端主题按钮：点击打开小弹层（与桌面同一 store；弹层内才是 theme-mode-* / theme-accent-* 节点） */}
            <ThemeControl />
          </header>

          {/* ================= 移动主区：单视图全屏 + 底部固定导航留白（导航 1px 顶边框 + 56px 按钮 + 安全区） ================= */}
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-canvas">
            {showDomainRetry && (
              <div className="shrink-0 px-4 pt-3">
                <RetryDomainsButton isLoading={isLoadingDomains} onRetry={loadDomains} />
              </div>
            )}
            {error !== null && (
              <div className="shrink-0 px-4 pt-3">
                <ErrorBanner error={error} onClose={clearError} />
              </div>
            )}

            <main className="flex min-h-0 flex-1 flex-col overflow-hidden pb-[calc(57px_+_env(safe-area-inset-bottom))]">
              {mobileView === 'chat' ? (
                <div
                  data-testid="mobile-view-chat"
                  className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
                >
                  <ChatWorkspace />
                </div>
              ) : (
                <div
                  data-testid={`mobile-view-${mobileView}`}
                  className="scrollbar-thin min-h-0 w-full min-w-0 flex-1 overflow-y-auto p-4"
                >
                  <Suspense fallback={<PanelLoading />}>
                    <PanelContent tab={mobileView} />
                  </Suspense>
                </div>
              )}
            </main>
          </div>

          <MobileNav view={mobileView} badges={badges} onSelect={openMobileView} />
        </>
      )}
    </div>
  );
}

export default App;
