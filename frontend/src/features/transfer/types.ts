// backend application/transfers.py의 to_out·prepare와 같은 모양
import { ApiError } from "../../api/client";

export type TransferStatus = "pending" | "approved" | "running" | "succeeded" | "failed" | "cancelled" | "expired" | "interrupted" | "unknown";

export interface Transfer {
  id: string;
  project_id: string;
  status: TransferStatus;
  provider_id: string;
  endpoint: string;
  model: string;
  payload_sha256: string;
  manifest: {
    documents: { document_id: string; pages: number[] }[];
    chars: number;
    images: number;
    masked: Record<string, number>;
  };
  cost_max: number;
  sent: boolean | null;
  cost: number | null;
  error_code: string | null;
  recovery: { stage: "before_send" | "after_send"; next: "approve_again" | "reconcile_first" } | null;
  created_at: string;
}

export interface TransferPreview extends Transfer {
  remaining: number;
  document_names: Record<string, string>;
  preview: { role: "system" | "user" | "assistant"; text: string }[];
  local_options: { id: "extractive" | "ollama"; ready: boolean | null }[];
}

/** 서버가 승인을 요구한 오류면 확인 창에 넣을 내용을 꺼낸다. */
export function neededApproval(e: unknown): TransferPreview | null {
  if (!(e instanceof ApiError) || e.body.code !== "TRANSFER_APPROVAL_REQUIRED") return null;
  return (e.body.details?.transfer as TransferPreview | undefined) ?? null;
}
