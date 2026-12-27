import {useEarlyStripPrefetch} from './vis/useStripWaterfalls';
import {useSnapPrefetch} from './SnapPrefetch';
import {CarriedHistory} from './vis/CarriedHistory';

/** Downloads that make other tabs open at once. Loaded after the open page. */
export default function BackgroundReads(){
  // While no Visibilities page is mounted, idle download of its recent strip views.
  useEarlyStripPrefetch();
  useSnapPrefetch();
  // A History window that was left goes on loading.
  return <CarriedHistory/>;
}
