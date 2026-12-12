export async function runJob(lock, job) {
  await lock.acquire(job.id);
  if (job.cancelled) {
    return { status: "cancelled" };
  }
  try {
    return await job.run();
  } finally {
    await lock.release(job.id);
  }
}
