import test from "node:test";
import assert from "node:assert/strict";
import { isVirtualInterface, selectLanAddresses } from "../lib/lan-address.mjs";

test("prefers active physical Wi-Fi over a virtual default route", () => {
  const addresses = selectLanAddresses([
    { name: "br-123456789abc", address: "172.16.0.2", active: true, physical: false, wireless: false },
    { name: "wlo1", address: "192.168.18.248", active: true, physical: true, wireless: true },
  ], { iface: "br-123456789abc", src: "172.16.0.2" });
  assert.deepEqual(addresses, ["192.168.18.248"]);
});

test("prefers connected physical Wi-Fi for a phone even when Ethernet owns the default route", () => {
  const addresses = selectLanAddresses([
    { name: "wlo1", address: "192.168.18.248", active: true, physical: true, wireless: true },
    { name: "enp3s0", address: "192.168.18.20", active: true, physical: true, wireless: false },
  ], { iface: "enp3s0", src: "192.168.18.20" });
  assert.deepEqual(addresses, ["192.168.18.248", "192.168.18.20"]);
});

test("prefers Wi-Fi identity even when sysfs cannot confirm the physical device symlink", () => {
  const addresses = selectLanAddresses([
    { name: "enp3s0", address: "172.16.0.2", active: true, physical: true, wireless: false },
    { name: "wlo1", address: "192.168.18.248", active: true, physical: false, wireless: true },
  ], { iface: "enp3s0", src: "172.16.0.2" });
  assert.deepEqual(addresses, ["192.168.18.248", "172.16.0.2"]);
});

test("ignores inactive, loopback, link-local and virtual interfaces when physical LAN exists", () => {
  const addresses = selectLanAddresses([
    { name: "lo", address: "127.0.0.1", active: true, physical: false, wireless: false },
    { name: "wlo1", address: "192.168.18.248", active: true, physical: true, wireless: true },
    { name: "wlan1", address: "169.254.1.2", active: true, physical: true, wireless: true },
    { name: "enp2s0", address: "10.0.0.4", active: false, physical: true, wireless: false },
    { name: "docker0", address: "172.17.0.1", active: true, physical: false, wireless: false },
  ]);
  assert.deepEqual(addresses, ["192.168.18.248"]);
  assert.equal(isVirtualInterface("docker0"), true);
  assert.equal(isVirtualInterface("wlo1"), false);
});

test("returns multiple physical LAN addresses so Next.js can allow all local origins", () => {
  const addresses = selectLanAddresses([
    { name: "wlo1", address: "192.168.18.248", active: true, physical: true, wireless: true },
    { name: "enp3s0", address: "192.168.18.20", active: true, physical: true, wireless: false },
  ]);
  assert.deepEqual(addresses, ["192.168.18.248", "192.168.18.20"]);
});

test("supports a manual override when the requested address is active", () => {
  const entries = [
    { name: "wlo1", address: "192.168.18.248", active: true, physical: true, wireless: true },
    { name: "enp3s0", address: "192.168.18.20", active: true, physical: true, wireless: false },
  ];
  assert.deepEqual(selectLanAddresses(entries, {}, "192.168.18.20"), ["192.168.18.20", "192.168.18.248"]);
  assert.throws(() => selectLanAddresses(entries, {}, "10.1.1.99"), /bukan alamat IPv4 aktif/);
});
