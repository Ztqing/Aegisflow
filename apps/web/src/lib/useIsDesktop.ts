import { useSyncExternalStore } from 'react';

/** 与 Tailwind lg 断点一致：>=1024px 桌面双栏；<1024px 移动单视图。 */
const DESKTOP_MEDIA_QUERY = '(min-width: 1024px)';

function getMediaQueryList(): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  try {
    return window.matchMedia(DESKTOP_MEDIA_QUERY);
  } catch {
    return null;
  }
}

function subscribeDesktop(onStoreChange: () => void): () => void {
  const mql = getMediaQueryList();
  if (mql === null) return () => undefined;
  if (typeof mql.addEventListener === 'function') {
    mql.addEventListener('change', onStoreChange);
    return () => mql.removeEventListener('change', onStoreChange);
  }
  // 旧版 Safari 只有 addListener / removeListener
  mql.addListener(onStoreChange);
  return () => mql.removeListener(onStoreChange);
}

function getDesktopSnapshot(): boolean {
  const mql = getMediaQueryList();
  // 无 matchMedia（非浏览器环境）时按桌面渲染：不存在移动端视口，桌面布局是安全默认
  return mql === null ? true : mql.matches === true;
}

function getServerDesktopSnapshot(): boolean {
  return true;
}

/**
 * 响应式断点 Hook：>=1024px 返回 true，<1024px 返回 false，并随视口 / 设备方向变化实时更新。
 * 用于决定当前挂载桌面双栏还是移动单视图——未选中的面板不会挂载，从而不会触发懒加载。
 */
export function useIsDesktop(): boolean {
  return useSyncExternalStore(subscribeDesktop, getDesktopSnapshot, getServerDesktopSnapshot);
}
