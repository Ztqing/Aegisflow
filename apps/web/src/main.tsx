import { createRoot } from 'react-dom/client';
import { App } from './App';
import { startThemeSync } from './lib/theme';
import './index.css';

const container = document.getElementById('root');
if (container === null) {
  throw new Error('未找到 #root 挂载节点');
}

// 首帧前 index.html 的内联脚本已应用主题；这里首次导入 theme 模块时 store 会再同步一次，
// 并常驻订阅 prefers-color-scheme 变化（system 模式随系统实时切换，显式 light/dark 不受影响）。
startThemeSync();

// 不使用 StrictMode：避免开发模式下首屏 loader / 流式副作用被重复触发
createRoot(container).render(<App />);
