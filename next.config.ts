import type { NextConfig } from "next";

// Next.js 16 blocks development assets requested from a different LAN origin
// unless that origin is explicitly allow-listed. The LAN launcher supplies every active physical LAN IP at runtime, so a phone
// can open the dashboard through Wi-Fi even when a VPN/bridge owns the default route.
const allowedDevOrigins = (process.env.NEXBRIDGE_ALLOWED_DEV_ORIGINS ?? "")
  .split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);

const nextConfig: NextConfig = {
  allowedDevOrigins,
};

export default nextConfig;
