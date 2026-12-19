function rateLimitUnavailableResponse() {
  return new Response("Dashboard rate limiting is unavailable", {
    status: 503,
    headers: { "Cache-Control": "no-store" },
  });
}

export async function checkDashboardHttpRateLimit(request, env) {
  const limiter = env?.DASHBOARD_HTTP_LIMITER;
  const clientIp = request.headers.get("CF-Connecting-IP");

  // CF-Connecting-IP is supplied by Cloudflare at the edge. Never fall back
  // to an untrusted forwarded header or allow requests when the binding fails.
  if (!limiter || typeof limiter.limit !== "function" || !clientIp || clientIp.length > 64) {
    return rateLimitUnavailableResponse();
  }

  let result;
  try {
    result = await limiter.limit({ key: `ip:${clientIp}` });
  } catch {
    return rateLimitUnavailableResponse();
  }

  if (typeof result?.success !== "boolean") return rateLimitUnavailableResponse();
  if (!result.success) {
    return new Response("Too Many Requests", {
      status: 429,
      headers: {
        "Cache-Control": "no-store",
        "Retry-After": "60",
      },
    });
  }

  return null;
}
