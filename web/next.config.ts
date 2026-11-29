import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV === "development";

// The board talks to a backend the auditor names (`?api=`): the laptop on 127.0.0.1 or an HTTPS
// tunnel with a host name not known in advance, so connect-src allows https: and loopback http.
// Documents are shown from blob: URLs (PDF frames, images) and sandboxed srcdoc frames (HTML).
// Next.js inlines its bootstrap scripts, hence 'unsafe-inline' for scripts (no nonce middleware);
// dev mode also needs eval and the HMR websocket.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' blob: data:",
  "media-src 'self' blob:", // task 67: the spoken briefing and announcements play from blob: URLs
  "font-src 'self' data:",
  `connect-src 'self' https: http://127.0.0.1:* http://localhost:*${isDev ? " ws://localhost:* ws://127.0.0.1:*" : ""}`,
  "frame-src 'self' blob:",
  "object-src 'self' blob:",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'self'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "X-Frame-Options", value: "SAMEORIGIN" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(self), geolocation=(), payment=(), usb=()" },
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  cacheComponents: true,
  partialPrefetching: true,
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders },
      // Golden files (synthetic test data) are served inert: an HTML page there runs nothing.
      // Listed last so this CSP replaces the app's for these paths.
      {
        source: "/golden/:path*",
        headers: [
          { key: "Content-Security-Policy", value: "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:" },
        ],
      },
    ];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
