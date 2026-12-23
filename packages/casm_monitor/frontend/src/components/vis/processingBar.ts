import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {FRINGE_SOURCES} from './processingTitles';
import {nightBlocked} from './nightTemplate';
import {delayBlocked} from './delayModel';
import {skyBlocked} from './skyEvents';

/** The processing bar above the plots, left to right in processing order (night
 * template, then fringe-stopping with its delay model), then the display toggle. */
export const BAR_GROUPS=['Night template','Fringe-stop','Source elevation'] as const;
/** The fringe-stop control's choices; 'Off' is the API's `raw` (titles keep 'Raw'). */
export const FRINGE_CHOICES:[string,string][]=[['raw','Off'],...FRINGE_SOURCES.map(s=>[s,SOURCE_LABELS[s]] as [string,string])];
/** Why each control of the bar does not apply to the view ('' when it does). The
 * fringe-stop control applies everywhere (the Spectrum view included); the delay
 * model needs a fringe-stop source (`reference`). */
export function barReasons(mode:string,view:string,stripPage:boolean,reference='raw'){
  return {night:nightBlocked(mode,view,stripPage),fringe:'',delay:delayBlocked(mode,view,stripPage,reference),sky:skyBlocked(view)};
}
