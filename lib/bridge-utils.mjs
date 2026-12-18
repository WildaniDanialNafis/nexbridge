/**
 * Resolve the relay URL in the browser. When the dashboard is opened from
 * another device, rewrite loopback URLs to the hostname used to open the UI.
 * @param {string} configured
 * @param {{ protocol: string, hostname: string } | undefined} pageLocation
 * @returns {string}
 */
export function resolveWebSocketUrl(configured, pageLocation = undefined) {
  const value = String(configured ?? "").trim();
  if (!value) return "";

  try {
    const url = new URL(value);
    const loopbackHosts = new Set(["localhost", "127.0.0.1", "::1"]);
    if (
      pageLocation &&
      loopbackHosts.has(url.hostname) &&
      !loopbackHosts.has(pageLocation.hostname)
    ) {
      url.hostname = pageLocation.hostname;
    }
    // Browsers block insecure WebSockets from HTTPS pages. Match page scheme.
    if (pageLocation?.protocol === "https:" && url.protocol === "ws:") {
      url.protocol = "wss:";
    }
    return url.toString().replace(/\/$/, "");
  } catch {
    return value.replace(/\/$/, "");
  }
}

/**
 * Generate a non-secret protocol correlation ID. Older mobile browsers on
 * plain HTTP LAN origins may not expose crypto.randomUUID().
 * @param {{ randomUUID?: () => string } | undefined} cryptoApi
 * @returns {string}
 */
export function createRequestId(cryptoApi = globalThis.crypto) {
  try {
    if (typeof cryptoApi?.randomUUID === "function") {
      return cryptoApi.randomUUID();
    }
  } catch {
    // Use the fallback below when Web Crypto is unavailable/restricted.
  }
  return `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}
