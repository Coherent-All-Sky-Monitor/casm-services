import type {HistoryView} from './historyStrips';

/** What one board of the History window reads: its table, the drawn view, the
 * cursor and speed; `reads`: everything it would download, or its first picture. */
export type HistoryRequest={url:string;view:HistoryView;at:number|undefined;speed:number;reads:'picture'|'all'};

/** The boards of a History window that was closed or left for another monitor
 * page. Their downloads go on quietly (CarriedHistory.tsx), so it is there on return. */
class Carried {
  list:readonly HistoryRequest[]=[];
  private listeners=new Set<()=>void>();
  set(list:readonly HistoryRequest[]){if(!list.length&&!this.list.length)return;this.list=list;this.listeners.forEach(f=>f());}
  done(r:HistoryRequest){this.set(this.list.filter(x=>x!==r));}
  subscribe(f:()=>void){this.listeners.add(f);return()=>{this.listeners.delete(f);};}
}
export const carried=new Carried();
