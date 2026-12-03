import { useEffect, useState } from 'react';
import { Activity, Gauge, History, Plus, ShieldCheck, Upload } from 'lucide-react';
import { useStore } from 'zustand';
import { sortDomainsByPreference } from '@aegisflow/agent-sdk';
import { agentStore } from './agentStore';
import { ChatWorkspace } from './components/ChatWorkspace';
import { ContextEvalBoard } from './components/ContextEvalBoard';
import { ErrorBanner } from './components/ErrorBanner';
import { KnowledgeUploadPanel } from './components/KnowledgeUploadPanel';
import { MemoryTimeline } from './components/MemoryTimeline';
import { StatusBadge } from './components/StatusBadge';
import { ThemeControl } from './components/ThemeControl';
import { TraceSagaPanel } from './components/TraceSagaPanel';
import { shortId } from './lib/format';
import { domainLabel, runStatusLabel, runStatusTone } from './lib/labels';

type TabKey = 'trace' | 'memory' | 'eval' | 'knowledge';

const TABS: ReadonlyArray<{ key: TabKey; label: string; icon: typeof Activity }> = [
  { key: 'trace', label: '轨迹与回滚', icon: Activity },
  { key: 'memory', label: '双时态记忆', icon: History },
  { key: 'eval', label: '上下文与评测', icon: Gauge },
  { key: 'knowledge', label: '知识库上传', icon: Upload },
];

/**
 * AegisFlow 工作台总装：
 * 顶部导航（品牌 + 场景切换 + 新建会话 + 运行状态/线程 + 4 个右侧 Tab + 主题控件）
 * 主区：左 60% ChatWorkspace / 右 40% 工程面板（≥1024px 保持 60/40，窄屏纵向堆叠）。
 */
export function App() {
  const activeDomain = useStore(agentStore, (s) => s.activeDomain);
  const domains = useStore(agentStore, (s) => s.domains);
  const isLoadingDomains = useStore(agentStore, (s) => s.isLoadingDomains);
  const isStreaming = useStore(agentStore, (s) => s.isStreaming);
  const runStatus = useStore(agentStore, (s) => s.runStatus);
  const threadId = useStore(agentStore, (s) => s.threadId);
  const error = useStore(agentStore, (s) => s.error);
  const loadDomains = useStore(agentStore, (s) => s.loadDomains);
  const setActiveDomain = useStore(agentStore, (s) => s.setActiveDomain);
  const resetThread = useStore(agentStore, (s) => s.resetThread);
  const clearError = useStore(agentStore, (s) => s.clearError);

  const [activeTab, setActiveTab] = useState<TabKey>('trace');

  // 首屏仅一次：加载场景（内部会触发 loadMemories）与评测历史
  useEffect(() => {
    const s = agentStore.getState();
    void s.loadDomains();
    void s.loadEvalLatest();
  }, []);

  const sortedDomains = sortDomainsByPreference(domains);
  const showDomainRetry = domains.length === 0 && error !== null;

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-canvas text-primary">
      {/* ================= 顶部导航栏 ================= */}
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

        <label className="sr-only" htmlFor="domain-select">
          场景切换
        </label>
        <select
          id="domain-select"
          aria-label="场景切换"
          data-testid="domain-select"
          value={activeDomain}
          disabled={isLoadingDomains || isStreaming || domains.length === 0}
          title={isStreaming ? '流式生成中，暂不能切换场景' : '切换行业场景'}
          onChange={(ev) => {
            const next = ev.target.value;
            if (next !== activeDomain) void setActiveDomain(next);
          }}
          className="h-9 shrink-0 rounded-xl border border-strong/70 bg-surface px-2.5 text-xs text-primary focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-50 sm:text-sm"
        >
          {sortedDomains.length === 0 && (
            <option value={activeDomain}>
              {isLoadingDomains ? '加载场景中…' : domainLabel(activeDomain)}
            </option>
          )}
          {sortedDomains.map((d) => (
            <option key={d.domain_id} value={d.domain_id}>
              {d.display_name || domainLabel(d.domain_id)}
            </option>
          ))}
        </select>

        {showDomainRetry && (
          <button
            type="button"
            data-testid="retry-domains-button"
            onClick={() => void loadDomains()}
            disabled={isLoadingDomains}
            className="shrink-0 rounded-lg border border-tone-warning-border/60 bg-tone-warning-bg px-2.5 py-1.5 text-xs text-tone-warning-text transition hover:border-tone-warning-solid/60 disabled:opacity-40"
          >
            {isLoadingDomains ? '加载中…' : '重试加载场景'}
          </button>
        )}

        <button
          type="button"
          data-testid="new-session"
          onClick={() => resetThread()}
          disabled={isStreaming}
          title={isStreaming ? '流式生成中，无法新建会话' : '新建会话（清空当前线程状态）'}
          className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl border border-subtle bg-surface px-2.5 text-xs font-medium text-primary transition hover:border-accent/50 hover:text-accent-text disabled:cursor-not-allowed disabled:opacity-40 sm:text-sm"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          新建会话
        </button>

        <StatusBadge tone={runStatusTone(runStatus)} className="shrink-0">
          {isLoadingDomains ? '加载中…' : runStatusLabel(runStatus)}
        </StatusBadge>

        <code
          className="hidden shrink-0 rounded bg-elevated px-1.5 py-0.5 font-mono text-[11px] text-secondary md:inline"
          title={threadId ?? '尚未创建线程'}
        >
          {threadId !== null ? shortId(threadId, 12) : '未创建会话'}
        </code>

        {/* 4 个右侧视图切换 Tab */}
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
                onClick={() => setActiveTab(tab.key)}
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

      {/* ================= 主区：全局错误横幅 + 左右分栏 ================= */}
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

          {/* 右侧工程面板：40% */}
          <aside className="scrollbar-thin min-h-0 w-full min-w-0 overflow-y-auto p-4 lg:h-full lg:w-[40%] lg:flex-none">
            {activeTab === 'trace' && <TraceSagaPanel />}
            {activeTab === 'memory' && <MemoryTimeline />}
            {activeTab === 'eval' && <ContextEvalBoard />}
            {activeTab === 'knowledge' && <KnowledgeUploadPanel />}
          </aside>
        </main>
      </div>
    </div>
  );
}

export default App;
