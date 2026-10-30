import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createAgentStore } from '../dist/index.js';

interface UploadCall {
  url: string;
  init: RequestInit | undefined;
}

type UploadHandler = (call: UploadCall) => Response | Promise<Response>;

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolveFn: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => {
    resolveFn = resolve;
  });
  return { promise, resolve: resolveFn };
}

function setup() {
  const uploadHandlers: UploadHandler[] = [];
  const uploadCalls: UploadCall[] = [];
  const flags = { failEval: false };
  const fetchImpl = async (
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url === '/api/v1/domains') {
      return jsonResponse({
        domains: [
          { domain_id: 'it_ops', display_name: 'IT 运维排障', description: '', tools: [] },
          {
            domain_id: 'industrial_scada',
            display_name: '矿场与石油监控',
            description: '',
            tools: [],
          },
        ],
      });
    }
    if (url.startsWith('/api/v1/memories')) return jsonResponse({ items: [] });
    if (url === '/api/v1/evals/latest') {
      if (flags.failEval) {
        return jsonResponse({ code: 'NETWORK_ERROR', message: 'eval latest down' }, 500);
      }
      return jsonResponse({ runs: [] });
    }
    if (method === 'POST' && url === '/api/v1/knowledge/upload') {
      const call: UploadCall = { url, init };
      uploadCalls.push(call);
      const handler = uploadHandlers.shift();
      if (handler === undefined) throw new Error('unexpected upload call');
      return await handler(call);
    }
    throw new Error(`unexpected fetch ${method} ${url}`);
  };
  const store = createAgentStore('/api/v1', { fetchImpl });
  return { store, uploadHandlers, uploadCalls, flags };
}

