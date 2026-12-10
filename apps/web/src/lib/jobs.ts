import {api, ApiError} from './api';

type Job = {id: string; status: 'queued' | 'running' | 'done' | 'failed'};

/** Start a job-returning request (202 + job) and poll it until it ends; failed → `job_failed`. */
export async function runJob(path: string, method: string, body?: unknown): Promise<void> {
  const {id} = await api<Job>(path, method, body);
  for (;;) {
    const job = await api<Job>(`/jobs/${id}`);
    if (job.status === 'done') return;
    if (job.status === 'failed') throw new ApiError(0, 'job_failed');
    await new Promise((r) => setTimeout(r, 500));
  }
}
