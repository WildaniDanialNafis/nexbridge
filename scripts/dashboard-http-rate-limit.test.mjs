import assert from "node:assert/strict";
import test from "node:test";

import { checkDashboardHttpRateLimit } from "../worker/dashboard-http-rate-limit.mjs";

function request(ip = "203.0.113.10") {
  const headers = new Headers();
  if (ip) headers.set("CF-Connecting-IP", ip);
  return new Request("https://dashboard.example.test/", { headers });
}

test("allows requests when the Cloudflare limiter accepts the client IP", async () => {
  let receivedKey;
  const result = await checkDashboardHttpRateLimit(request(), {
    DASHBOARD_HTTP_LIMITER: {
      async limit(input) {
        receivedKey = input.key;
        return { success: true };
      },
    },
  });

  assert.equal(result, null);
  assert.equal(receivedKey, "ip:203.0.113.10");
});

test("returns 429 with Retry-After when the limit is exceeded", async () => {
  const result = await checkDashboardHttpRateLimit(request(), {
    DASHBOARD_HTTP_LIMITER: { async limit() { return { success: false }; } },
  });

  assert.equal(result.status, 429);
  assert.equal(result.headers.get("Retry-After"), "60");
  assert.equal(result.headers.get("Cache-Control"), "no-store");
});

test("fails closed when the binding is missing", async () => {
  const result = await checkDashboardHttpRateLimit(request(), {});

  assert.equal(result.status, 503);
  assert.equal(result.headers.get("Cache-Control"), "no-store");
});

test("fails closed when the trusted Cloudflare client IP is missing or malformed", async () => {
  const limiter = { async limit() { return { success: true }; } };

  const missing = await checkDashboardHttpRateLimit(request(null), {
    DASHBOARD_HTTP_LIMITER: limiter,
  });
  const malformed = await checkDashboardHttpRateLimit(request("x".repeat(65)), {
    DASHBOARD_HTTP_LIMITER: limiter,
  });

  assert.equal(missing.status, 503);
  assert.equal(malformed.status, 503);
});

test("fails closed when the Cloudflare limiter throws or returns an invalid result", async () => {
  const thrown = await checkDashboardHttpRateLimit(request(), {
    DASHBOARD_HTTP_LIMITER: { async limit() { throw new Error("unavailable"); } },
  });
  const invalid = await checkDashboardHttpRateLimit(request(), {
    DASHBOARD_HTTP_LIMITER: { async limit() { return {}; } },
  });

  assert.equal(thrown.status, 503);
  assert.equal(invalid.status, 503);
});
