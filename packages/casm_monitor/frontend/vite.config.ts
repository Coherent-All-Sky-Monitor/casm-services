import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";
import { firstDownload } from "./firstDownload";
import opening from "./src/pages/opening.json";
import routes from "./src/pages/routes.json";

const MONITOR = "http://127.0.0.1:8061";

type ProxyRequest = { setHeader(name: string, value: string): unknown };
type BrowserRequest = { headers: { origin?: string; host?: string } };

// The monitor refuses cross-origin writes and WebSockets. A page served by this
// dev server is given the monitor's origin; any other origin passes through
// unchanged, so the monitor still refuses a page on another site.
function ownOriginToMonitor(proxyReq: ProxyRequest, req: BrowserRequest) {
  if (req.headers.origin === `http://${req.headers.host}`) {
    proxyReq.setHeader("origin", MONITOR);
  }
}

const toMonitor: ProxyOptions = {
  target: MONITOR,
  changeOrigin: true,
  configure: (proxy) => {
    proxy.on("proxyReq", ownOriginToMonitor);
    proxy.on("proxyReqWs", ownOriginToMonitor);
  },
};

// Components most plot pages share; see sharedFiles in firstDownload.ts.
const PLOT_CODE = /\/components\/(vis\/(useStripWaterfalls|ArrayPlots)|OverviewPlots)\.tsx?$/;

// casm_monitor frontend build config.
// FastAPI serves the packaged assets without Node at runtime.
export default defineConfig({
  plugins: [react(), firstDownload(routes, opening, PLOT_CODE)],
  base: "/",
  build: {
    outDir: "../casm_monitor/web/static",
    emptyOutDir: true,
    // One style sheet in one order: rules of one page override another's by position.
    cssCodeSplit: false,
  },
  server: {
    proxy: {
      "/api": toMonitor,
      "/ws": { ...toMonitor, ws: true },
    },
  },
});