test('D 完整链路：A 成功 → B 进行中清旧卡 → B 400 失败 → C 成功；并发调用被忽略；resetThread 保留上传状态', async () => {
  const { store, uploadHandlers, uploadCalls } = setup();
  const get = () => store.getState();
  await get().loadDomains();
  assert.equal(get().activeDomain, 'it_ops');

  uploadHandlers.push((call) => {
    const body = call.init?.body;
    assert.ok(body instanceof FormData);
    assert.equal(body.get('domain_id'), 'it_ops');
    const file = body.get('file');
    assert.ok(file instanceof Blob);
    return jsonResponse({ doc_id: 'doc-A', chunks_count: 3 });
  });
  const resA = await get().uploadKnowledge(
    new Blob(['# 文档 A'], { type: 'text/markdown' }),
    'a.md',
  );
  assert.deepEqual(resA, { doc_id: 'doc-A', chunks_count: 3 });
  assert.deepEqual(get().lastUpload, resA);
  assert.equal(get().error, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(uploadCalls.length, 1);

  // B：fetch 尚未 settle，进入 uploading 且旧成功卡立即消失（AC-D2）
  const gateB = deferred<Response>();
  uploadHandlers.push(() => gateB.promise);
  const pendingB = get().uploadKnowledge(new Blob(['bad'], { type: 'text/plain' }), 'bad.md');
  assert.equal(get().isUploadingKnowledge, true);
  assert.equal(get().lastUpload, null);
  assert.equal(get().error, null);
  assert.equal(uploadCalls.length, 2);

  // 进行中再次调用：直接返回 null，不发起请求、不扰动在途尝试
  const concurrent = await get().uploadKnowledge(new Blob(['x']), 'x.md');
  assert.equal(concurrent, null);
  assert.equal(uploadCalls.length, 2);
  assert.equal(get().isUploadingKnowledge, true);
  assert.equal(get().lastUpload, null);
  assert.equal(get().error, null);

  gateB.resolve(
    jsonResponse(
      { code: 'INVALID_ARGUMENTS', message: 'file is not valid UTF-8', detail: {} },
      400,
    ),
  );
  assert.equal(await pendingB, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(get().lastUpload, null);
  assert.equal(get().error?.action, 'uploadKnowledge');
  assert.equal(get().error?.code, 'INVALID_ARGUMENTS');
  assert.equal(get().error?.status, 400);

  // C：失败后再传合法文件成功，错误消失、成功卡为 C
  uploadHandlers.push(() => jsonResponse({ doc_id: 'doc-C', chunks_count: 5 }));
  const resC = await get().uploadKnowledge(new Blob(['# 文档 C']), 'c.md');
  assert.deepEqual(resC, { doc_id: 'doc-C', chunks_count: 5 });
  assert.deepEqual(get().lastUpload, resC);
  assert.equal(get().error, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(uploadCalls.length, 3);

  // resetThread 不触碰上传状态（上传按域归属）
  get().resetThread();
  assert.equal(get().lastUpload?.doc_id, 'doc-C');
  assert.equal(get().error, null);
  assert.equal(get().isUploadingKnowledge, false);
});

test('D 本地拒绝与首次失败：清旧成功卡并写上传错误，不发网络请求', async () => {
  const { store, uploadHandlers, uploadCalls } = setup();
  const get = () => store.getState();
  await get().loadDomains();
  uploadHandlers.push(() => jsonResponse({ doc_id: 'doc-A', chunks_count: 1 }));
  await get().uploadKnowledge(new Blob(['# A']), 'a.md');
  assert.equal(get().lastUpload?.doc_id, 'doc-A');
  assert.equal(uploadCalls.length, 1);

  const huge = { size: 10 * 1024 * 1024 + 1 } as unknown as Blob;
  const oversized = await get().uploadKnowledge(huge, 'huge.md');
  assert.equal(oversized, null);
  assert.equal(get().lastUpload, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(get().error?.action, 'uploadKnowledge');
  assert.equal(get().error?.code, 'INVALID_ARGUMENTS');
  assert.equal(get().error?.status, null);
  assert.equal(uploadCalls.length, 1);

  // 无效域：同样清旧卡并写 INVALID_DOMAIN，不进入网络
  uploadHandlers.push(() => jsonResponse({ doc_id: 'doc-A2', chunks_count: 2 }));
  await get().uploadKnowledge(new Blob(['# A2']), 'a2.md');
  assert.equal(get().lastUpload?.doc_id, 'doc-A2');
  store.setState({ activeDomain: '' });
  const noDomain = await get().uploadKnowledge(new Blob(['# X']), 'x.md');
  assert.equal(noDomain, null);
  assert.equal(get().lastUpload, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(get().error?.action, 'uploadKnowledge');
  assert.equal(get().error?.code, 'INVALID_DOMAIN');
  assert.equal(uploadCalls.length, 2);
});

test('D 首次即失败：无旧成功卡、无空成功卡、错误正常', async () => {
  const { store, uploadHandlers, uploadCalls } = setup();
  const get = () => store.getState();
  await get().loadDomains();
  uploadHandlers.push(() =>
    jsonResponse({ code: 'INTERNAL_ERROR', message: 'embedding down', detail: {} }, 500),
  );
  const res = await get().uploadKnowledge(new Blob(['# bad']), 'bad.md');
  assert.equal(res, null);
  assert.equal(get().lastUpload, null);
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(get().error?.action, 'uploadKnowledge');
  assert.equal(get().error?.code, 'INTERNAL_ERROR');
  assert.equal(get().error?.status, 500);
  assert.equal(uploadCalls.length, 1);
});

test('D 切域：作废在途尝试、清上传错误、保留非上传错误；迟到响应不污染新域', async () => {
  const { store, uploadHandlers, flags, uploadCalls } = setup();
  const get = () => store.getState();
  await get().loadDomains();

  // 先制造一次上传失败错误
  uploadHandlers.push(() => jsonResponse({ code: 'INVALID_ARGUMENTS', message: 'bad' }, 400));
  await get().uploadKnowledge(new Blob(['bad']), 'bad.md');
  assert.equal(get().error?.action, 'uploadKnowledge');
  await get().setActiveDomain('industrial_scada');
  assert.equal(get().activeDomain, 'industrial_scada');
  assert.equal(get().error, null);
  assert.equal(get().lastUpload, null);
  assert.equal(get().isUploadingKnowledge, false);

  // 非上传作用域错误不被切域补丁清除
  flags.failEval = true;
  await get().loadEvalLatest();
  assert.equal(get().error?.action, 'loadEvalLatest');
  await get().setActiveDomain('it_ops');
  assert.equal(get().activeDomain, 'it_ops');
  assert.equal(get().error?.action, 'loadEvalLatest');
  flags.failEval = false;

  // 在途 B（it_ops）切域后迟到成功：完全忽略，且不覆盖新域 C 的成功卡
  const gateB = deferred<Response>();
  uploadHandlers.push(() => gateB.promise);
  const pendingB = get().uploadKnowledge(new Blob(['B']), 'b.md');
  assert.equal(get().isUploadingKnowledge, true);
  assert.equal(get().lastUpload, null);
  await get().setActiveDomain('industrial_scada');
  assert.equal(get().activeDomain, 'industrial_scada');
  assert.equal(get().isUploadingKnowledge, false);
  assert.equal(get().lastUpload, null);
  assert.equal(get().error, null);

  uploadHandlers.push(() => jsonResponse({ doc_id: 'doc-C', chunks_count: 5 }));
  const resC = await get().uploadKnowledge(new Blob(['C']), 'c.md');
  assert.deepEqual(resC, { doc_id: 'doc-C', chunks_count: 5 });
  assert.equal(get().lastUpload?.doc_id, 'doc-C');
  assert.equal(uploadCalls.length, 3);

  gateB.resolve(jsonResponse({ doc_id: 'doc-B', chunks_count: 9 }));
  assert.equal(await pendingB, null);
  assert.equal(get().activeDomain, 'industrial_scada');
  assert.equal(get().lastUpload?.doc_id, 'doc-C');
  assert.equal(get().error, null);
  assert.equal(get().isUploadingKnowledge, false);

  // 在途 D 切域后迟到失败：不写错误、不写成功卡
  const gateD = deferred<Response>();
  uploadHandlers.push(() => gateD.promise);
  const pendingD = get().uploadKnowledge(new Blob(['D']), 'd.md');
  await get().setActiveDomain('it_ops');
  gateD.resolve(jsonResponse({ code: 'INVALID_ARGUMENTS', message: 'late bad' }, 400));
  assert.equal(await pendingD, null);
  assert.equal(get().activeDomain, 'it_ops');
  assert.equal(get().error, null);
  assert.equal(get().lastUpload, null);
  assert.equal(get().isUploadingKnowledge, false);
});
