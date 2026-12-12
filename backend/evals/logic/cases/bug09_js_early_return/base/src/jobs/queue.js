import { runJob } from "./runner.js";

export async function drain(lock, jobs) {
  const out = [];
  for (const job of jobs) out.push(await runJob(lock, job));
  return out;
}
