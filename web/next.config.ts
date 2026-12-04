import path from "node:path";
import type { NextConfig } from "next";

/** web/: Next.js App Router client. Presentation only. No policy logic in this app. */
const nextConfig = {
  devIndicators: false,
  agentRules: false,
  experimental: { agentUpgrade: false },
  turbopack: {
    root: path.join(__dirname),
  },
} as NextConfig;

export default nextConfig;
