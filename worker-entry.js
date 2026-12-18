import openNextWorker, {
  DOQueueHandler,
  DOShardedTagCache,
} from "./.open-next/worker.js";
import { checkDashboardHttpRateLimit } from "./worker/dashboard-http-rate-limit.mjs";

export { DOQueueHandler, DOShardedTagCache };

export default {
  async fetch(request, env, ctx) {
    const rateLimitResponse = await checkDashboardHttpRateLimit(request, env);
    if (rateLimitResponse) return rateLimitResponse;

    return openNextWorker.fetch(request, env, ctx);
  },
};
