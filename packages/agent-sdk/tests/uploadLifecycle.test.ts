import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  uploadBeginPatch,
  uploadDomainChangePatch,
  uploadLocalRejectPatch,
  uploadSettlePatch,
} from '../src/uploadLifecycle.ts';
import type {
  UploadGate,
  UploadRuntime,
  UploadSettlement,
} from '../src/uploadLifecycle.ts';
import type { KnowledgeUploadResponse, StoreError } from '../src/types.ts';

const RESPONSE: KnowledgeUploadResponse = { doc_id: 'doc-1', chunks_count: 3 };

function makeError(action: StoreError['action'], code: string): StoreError {
  return {
    action,
    code,
    message: `${action}:${code}`,
    status: null,
    detail: null,
    at: '2026-12-17T00:00:00.000Z',
  };
}

test('uploadBeginPatch: 进入 uploading 并清旧成功卡与旧错误', () => {
  assert.deepEqual(uploadBeginPatch(), {
    isUploadingKnowledge: true,
    lastUpload: null,
    error: null,
  });
});

test('uploadLocalRejectPatch: 清旧成功卡、写错误、停止 loading', () => {
  const error = makeError('uploadKnowledge', 'INVALID_ARGUMENTS');
  const patch = uploadLocalRejectPatch(error);
  assert.deepEqual(patch, {
    isUploadingKnowledge: false,
    lastUpload: null,
    error,
  });
  assert.equal(patch.error, error);
});

test('uploadSettlePatch: 当前尝试且域一致才结算（成功/失败矩阵）', () => {
  const gate: UploadGate = { attemptId: 5, domainId: 'it_ops' };
  const runtime: UploadRuntime = { latestAttemptId: 5, activeDomain: 'it_ops' };
  const error = makeError('uploadKnowledge', 'INVALID_ARGUMENTS');
  const success: UploadSettlement = { kind: 'success', response: RESPONSE };
  const failure: UploadSettlement = { kind: 'failure', error };

  assert.deepEqual(uploadSettlePatch(gate, runtime, success), {
    isUploadingKnowledge: false,
    lastUpload: RESPONSE,
    error: null,
  });
  assert.deepEqual(uploadSettlePatch(gate, runtime, failure), {
    isUploadingKnowledge: false,
    lastUpload: null,
    error,
  });

  const staleAttempt: UploadRuntime = { latestAttemptId: 6, activeDomain: 'it_ops' };
  const staleDomain: UploadRuntime = { latestAttemptId: 5, activeDomain: 'industrial_scada' };
  const bothStale: UploadRuntime = { latestAttemptId: 6, activeDomain: 'industrial_scada' };
  for (const settlement of [success, failure]) {
    assert.equal(uploadSettlePatch(gate, staleAttempt, settlement), null);
    assert.equal(uploadSettlePatch(gate, staleDomain, settlement), null);
    assert.equal(uploadSettlePatch(gate, bothStale, settlement), null);
  }
  for (const attemptId of [0, 4, 5, 6, 100]) {
    for (const activeDomain of ['it_ops', 'industrial_scada', '']) {
      const current = attemptId === gate.attemptId && activeDomain === gate.domainId;
      const patch = uploadSettlePatch(gate, { latestAttemptId: attemptId, activeDomain }, success);
      assert.equal(patch !== null, current, `attempt=${attemptId} domain=${activeDomain}`);
    }
  }
});

test('uploadDomainChangePatch: 清 lastUpload/loading，仅清除上传作用域错误', () => {
  assert.deepEqual(uploadDomainChangePatch(null), {
    isUploadingKnowledge: false,
    lastUpload: null,
    error: null,
  });
  assert.deepEqual(uploadDomainChangePatch(makeError('uploadKnowledge', 'INVALID_ARGUMENTS')), {
    isUploadingKnowledge: false,
    lastUpload: null,
    error: null,
  });
  const otherError = makeError('loadMemories', 'NETWORK_ERROR');
  const patch = uploadDomainChangePatch(otherError);
  assert.deepEqual(patch, {
    isUploadingKnowledge: false,
    lastUpload: null,
    error: otherError,
  });
  assert.equal(patch.error, otherError);
});
