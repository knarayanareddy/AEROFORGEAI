import path from "path";
import { createReadStream } from "node:fs";
import { fileURLToPath } from "url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { loadEnv } from "vite";
import type { Connect, Plugin, ProxyOptions } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";
import {
  OCS_MISSING_MESSAGE,
  ocsRequestRelativePath,
  ocsResponseHeaders,
  resolveOcsFile,
  resolveOcsWebDir,
} from "./scripts/ocstudio-web.mjs";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// Bind dev/preview to loopback by default. Extra hostnames (for example a tunnel)
// must be opted in explicitly through VITE_ALLOWED_HOSTS.
const envMode = process.env.NODE_ENV === "production" ? "production" : "development";
const fileEnv = loadEnv(envMode, __dirname, "VITE_");
const extraAllowedHosts = (process.env.VITE_ALLOWED_HOSTS ?? fileEnv.VITE_ALLOWED_HOSTS ?? "")
  .split(",")
  .map((host) => host.trim())
  .filter(Boolean);
const allowedHosts = Array.from(new Set(["localhost", "127.0.0.1", "::1", ...extraAllowedHosts]));

// Serve the optional, gitignored OpenCADStudio web build from /app/ and
// /opencadstudio/ in dev and preview. Missing assets fail with a hint instead
// of falling through to the AeroForge single-page app.
function openCadStudioWebPlugin(): Plugin {
  const ocsDir = resolveOcsWebDir(__dirname);
  const middleware: Connect.NextHandleFunction = (req, res, next) => {
    let pathname: string;
    try {
      pathname = decodeURIComponent(new URL(req.url ?? '/', 'http://127.0.0.1').pathname);
    } catch {
      next();
      return;
    }
    const relative = ocsRequestRelativePath(pathname);
    if (relative === null) {
      next();
      return;
    }
    void resolveOcsFile(ocsDir, relative).then((resolved) => {
      if (!resolved) {
        res.statusCode = 404;
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
        res.end(OCS_MISSING_MESSAGE);
        return;
      }
      res.writeHead(200, ocsResponseHeaders(resolved));
      if (req.method === 'HEAD') {
        res.end();
        return;
      }
      const stream = createReadStream(resolved.file);
      stream.on('error', () => {
        if (!res.headersSent) res.statusCode = 500;
        res.end();
      });
      stream.pipe(res);
    }).catch(() => {
      if (!res.headersSent) {
        res.statusCode = 500;
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
      }
      res.end('OpenCADStudio web build could not be read');
    });
  };
  return {
    name: 'aeroforge-opencadstudio-web',
    configureServer(server) {
      server.middlewares.use(middleware);
    },
    configurePreviewServer(server) {
      server.middlewares.use(middleware);
    },
  };
}

// Same-origin dev proxy for the local loopback job harness. The bearer token is
// injected server-side from the operator's environment; it is never exported to
// the browser bundle and no VITE_-prefixed token variable is read.
const apiTarget = process.env.AEROFORGE_API_TARGET ?? "http://127.0.0.1:8000";
const apiToken = process.env.AEROFORGE_API_TOKEN ?? "";
const apiProxy: Record<string, ProxyOptions> = {
  "/v1": {
    target: apiTarget,
    changeOrigin: true,
    configure: (proxy) => {
      if (!apiToken) {
        proxy.on("proxyReq", (_proxyReq, _req, res) => {
          if (!res.headersSent) {
            res.writeHead(503, { "Content-Type": "application/json" });
            res.end(JSON.stringify({
              error: { status: "runner_unconfigured", detail: "AEROFORGE_API_TOKEN is not set" },
            }));
          }
        });
        return;
      }
      proxy.on("proxyReq", (proxyReq) => {
        proxyReq.setHeader("Authorization", `Bearer ${apiToken}`);
      });
    },
  },
};

const outDir = process.env.AEROFORGE_OUT_DIR || 'dist';

// https://vite.dev/config/
export default defineConfig({
  // Only the non-secret profile flag is exposed to the browser. Tokens remain
  // server-side in the local proxy and are never prefixed with VITE_.
  define: {
    'import.meta.env.AEROFORGE_PROFILE': JSON.stringify(process.env.AEROFORGE_PROFILE ?? 'demo'),
  },
  build: {
    outDir,
    emptyOutDir: true,
  },
  plugins: [openCadStudioWebPlugin(), react(), tailwindcss(), viteSingleFile()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
      "@aeroforge-app": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/App.production.tsx'
          : 'src/App.tsx',
      ),
      "@aeroforge-demo-sections": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/layout/DemoSectionRenderer.production.tsx'
          : 'src/components/layout/DemoSectionRenderer.tsx',
      ),
      "@aeroforge-profile-banner": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/common/ProductionProfileBanner.tsx'
          : 'src/components/common/DemoProfileBanner.tsx',
      ),
      "@aeroforge-provenance": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/common/Provenance.production.tsx'
          : 'src/components/common/Provenance.tsx',
      ),
      "@aeroforge-navbar": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/layout/AeroForgeNavbar.production.tsx'
          : 'src/components/layout/AeroForgeNavbar.tsx',
      ),
      "@aeroforge-sidebar": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/layout/AeroForgeSidebar.production.tsx'
          : 'src/components/layout/AeroForgeSidebar.tsx',
      ),
      "@aeroforge-dashboard": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/dashboard/MissionControlDashboard.production.tsx'
          : 'src/components/dashboard/MissionControlDashboard.tsx',
      ),
      "@aeroforge-wedge": path.resolve(
        __dirname,
        process.env.AEROFORGE_PROFILE === 'production'
          ? 'src/components/phase1/WedgeVerificationPanel.production.tsx'
          : 'src/components/phase1/WedgeVerificationPanel.tsx',
      ),
    },
  },
  server: {
    host: "127.0.0.1",
    allowedHosts,
    proxy: apiProxy,
  },
  preview: {
    host: "127.0.0.1",
    allowedHosts,
    proxy: apiProxy,
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
