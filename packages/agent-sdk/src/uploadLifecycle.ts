/**
 * 上传生命周期纯函数（缺陷 D）：以「尝试」为单位的门控与视图补丁。
 * 只依赖类型，不访问 DOM / React / localStorage；公开 store 字段与签名不变。
 */
import type { KnowledgeUploadResponse, StoreError } from './types.js';

export interface UploadGate {
  attemptId: number;
  domainId: string;
}

export interface UploadRuntime {
  latestAttemptId: number;
  activeDomain: string;
}

export type UploadSettlement =
  | { kind: 'success'; response: KnowledgeUploadResponse }
  | { kind: 'failure'; error: StoreError };

/** store 子集补丁；undefined 字段表示不改写该字段。 */
export interface UploadViewPatch {
  isUploadingKnowledge?: boolean;
  lastUpload?: KnowledgeUploadResponse | null;
  error?: StoreError | null;
}

/** 发起网络尝试前的补丁：进入 uploading，清旧成功卡与旧上传错误。 */
export function uploadBeginPatch(): UploadViewPatch {
  return { isUploadingKnowledge: true, lastUpload: null, error: null };
}

/** 本地校验失败（未发请求）的补丁：最近一次尝试失败，清旧成功卡并写错误。 */
export function uploadLocalRejectPatch(error: StoreError): UploadViewPatch {
  return { isUploadingKnowledge: false, lastUpload: null, error };
}

/**
 * 结算补丁：仅当 attemptId === runtime.latestAttemptId 且 domainId === runtime.activeDomain
 * 才写 lastUpload / error；陈旧尝试返回 null（调用方不 set）。
 */
export function uploadSettlePatch(
  gate: UploadGate,
  runtime: UploadRuntime,
  settlement: UploadSettlement,
): UploadViewPatch | null {
  if (gate.attemptId !== runtime.latestAttemptId) return null;
  if (gate.domainId !== runtime.activeDomain) return null;
  if (settlement.kind === 'success') {
    return {
      isUploadingKnowledge: false,
      lastUpload: settlement.response,
      error: null,
    };
  }
  return {
    isUploadingKnowledge: false,
    lastUpload: null,
    error: settlement.error,
  };
}

/** 切域补丁：清 lastUpload、isUploadingKnowledge=false，并仅清除上传作用域的旧错误。 */
export function uploadDomainChangePatch(previousError: StoreError | null): UploadViewPatch {
  return {
    isUploadingKnowledge: false,
    lastUpload: null,
    error:
      previousError !== null && previousError.action === 'uploadKnowledge'
        ? null
        : previousError,
  };
}
