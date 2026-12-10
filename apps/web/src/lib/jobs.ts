import {useQuery} from '@tanstack/react-query';
import {api, ApiError} from './api';
import {type Job, jobActive, type WorkerState} from './scan';

export type JobRow = Job & {kind: string; created_at: string};

/** The newest jobs (the Jobs screen, the header indicator and the Scan page share this query). */
export const useJobList = () =>
  useQuery({
    queryKey: ['jobs'],
    queryFn: () => api<{items: JobRow[]; worker: WorkerState}>('/jobs?limit=50'),
    refetchInterval: (q) => (q.state.data?.items.some((j) => jobActive(j.status)) ? 2000 : 15_000),
  });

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
