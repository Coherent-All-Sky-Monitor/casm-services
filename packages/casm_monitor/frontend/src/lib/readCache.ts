/** Session-memory only. Never persist credentials, mutations, or health verdicts. */
type Pending={request:Promise<unknown>;controller:AbortController;holders:number;pinned:boolean};
export class ReadCache {
  private entries = new Map<string, {data: unknown; at: number; bytes: number}>();
  private pending = new Map<string, Pending>();
  private errors = new Map<string, string>();
  private bytes = 0;
  constructor(private limit = 48, private byteLimit = 192 * 1024 * 1024) {}
  error(key: string) { return this.errors.get(key) ?? ''; }
  /** Whether a read of `key` is running. */
  reading(key: string) { return this.pending.has(key); }
  peek<T>(key: string) {
    const item = this.entries.get(key);
    if (item) { this.entries.delete(key); this.entries.set(key, item); }
    return item as {data: T; at: number} | undefined;
  }
  /** `recordError` false: a failure is not remembered for the key (background reads).
   * Callers of one key share one read. With `signal`, the caller can leave: the
   * read is cancelled (`loader`'s signal) once every caller that joined it has
   * left and none joined without a signal; a cancelled read is not a failure. */
  read<T>(key: string, loader: (signal: AbortSignal) => Promise<T>, maxAge = 0, recordError = true, signal?: AbortSignal): Promise<T> {
    const item = this.peek<T>(key);
    if (item && !this.errors.has(key) && Date.now() - item.at < maxAge) return Promise.resolve(item.data);
    let entry = this.pending.get(key);
    if (!entry) {
      const controller = new AbortController();
      const request = loader(controller.signal).then(data => {
        this.errors.delete(key);
        const bytes = JSON.stringify(data).length * 2;
        this.bytes -= this.entries.get(key)?.bytes ?? 0;
        this.entries.delete(key);
        if (bytes <= this.byteLimit) {
          this.entries.set(key, {data, at: Date.now(), bytes}); this.bytes += bytes;
        }
        while (this.entries.size > this.limit || this.bytes > this.byteLimit) {
          const oldest = this.entries.keys().next().value!;
          this.bytes -= this.entries.get(oldest)!.bytes; this.entries.delete(oldest);
        }
        return data;
      }).catch(error => {
        if (!recordError || controller.signal.aborted) throw error;
        this.errors.delete(key); this.errors.set(key, String(error.message ?? error));
        while(this.errors.size > this.limit)this.errors.delete(this.errors.keys().next().value!);
        throw error;
      }).finally(() => { if (this.pending.get(key) === own) this.pending.delete(key); });
      const own: Pending = {request, controller, holders: 0, pinned: false};
      entry = own; this.pending.set(key, own);
    }
    const shared = entry;
    if (!signal) { shared.pinned = true; return shared.request as Promise<T>; }
    shared.holders++;
    return new Promise<T>((resolve, reject) => {
      const leave = () => {
        if (--shared.holders === 0 && !shared.pinned) {
          shared.controller.abort();
          if (this.pending.get(key) === shared) this.pending.delete(key);
        }
        reject(signal.reason ?? new DOMException('Cancelled', 'AbortError'));
      };
      if (signal.aborted) { leave(); return; }
      signal.addEventListener('abort', leave, {once: true});
      (shared.request as Promise<T>).then(
        value => { signal.removeEventListener('abort', leave); resolve(value); },
        error => { signal.removeEventListener('abort', leave); reject(error); });
    });
  }
}
export const readCache = new ReadCache();
