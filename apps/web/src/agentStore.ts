import { createAgentStore } from '@aegisflow/agent-sdk';

// 浏览器默认走同源 /api/v1（由 Vite / Nginx 代理到后端，后端无 CORS）
export const agentStore = createAgentStore(import.meta.env.VITE_API_BASE_URL ?? '/api/v1');
