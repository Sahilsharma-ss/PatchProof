export async function runJob(lock, job) {
  await lock.acquire(job.id);
  try {
    return await job.run();
  } finally {
    await lock.release(job.id);
  }
}
