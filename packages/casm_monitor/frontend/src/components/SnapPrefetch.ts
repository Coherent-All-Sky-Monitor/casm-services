import {useEffect} from 'react';
import {useLocation} from 'react-router-dom';
import {api} from './Workspace';
import {readCache} from '../lib/readCache';
import {LIVE_SPECTRA_URL, prefetchAllowed} from '../lib/snapLiveSpectra';

// After the open tab's own first reads; idle callbacks then wait for a quiet main thread.
const PREFETCH_DELAY_MS = 5000;
let started = false;

/** Once per page load, read the SNAPs tab's live spectra into the session read
 * cache (one request, ~0.7 MB gzip, ~4.4 MB cache estimate) so that tab opens
 * with data and then revalidates. A failed prefetch leaves no error behind.
 */
export function useSnapPrefetch() {
  const {pathname} = useLocation();
  useEffect(() => {
    const connection = (navigator as Navigator & {connection?: {saveData?: boolean; effectiveType?: string}}).connection;
    if (started || !prefetchAllowed(pathname, connection)) return;
    let idle = 0;
    const run = () => {
      if (started || document.hidden || readCache.peek(LIVE_SPECTRA_URL)) return;
      started = true;
      // api() shares an in-flight GET, so opening SNAPs now joins this request.
      api(LIVE_SPECTRA_URL).then(data => {
        if (!readCache.peek(LIVE_SPECTRA_URL)) void readCache.read(LIVE_SPECTRA_URL, async () => data, 0);
      }).catch(() => undefined);
    };
    const timer = window.setTimeout(() => {
      if ('requestIdleCallback' in window) idle = window.requestIdleCallback(run, {timeout: 5000});
      else run();
    }, PREFETCH_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      if (idle && 'cancelIdleCallback' in window) window.cancelIdleCallback(idle);
    };
  }, [pathname]);
}
