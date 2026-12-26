import { gatewayFetch } from "@/core/api/gateway-request";

export interface FeedbackData {
  feedback_id: string;
  rating: number;
  comment: string | null;
}

export async function upsertFeedback(
  threadId: string,
  runId: string,
  rating: number,
  comment?: string,
): Promise<FeedbackData> {
  const res = await gatewayFetch(
    "/api/threads/{thread_id}/runs/{run_id}/feedback",
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rating, comment: comment ?? null }),
    },
    { thread_id: threadId, run_id: runId },
  );
  if (!res.ok) {
    throw new Error(`Failed to submit feedback: ${res.status}`);
  }
  return res.json();
}

export async function deleteFeedback(
  threadId: string,
  runId: string,
): Promise<void> {
  const res = await gatewayFetch(
    "/api/threads/{thread_id}/runs/{run_id}/feedback",
    { method: "DELETE" },
    { thread_id: threadId, run_id: runId },
  );
  if (!res.ok && res.status !== 404) {
    throw new Error(`Failed to delete feedback: ${res.status}`);
  }
}
