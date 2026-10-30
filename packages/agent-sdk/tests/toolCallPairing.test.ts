import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createAgentStore } from '../dist/index.js';

interface MockSseEvent {
  event: string;
  data: Record<string, unknown>;
}

function sseResponse(events: MockSseEvent[]): Response {
  const text = events
    .map((item, index) => `id: ${index + 1}\nevent: ${item.event}\ndata: ${JSON.stringify(item.data)}\n\n`)
    .join('');
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(text));
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  });
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

test('B: started/succeeded 携带同一份人工生效参数，SDK 按 (tool, txId) FIFO 配对不回归', async () => {
  const effectiveArgs = {
    node_id: 'well-03',
    target_state: 'THROTTLED_50',
    reason: '3 号井口超压处置',
  };
  const secondArgs = {
    node_id: 'well-03',
    target_state: 'CLOSED',
    reason: '再次确认',
  };
  const interlockArgs = { node_id: 'well-03' };
  let chatCalls = 0;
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
    if (url === '/api/v1/threads/t-pair/trace') {
      return jsonResponse({ traces: [], saga_tx: null, saga_steps: [], blobs: [] });
    }
    if (method === 'POST' && url === '/api/v1/chat/stream') {
      chatCalls += 1;
      return sseResponse([
        {
          event: 'session_init',
          data: { thread_id: 't-pair', tx_id: 'tx-pair-1', domain_id: 'industrial_scada' },
        },
        {
          event: 'node_update',
          data: { checkpoint_id: 'cp-1', node: 'agent_planner', status: 'running', latency_ms: 0 },
        },
        {
          event: 'node_update',
          data: { checkpoint_id: 'cp-1', node: 'agent_planner', status: 'done', latency_ms: 10 },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'set_well_valve_state',
            risk_level: 'IRREVERSIBLE',
            args: effectiveArgs,
            status: 'started',
            result_preview: '',
          },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'set_well_valve_state',
            risk_level: 'IRREVERSIBLE',
            args: effectiveArgs,
            status: 'succeeded',
            result_preview: '{"current_state":"THROTTLED_50"}',
          },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'set_well_valve_state',
            risk_level: 'IRREVERSIBLE',
            args: secondArgs,
            status: 'started',
            result_preview: '',
          },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'set_well_valve_state',
            risk_level: 'IRREVERSIBLE',
            args: secondArgs,
            status: 'succeeded',
            result_preview: '{"current_state":"CLOSED"}',
          },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'check_safety_interlock',
            risk_level: 'READ',
            args: interlockArgs,
            status: 'started',
            result_preview: '',
          },
        },
        {
          event: 'tool_call',
          data: {
            tool: 'check_safety_interlock',
            risk_level: 'READ',
            args: interlockArgs,
            status: 'succeeded',
            result_preview: '{"interlock_ok":true}',
          },
        },
        {
          event: 'node_update',
          data: {
            checkpoint_id: 'cp-9',
            node: 'final_responder',
            status: 'running',
            latency_ms: 0,
          },
        },
        {
          event: 'node_update',
          data: { checkpoint_id: 'cp-9', node: 'final_responder', status: 'done', latency_ms: 20 },
        },
        { event: 'token_delta', data: { delta: '已按人工修改后的参数节流执行。' } },
        {
          event: 'run_complete',
          data: {
            prompt_tokens: 160,
            cached_tokens: 20,
            completion_tokens: 50,
            total_latency_ms: 200,
          },
        },
      ]);
    }
    throw new Error(`unexpected fetch ${method} ${url}`);
  };

  const store = createAgentStore('/api/v1', { fetchImpl });
  const get = () => store.getState();
  await get().loadDomains();
  await get().setActiveDomain('industrial_scada');
  await get().sendMessage('请按人工修改后的参数节流执行。');
  assert.equal(chatCalls, 1);
  assert.equal(get().threadId, 't-pair');
  assert.equal(get().runStatus, 'completed');
  assert.equal(get().error, null);
  const calls = get().toolCalls;
  assert.equal(calls.length, 3, '每个 started 只与一个终态配对，不重复生成记录');
  assert.deepEqual(
    calls.map((call) => ({
      tool: call.tool,
      status: call.status,
      risk: call.riskLevel,
      args: call.args,
      preview: call.resultPreview,
      txId: call.txId,
    })),
    [
      {
        tool: 'set_well_valve_state',
        status: 'succeeded',
        risk: 'IRREVERSIBLE',
        args: effectiveArgs,
        preview: '{"current_state":"THROTTLED_50"}',
        txId: 'tx-pair-1',
      },
      {
        tool: 'set_well_valve_state',
        status: 'succeeded',
        risk: 'IRREVERSIBLE',
        args: secondArgs,
        preview: '{"current_state":"CLOSED"}',
        txId: 'tx-pair-1',
      },
      {
        tool: 'check_safety_interlock',
        status: 'succeeded',
        risk: 'READ',
        args: interlockArgs,
        preview: '{"interlock_ok":true}',
        txId: 'tx-pair-1',
      },
    ],
  );
  assert.equal(calls[0]?.args.target_state, 'THROTTLED_50');
  assert.equal(calls[1]?.args.target_state, 'CLOSED');
  assert.notEqual(calls[0]?.id, calls[1]?.id);
});
