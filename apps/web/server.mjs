#!/usr/bin/env node
// AegisFlow Web 运行时服务（docs/contracts/SPEC.md §1.4.2）
//
// 仅使用 Node 内置模块：
//   * 静态托管 ./dist（index.html、assets 长缓存、其余 SPA fallback 到 index.html）；
//   * /api/* 反向代理到 BACKEND_URL（默认 http://backend:8000），完整转发 method / headers / body；
//   * 响应流式 pipe 且禁用请求超时（server.requestTimeout = 0、proxyReq.setTimeout(0)），
//     不缓冲 SSE，也不限制 Stage 6 离线评测这类分钟级长请求；
//   * 上游错误且在响应头之前返回 502 JSON；日志只记 method / 路径（不含查询串）/ 状态 / 耗时，
//     不打印任何请求头、响应头、请求体或凭据。

import http from 'node:http';
import https from 'node:https';
import { createReadStream, promises as fsPromises } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DIST_DIR = path.resolve(__dirname, 'dist');
const INDEX_FILE = path.join(DIST_DIR, 'index.html');

const DEFAULT_PORT = 5173;
const DEFAULT_BACKEND_URL = 'http://backend:8000';
const IMMUTABLE_CACHE = 'public, max-age=31536000, immutable';
const REVALIDATE_CACHE = 'no-cache';

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.txt': 'text/plain; charset=utf-8',
  '.wasm': 'application/wasm',
};

// RFC 7230 hop-by-hop 头：代理两侧都不应透传（由 Node 自动生成正确的连接/分块语义）
const HOP_BY_HOP_HEADERS = new Set([
  'connection',
  'keep-alive',
  'proxy-authenticate',
  'proxy-authorization',
  'proxy-connection',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
]);

function parsePort(rawValue) {
  const parsed = Number.parseInt(rawValue ?? '', 10);
  if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 65535) {
    return parsed;
  }
  return DEFAULT_PORT;
}

const PORT = parsePort(process.env.PORT);
const rawBackendUrl = (process.env.BACKEND_URL ?? '').trim() || DEFAULT_BACKEND_URL;
let backend;
try {
  backend = new URL(rawBackendUrl);
} catch {
  throw new Error('BACKEND_URL is not a valid URL');
}
if (backend.protocol !== 'http:' && backend.protocol !== 'https:') {
  throw new Error('BACKEND_URL must use http or https');
}
const backendTransport = backend.protocol === 'https:' ? https : http;
const backendHostname = backend.hostname;
const backendPort = backend.port
  ? Number.parseInt(backend.port, 10)
  : backend.protocol === 'https:'
    ? 443
    : 80;
const backendBasePath = backend.pathname.replace(/\/+$/, '');
const backendHostHeader = backend.host;

function sendJson(res, statusCode, payload, extraHeaders = {}) {
  if (res.writableEnded) {
    return;
  }
  const body = JSON.stringify(payload);
  const headers = {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    ...extraHeaders,
  };
  if (!res.headersSent) {
    res.writeHead(statusCode, headers);
  }
  res.end(body);
}

function loggablePath(rawUrl) {
  const value = String(rawUrl ?? '/');
  const queryIndex = value.indexOf('?');
  const pathname = queryIndex >= 0 ? value.slice(0, queryIndex) : value;
  return pathname.slice(0, 200);
}

function filterRequestHeaders(headers) {
  const forwarded = {};
  for (const [name, value] of Object.entries(headers)) {
    if (value === undefined) {
      continue;
    }
    const lower = name.toLowerCase();
    if (HOP_BY_HOP_HEADERS.has(lower) || lower === 'host') {
      continue;
    }
    forwarded[name] = value;
  }
  forwarded.host = backendHostHeader;
  return forwarded;
}

function filterResponseHeaders(headers) {
  const forwarded = {};
  for (const [name, value] of Object.entries(headers)) {
    if (value === undefined) {
      continue;
    }
    if (HOP_BY_HOP_HEADERS.has(name.toLowerCase())) {
      continue;
    }
    forwarded[name] = value;
  }
  return forwarded;
}

function proxyApiRequest(req, res) {
  const proxyReq = backendTransport.request(
    {
      protocol: backend.protocol,
      hostname: backendHostname,
      port: backendPort,
      method: req.method,
      path: `${backendBasePath}${req.url || '/'}`,
      headers: filterRequestHeaders(req.headers),
    },
    (upstream) => {
      const statusCode = upstream.statusCode || 502;
      const responseHeaders = filterResponseHeaders(upstream.headers);
      if (upstream.statusMessage) {
        res.writeHead(statusCode, upstream.statusMessage, responseHeaders);
      } else {
        res.writeHead(statusCode, responseHeaders);
      }
      // 立即把响应头推给客户端（SSE 需要尽快收到 text/event-stream 头）
      res.flushHeaders();
      res.socket?.setNoDelay?.(true);
      upstream.pipe(res);
      upstream.on('error', () => {
        if (!res.writableEnded) {
          res.destroy();
        }
      });
    },
  );

  // 长请求 / SSE：不设空闲超时
  proxyReq.setTimeout(0);
  proxyReq.on('error', (error) => {
    console.error(
      `[web] proxy error method=${req.method} path=${loggablePath(req.url)} code=${error?.code || 'ERR'}`,
    );
    if (!res.headersSent) {
      sendJson(res, 502, {
        code: 'BAD_GATEWAY',
        message: 'upstream request failed',
      });
    } else if (!res.writableEnded) {
      res.destroy();
    }
  });
  req.on('aborted', () => {
    proxyReq.destroy();
  });
  res.on('close', () => {
    if (!res.writableEnded) {
      proxyReq.destroy();
    }
  });

  // 请求体流式转发（GET/HEAD 也会正常 end）
  req.pipe(proxyReq);
}

