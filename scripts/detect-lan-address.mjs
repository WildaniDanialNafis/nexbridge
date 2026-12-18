#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { selectLanAddresses } from "../lib/lan-address.mjs";

function readText(path) {
  try { return readFileSync(path, "utf8").trim(); } catch { return ""; }
}

function runIp(args) {
  try {
    return execFileSync("ip", args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  } catch {
    throw new Error("Perintah 'ip' gagal. Pastikan iproute2 terpasang: sudo apt install iproute2");
  }
}

const addressOutput = runIp(["-o", "-4", "addr", "show", "scope", "global"]);
const entries = [];
for (const line of addressOutput.split("\n").filter(Boolean)) {
  const match = line.match(/^\s*\d+:\s+([^\s]+)\s+inet\s+([0-9.]+)\//);
  if (!match) continue;
  const name = match[1].split("@")[0];
  const state = readText(`/sys/class/net/${name}/operstate`);
  const carrier = readText(`/sys/class/net/${name}/carrier`);
  const physical = existsSync(`/sys/class/net/${name}/device`);
  const wireless = existsSync(`/sys/class/net/${name}/wireless`)
    || existsSync(`/sys/class/net/${name}/phy80211`)
    || /^(wl|wlan|wifi)/i.test(name);
  entries.push({
    name,
    address: match[2],
    active: (!state || state === "up" || state === "unknown") && carrier !== "0",
    physical,
    wireless,
  });
}

let route = {};
try {
  const routeOutput = runIp(["-4", "route", "get", "1.1.1.1"]);
  route = {
    iface: routeOutput.match(/\bdev\s+(\S+)/)?.[1] ?? "",
    src: routeOutput.match(/\bsrc\s+(\S+)/)?.[1] ?? "",
  };
} catch {
  // A disconnected/default-route-less laptop can still expose an active LAN NIC.
}

const addresses = selectLanAddresses(entries, route, process.env.NEXBRIDGE_LAN_IP_OVERRIDE ?? "");
if (addresses.length === 0) {
  console.error("Tidak ditemukan alamat IPv4 LAN aktif pada interface fisik. Sambungkan laptop ke Wi-Fi/Ethernet, atau periksa ip -o -4 addr show scope global.");
  process.exit(1);
}

if (process.argv.includes("--all")) {
  process.stdout.write(addresses.join(",") + "\n");
} else if (process.argv.includes("--primary")) {
  process.stdout.write(addresses[0] + "\n");
} else {
  process.stdout.write(JSON.stringify({ primary: addresses[0], addresses }) + "\n");
}
