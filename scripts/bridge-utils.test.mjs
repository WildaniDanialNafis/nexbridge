import test from "node:test";
import assert from "node:assert/strict";
import { createRequestId, resolveWebSocketUrl } from "../lib/bridge-utils.mjs";

test("rewrites localhost relay to the host used by the phone", () => {
  assert.equal(
    resolveWebSocketUrl("ws://localhost:8787", { protocol: "http:", hostname: "192.168.18.248" }),
    "ws://192.168.18.248:8787",
  );
});

test("rewrites 127.0.0.1 relay to the host used by the phone", () => {
  assert.equal(
    resolveWebSocketUrl("ws://127.0.0.1:8787/", { protocol: "http:", hostname: "192.168.18.248" }),
    "ws://192.168.18.248:8787",
  );
});

test("keeps a non-loopback relay hostname unchanged", () => {
  assert.equal(
    resolveWebSocketUrl("wss://relay.example.workers.dev", { protocol: "https:", hostname: "app.example.com" }),
    "wss://relay.example.workers.dev",
  );
});

test("upgrades ws to wss when dashboard is served over HTTPS", () => {
  assert.equal(
    resolveWebSocketUrl("ws://relay.example.com:8787", { protocol: "https:", hostname: "app.example.com" }),
    "wss://relay.example.com:8787",
  );
});

test("creates a request ID without crypto.randomUUID", () => {
  const id = createRequestId({});
  assert.match(id, /^req-[a-z0-9]+-[a-z0-9]+$/);
});

test("uses crypto.randomUUID when available", () => {
  assert.equal(createRequestId({ randomUUID: () => "known-id" }), "known-id");
});
