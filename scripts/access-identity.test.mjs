import test from "node:test";
import assert from "node:assert/strict";
import { generateKeyPairSync, sign } from "node:crypto";
import { verifyCloudflareAccessJwt } from "../worker/src/access.js";
import worker from "../worker/src/index.js";

const TEAM = "https://nexbridge-test.cloudflareaccess.com";
const AUDIENCE = "test-access-application-audience";
const NOW = 1_800_000_000;
const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: "jwk" }), kid: "test-signing-key", alg: "RS256", use: "sig" };
const env = { CF_ACCESS_TEAM_DOMAIN: TEAM, CF_ACCESS_AUD: AUDIENCE };

function base64url(value) {
  return Buffer.from(value).toString("base64url");
}

function makeToken(overrides = {}, signingKey = privateKey) {
  const header = base64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "test-signing-key" }));
  const claims = base64url(JSON.stringify({
    iss: TEAM,
    aud: [AUDIENCE],
    sub: "cloudflare-access-subject",
    email: "Owner@Example.com",
    exp: NOW + 300,
    nbf: NOW - 30,
    ...overrides,
  }));
  const input = `${header}.${claims}`;
  return `${input}.${sign("RSA-SHA256", Buffer.from(input), signingKey).toString("base64url")}`;
}

const fetchJwks = async url => {
  assert.equal(url, `${TEAM}/cdn-cgi/access/certs`);
  return new Response(JSON.stringify({ keys: [jwk] }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};

test("valid Access JWT returns normalized verified email", async () => {
  const email = await verifyCloudflareAccessJwt(makeToken(), env, fetchJwks, NOW);
  assert.equal(email, "owner@example.com");
});

test("wrong Access audience is rejected", async () => {
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken({ aud: ["wrong-audience"] }), env, fetchJwks, NOW),
    /audience mismatch/,
  );
});

test("expired Access JWT is rejected", async () => {
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken({ exp: NOW - 1 }), env, fetchJwks, NOW),
    /expired/,
  );
});

test("not-yet-active Access JWT is rejected", async () => {
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken({ nbf: NOW + 1 }), env, fetchJwks, NOW),
    /not active/,
  );
});

test("invalid signature is rejected", async () => {
  const other = generateKeyPairSync("rsa", { modulusLength: 2048 });
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken({}, other.privateKey), env, fetchJwks, NOW),
    /signature verification failed/,
  );
});

test("missing operator email is rejected", async () => {
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken({ email: undefined }), env, fetchJwks, NOW),
    /email claim is missing or invalid/,
  );
});

test("missing Access audience configuration fails closed", async () => {
  await assert.rejects(
    verifyCloudflareAccessJwt(makeToken(), { CF_ACCESS_TEAM_DOMAIN: TEAM }, fetchJwks, NOW),
    /audience is not configured/,
  );
});


test("Worker rejects Dashboard without Access JWT even when shared Dashboard token is valid", async () => {
  const request = new Request("https://relay.example/ws/device-a?role=dashboard&token=shared-dashboard-token", {
    headers: { Upgrade: "websocket", "X-NexBridge-Verified-Operator": "forged@example.com" },
  });
  const response = await worker.fetch(request, {
    DASHBOARD_TOKEN: "shared-dashboard-token",
    CF_ACCESS_TEAM_DOMAIN: TEAM,
    CF_ACCESS_AUD: AUDIENCE,
    BRIDGE_ROOMS: { idFromName() { throw new Error("Durable Object must not be reached"); } },
  });
  assert.equal(response.status, 401);
});

test("Worker replaces a forged internal identity header with verified Access email", async () => {
  let forwardedRequest;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetchJwks;
  try {
    const request = new Request("https://relay.example/ws/device-b?role=dashboard&token=shared-dashboard-token", {
      headers: {
        Upgrade: "websocket",
        "Cf-Access-Jwt-Assertion": makeToken({
          exp: Math.floor(Date.now() / 1000) + 300,
          nbf: Math.floor(Date.now() / 1000) - 30,
        }),
        "X-NexBridge-Verified-Operator": "forged@example.com",
      },
    });
    const response = await worker.fetch(request, {
      DASHBOARD_TOKEN: "shared-dashboard-token",
      CF_ACCESS_TEAM_DOMAIN: TEAM,
      CF_ACCESS_AUD: AUDIENCE,
      BRIDGE_ROOMS: {
        idFromName() { return "device-b"; },
        get() {
          return {
            async fetch(value) {
              forwardedRequest = value;
              return new Response("accepted", { status: 200 });
            },
          };
        },
      },
    });
    assert.equal(response.status, 200);
    assert.equal(forwardedRequest.headers.get("X-NexBridge-Verified-Operator"), "owner@example.com");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
