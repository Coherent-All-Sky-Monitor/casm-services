import { brotliCompressSync, gzipSync } from "node:zlib";
import type { Plugin } from "vite";

type Chunk = { type: "chunk"; fileName: string; name: string; isDynamicEntry: boolean; imports: string[] };
type Output = Record<string, { type: string } & Partial<Chunk>>;
type Module = { importedIds: readonly string[]; dynamicallyImportedIds: readonly string[]; isEntry: boolean };
type Graph = { ids: Iterable<string>; info: (id: string) => Module | null };

/** The files of each address: its page's part and what that part imports. */
export function pageFiles(bundle: Output, routes: Record<string, string>) {
  const chunks = new Map(Object.values(bundle).filter(c => c.type === "chunk").map(c => [c.fileName!, c as Chunk]));
  const mainFiles = [...chunks.values()].filter(c => !c.isDynamicEntry && ["index", "main"].includes(c.name)).map(c => c.fileName);
  const filesOf = (file: string, found = new Set<string>()) => {
    if (found.has(file) || mainFiles.includes(file)) return found;
    found.add(file);
    for (const next of chunks.get(file)?.imports ?? []) filesOf(next, found);
    return found;
  };
  return Object.fromEntries(Object.entries(routes).map(([path, name]) => {
    const page = [...chunks.values()].find(c => c.isDynamicEntry && c.name === name);
    if (!page) throw new Error(`No separate file for ${name} (${path})`);
    return [path, [...filesOf(page.fileName)].map(f => `/${f}`)];
  }));
}

/** The main script keeps its own code. Code shared by pages goes into two files:
 * `plots`, needed only by pages with waterfalls or spectra, and `common`. One file
 * per shared module would cost a page over ten requests, and a browser runs six
 * at a time. */
export function sharedFiles({ ids, info }: Graph, plotRoots: RegExp) {
  const reach = (from: string, found = new Set<string>()) => {
    if (found.has(from)) return found;
    found.add(from);
    for (const next of info(from)?.importedIds ?? []) reach(next, found);
    return found;
  };
  const all = [...ids];
  const main = new Set(all.filter(id => info(id)?.isEntry).flatMap(id => [...reach(id)]));
  const parts = new Set(all.flatMap(id => [...info(id)?.dynamicallyImportedIds ?? []]));
  const reached = [...parts].map(id => reach(id));
  const plotPages = new Set(reached.filter(set => [...set].some(id => plotRoots.test(id))));
  const files = new Map<string, "main" | "plots" | "common">();
  for (const id of all) {
    // Named too: Rollup would otherwise move what `common` imports out of the main script.
    if (main.has(id)) { if (!info(id)!.isEntry) files.set(id, "main"); continue; }
    if (parts.has(id)) continue;
    const users = reached.filter(set => set.has(id));
    if (users.length < 2) continue;
    files.set(id, users.every(set => plotPages.has(set)) ? "plots" : "common");
  }
  return files;
}

/** Runs in the page before any script: ask for the opened address's files and
 * first replies at once, not one after the other. */
export function openPage(files: Record<string, string[]>, reads: Record<string, string[]>, at: { pathname: string; search: string },
  add: (href: string) => void, read: (url: string) => void) {
  const parts = at.pathname.split("/").filter(Boolean);
  const fits = (path: string) => {
    const want = path.split("/").filter(Boolean);
    return want.length === parts.length && want.every((part, i) => part[0] === ":" || part === parts[i]);
  };
  const path = files[at.pathname] ? at.pathname : Object.keys(files).find(fits) ?? "/observation";
  files[path].forEach(add);
  // A link with a selection opens another view than the plain address.
  if (!at.search) (reads[path] ?? []).forEach(read);
}

/** The first visit downloads the opened page only, asked for at once and compressed once at build time. */
export function firstDownload(routes: Record<string, string>, reads: Record<string, string[]>, plotRoots: RegExp): Plugin {
  let shared: Map<string, string> | undefined;
  return {
    name: "first-download",
    apply: "build",
    enforce: "post",
    config: () => ({
      build: {
        rollupOptions: {
          output: {
            manualChunks(id, { getModuleIds, getModuleInfo }) {
              shared ??= sharedFiles({ ids: getModuleIds(), info: getModuleInfo }, plotRoots);
              return shared.get(id);
            },
          },
        },
      },
    }),
    transformIndexHtml: {
      order: "post",
      handler: (_html, context) => context.bundle ? [{
        tag: "script",
        injectTo: "head-prepend",
        children: `(${openPage})(${JSON.stringify(pageFiles(context.bundle as unknown as Output, routes))},${JSON.stringify(reads)},location,`
          + `function(h){var l=document.createElement("link");l.rel="modulepreload";l.href=h;document.head.appendChild(l)},`
          + `function(u){(window.casmOpening=window.casmOpening||{})[u]=fetch(u)})`,
      }] : [],
    },
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        for (const [file, part] of Object.entries(bundle)) {
          if (!/\.(js|css)$/.test(file)) continue;
          const text = Buffer.from(part.type === "chunk" ? part.code : part.source);
          this.emitFile({ type: "asset", fileName: `${file}.br`, source: brotliCompressSync(text) });
          this.emitFile({ type: "asset", fileName: `${file}.gz`, source: gzipSync(text, { level: 9 }) });
        }
      },
    },
  };
}
