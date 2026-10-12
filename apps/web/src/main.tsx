import { createRoot } from 'react-dom/client';
import { App } from './App';
import './index.css';

const container = document.getElementById('root');
if (container === null) {
  throw new Error('未找到 #root 挂载节点');
}

// 不使用 StrictMode：避免开发模式下首屏 loader / 流式副作用被重复触发
createRoot(container).render(<App />);
