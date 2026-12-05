import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The Docker image runs the traced server bundle, which keeps the runtime image small.
  output: "standalone",
  poweredByHeader: false,
};

export default nextConfig;
