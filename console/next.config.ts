import type { NextConfig } from "next";

// Rewrites are fixed when `next build` runs, so the image sets GATEWAY_URL at build time.
const gateway = process.env.GATEWAY_URL ?? "http://127.0.0.1:8000";
// React's dev tooling evaluates strings; the production build does not.
const evaluate = process.env.NODE_ENV === "development" ? " 'unsafe-eval'" : "";

const csp = [
  "default-src 'self'",
  "img-src 'self' data:",
  "style-src 'self' 'unsafe-inline'",
  `script-src 'self' 'unsafe-inline'${evaluate}`,
  "connect-src 'self'",
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
].join("; ");

const config: NextConfig = {
  output: "standalone",
  // Compression would hold back the event stream until a block fills.
  compress: false,
  poweredByHeader: false,
  // Only the API routes: /metrics, /healthz and /docs stay on the gateway's own port.
  rewrites: async () => [
    { source: "/api/auth/:path*", destination: `${gateway}/auth/:path*` },
    { source: "/api/me", destination: `${gateway}/me` },
    { source: "/api/meta", destination: `${gateway}/meta` },
    { source: "/api/incidents", destination: `${gateway}/incidents` },
    { source: "/api/incidents/:path*", destination: `${gateway}/incidents/:path*` },
    { source: "/api/stream", destination: `${gateway}/stream` },
    { source: "/api/admin/:path*", destination: `${gateway}/admin/:path*` },
  ],
  headers: async () => [
    {
      source: "/:path*",
      headers: [
        { key: "Content-Security-Policy", value: csp },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "same-origin" },
      ],
    },
  ],
};

export default config;
