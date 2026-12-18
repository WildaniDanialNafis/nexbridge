import { existsSync, constants, accessSync } from "node:fs";
import { join } from "node:path";

const root = process.cwd();
const minimumNode = [20, 9, 0];
const currentNode = process.versions.node.split(".").map(Number);
const nodeTooOld = currentNode[0] < minimumNode[0]
  || (currentNode[0] === minimumNode[0] && currentNode[1] < minimumNode[1]);

if (nodeTooOld) {
  console.error(`[NexBridge] Node.js >= ${minimumNode.join(".")} diperlukan; ditemukan ${process.versions.node}.`);
  process.exit(1);
}

const requiredBins = ["next", "eslint"];
if (process.argv.includes("--lan")) requiredBins.push("wrangler");
const missing = [];
for (const bin of requiredBins) {
  const path = join(root, "node_modules", ".bin", bin);
  if (!existsSync(path)) {
    missing.push(bin);
    continue;
  }
  try {
    accessSync(path, constants.X_OK);
  } catch {
    missing.push(`${bin} (not executable)`);
  }
}

if (missing.length) {
  console.error("[NexBridge] Instalasi dependency belum lengkap.");
  console.error(`[NexBridge] Binary yang belum tersedia: ${missing.join(", ")}`);
  console.error("[NexBridge] Jalankan ulang 'npm install' dan tunggu sampai prompt terminal kembali.");
  console.error("[NexBridge] Jangan menekan Ctrl+C sebelum npm selesai.");
  process.exit(1);
}

console.log(`[NexBridge] Dependency check PASS (Node ${process.versions.node}).`);
