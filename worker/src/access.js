const JWKS_CACHE = new Map();
const JWKS_TTL_MS = 5 * 60 * 1000;
const EMAIL_PATTERN = /^[^@\s]{1,64}@[^@\s]{1,255}$/;

function decodeBase64Url(value) {
  if (typeof value !== "string" || !/^[A-Za-z0-9_-]+$/.test(value)) {
    throw new Error("Invalid JWT encoding.");
  }
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}

function decodeJsonSegment(value) {
  return JSON.parse(new TextDecoder().decode(decodeBase64Url(value)));
}

function normalizeTeamDomain(value) {
  if (typeof value !== "string" || !value.trim()) {
    throw new Error("Cloudflare Access team domain is not configured.");
  }
  const candidate = value.trim().replace(/\/$/, "");
  const url = new URL(candidate.includes("://") ? candidate : `https://${candidate}`);
  if (url.protocol !== "https:" || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Cloudflare Access team domain must be an HTTPS origin.");
  }
  return url.origin;
}

async function loadJwks(teamDomain, fetcher, now, forceRefresh = false) {
  const cached = JWKS_CACHE.get(teamDomain);
  if (!forceRefresh && cached && cached.expiresAt > now) return cached.keys;

  const response = await fetcher(`${teamDomain}/cdn-cgi/access/certs`, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error("Cloudflare Access signing keys are unavailable.");
  const payload = await response.json();
  if (!payload || !Array.isArray(payload.keys) || payload.keys.length === 0) {
    throw new Error("Cloudflare Access signing keys are invalid.");
  }
  JWKS_CACHE.set(teamDomain, { keys: payload.keys, expiresAt: now + JWKS_TTL_MS });
  return payload.keys;
}

export async function verifyCloudflareAccessJwt(token, env, fetcher = fetch, nowSeconds = Math.floor(Date.now() / 1000)) {
  if (typeof token !== "string" || token.length < 32 || token.length > 16_384) {
    throw new Error("Cloudflare Access assertion is missing or malformed.");
  }
  if (!env?.CF_ACCESS_AUD || typeof env.CF_ACCESS_AUD !== "string") {
    throw new Error("Cloudflare Access audience is not configured.");
  }

  const teamDomain = normalizeTeamDomain(env.CF_ACCESS_TEAM_DOMAIN);
  const segments = token.split(".");
  if (segments.length !== 3) throw new Error("Cloudflare Access assertion is malformed.");

  const header = decodeJsonSegment(segments[0]);
  const claims = decodeJsonSegment(segments[1]);
  if (header.alg !== "RS256" || typeof header.kid !== "string" || !header.kid) {
    throw new Error("Cloudflare Access signing algorithm or key id is invalid.");
  }
  if (claims.iss !== teamDomain) throw new Error("Cloudflare Access issuer mismatch.");
  const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (!audiences.includes(env.CF_ACCESS_AUD)) throw new Error("Cloudflare Access audience mismatch.");
  if (typeof claims.exp !== "number" || claims.exp <= nowSeconds) throw new Error("Cloudflare Access assertion has expired.");
  if (typeof claims.nbf === "number" && claims.nbf > nowSeconds) throw new Error("Cloudflare Access assertion is not active yet.");
  if (typeof claims.sub !== "string" || !claims.sub) throw new Error("Cloudflare Access subject is missing.");

  const email = typeof claims.email === "string" ? claims.email.trim().toLowerCase() : "";
  if (email.length > 320 || !EMAIL_PATTERN.test(email)) {
    throw new Error("Cloudflare Access email claim is missing or invalid.");
  }

  let keys = await loadJwks(teamDomain, fetcher, nowSeconds * 1000);
  let jwk = keys.find(key => key.kid === header.kid && key.kty === "RSA" && (!key.alg || key.alg === "RS256"));
  // Refresh once on an unknown kid so Cloudflare key rotation does not cause
  // a false rejection until the normal five-minute JWKS cache expires.
  if (!jwk) {
    keys = await loadJwks(teamDomain, fetcher, nowSeconds * 1000, true);
    jwk = keys.find(key => key.kid === header.kid && key.kty === "RSA" && (!key.alg || key.alg === "RS256"));
  }
  if (!jwk) throw new Error("Cloudflare Access signing key was not found.");

  const publicKey = await crypto.subtle.importKey(
    "jwk",
    jwk,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const signingInput = new TextEncoder().encode(`${segments[0]}.${segments[1]}`);
  const signature = decodeBase64Url(segments[2]);
  const valid = await crypto.subtle.verify(
    { name: "RSASSA-PKCS1-v1_5" },
    publicKey,
    signature,
    signingInput,
  );
  if (!valid) throw new Error("Cloudflare Access signature verification failed.");

  return email;
}
