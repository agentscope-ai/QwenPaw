import { request } from "../request";
import type {
  CronDispatchTargetsResponse,
  CronJobExecutionRecord,
  CronJobSpecInput,
  CronJobSpecOutput,
  CronJobView,
} from "../types";

export const cronJobApi = {
  listCronJobs: () => request<CronJobSpecOutput[]>("/cron/jobs"),

  createCronJob: (spec: CronJobSpecInput) =>
    request<CronJobSpecOutput>("/cron/jobs", {
      method: "POST",
      body: JSON.stringify(spec),
    }),

  getCronJob: (jobId: string) =>
    request<CronJobView>(`/cron/jobs/${encodeURIComponent(jobId)}`),

  replaceCronJob: (jobId: string, spec: CronJobSpecInput, agentId?: string) =>
    request<CronJobSpecOutput>(`/cron/jobs/${encodeURIComponent(jobId)}`, {
      ...(agentId ? { headers: { "X-Agent-Id": agentId } } : {}),
      method: "PUT",
      body: JSON.stringify(spec),
    }),

  promoteCronJob: (jobId: string) =>
    request<CronJobSpecOutput>(
      `/cron/jobs/${encodeURIComponent(jobId)}/promote`,
      { method: "POST" },
    ),

  deleteCronJob: (jobId: string) =>
    request<void>(`/cron/jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
    }),

  pauseCronJob: (jobId: string) =>
    request<void>(`/cron/jobs/${encodeURIComponent(jobId)}/pause`, {
      method: "POST",
    }),

  resumeCronJob: (jobId: string) =>
    request<void>(`/cron/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: "POST",
    }),

  runCronJob: (jobId: string) =>
    request<void>(`/cron/jobs/${encodeURIComponent(jobId)}/run`, {
      method: "POST",
    }),

  triggerCronJob: (jobId: string, agentId?: string) =>
    request<void>(`/cron/jobs/${encodeURIComponent(jobId)}/run`, {
      ...(agentId ? { headers: { "X-Agent-Id": agentId } } : {}),
      method: "POST",
    }),

  getCronJobState: (jobId: string) =>
    request<unknown>(`/cron/jobs/${encodeURIComponent(jobId)}/state`),

  getCronJobHistory: (jobId: string) =>
    request<CronJobExecutionRecord[]>(
      `/cron/jobs/${encodeURIComponent(jobId)}/history`,
    ),

  listCronDispatchTargets: (params?: {
    channel?: string;
    keyword?: string;
  }) => {
    const searchParams = new URLSearchParams();
    if (params?.channel) searchParams.append("channel", params.channel);
    if (params?.keyword) searchParams.append("keyword", params.keyword);
    const query = searchParams.toString();
    return request<CronDispatchTargetsResponse>(
      `/cron/dispatch-targets${query ? `?${query}` : ""}`,
    );
  },
};