function contentTypeFor(filePath) {
  return MIME_TYPES[path.extname(filePath).toLowerCase()] || 'application/octet-stream';
}

async function serveIndex(req, res) {
  try {
    const body = await fsPromises.readFile(INDEX_FILE);
    res.writeHead(200, {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Length': body.length,
      'Cache-Control': REVALIDATE_CACHE,
      'X-Content-Type-Options': 'nosniff',
    });
    if (req.method === 'HEAD') {
      res.end();
    } else {
      res.end(body);
    }
  } catch {
    sendJson(res, 503, {
      code: 'WEB_NOT_BUILT',
      message: 'web assets are not available',
    });
  }
}

async function serveStatic(req, res, pathname) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    sendJson(
      res,
      405,
      { code: 'METHOD_NOT_ALLOWED', message: 'method not allowed' },
      { Allow: 'GET, HEAD' },
    );
    return;
  }

  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    sendJson(res, 400, { code: 'BAD_REQUEST', message: 'invalid path' });
    return;
  }
  if (decoded.includes('\0')) {
    sendJson(res, 400, { code: 'BAD_REQUEST', message: 'invalid path' });
    return;
  }

  const relativePath = decoded === '/' ? 'index.html' : decoded.replace(/^\/+/, '');
  const resolved = path.resolve(DIST_DIR, relativePath);
  const insideDist = resolved === DIST_DIR || resolved.startsWith(DIST_DIR + path.sep);

  let filePath = null;
  let fileSize = 0;
  if (insideDist && resolved !== DIST_DIR) {
    try {
      const stat = await fsPromises.stat(resolved);
      if (stat.isFile()) {
        filePath = resolved;
        fileSize = stat.size;
      }
    } catch {
      filePath = null;
    }
  }

  if (filePath === null) {
    const lastSegment = relativePath.split('/').pop() || '';
    const looksLikeAssetFile =
      relativePath.startsWith('assets/') || /\.[A-Za-z0-9]{1,10}$/.test(lastSegment);
    if (decoded === '/' || !looksLikeAssetFile) {
      // SPA fallback：非文件路由（如 /runs/123）返回 index.html
      await serveIndex(req, res);
      return;
    }
    sendJson(res, 404, { code: 'NOT_FOUND', message: 'not found' });
    return;
  }

  const extension = path.extname(filePath).toLowerCase();
  const isAsset = relativePath.startsWith('assets/');
  const cacheControl = isAsset ? IMMUTABLE_CACHE : extension === '.html' ? REVALIDATE_CACHE : 'public, max-age=3600';
  res.writeHead(200, {
    'Content-Type': contentTypeFor(filePath),
    'Content-Length': fileSize,
    'Cache-Control': cacheControl,
    'X-Content-Type-Options': 'nosniff',
  });
  if (req.method === 'HEAD') {
    res.end();
    return;
  }
  const stream = createReadStream(filePath);
  stream.on('error', () => {
    if (!res.headersSent) {
      sendJson(res, 500, { code: 'INTERNAL_ERROR', message: 'internal server error' });
    } else if (!res.writableEnded) {
      res.destroy();
    }
  });
  stream.pipe(res);
}

const server = http.createServer((req, res) => {
  const startedAt = Date.now();
  const pathname = loggablePath(req.url);
  res.on('finish', () => {
    console.log(
      `[web] ${req.method} ${pathname} ${res.statusCode} ${Date.now() - startedAt}ms`,
    );
  });

  if (pathname === '/api' || pathname.startsWith('/api/')) {
    proxyApiRequest(req, res);
    return;
  }
  serveStatic(req, res, pathname).catch((error) => {
    console.error(
      `[web] static handler error: ${error?.code || error?.name || 'Error'}`,
    );
    if (!res.headersSent) {
      sendJson(res, 500, { code: 'INTERNAL_ERROR', message: 'internal server error' });
    } else if (!res.writableEnded) {
      res.destroy();
    }
  });
});

// 不设空闲超时：Stage 6 评测 POST /api/v1/evals/run 与 SSE 长连接可能需要数分钟
server.requestTimeout = 0;
server.timeout = 0;
server.keepAliveTimeout = 65000;
server.on('clientError', (_error, socket) => {
  if (socket.writable) {
    socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
  }
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`[web] listening on 0.0.0.0:${PORT}`);
});
