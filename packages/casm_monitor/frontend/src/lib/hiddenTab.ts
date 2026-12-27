/** Downloads of a tab nobody sees go on for `limitMs`, then rest until it is
 * shown. What an open view wants is fixed while the tab is hidden (new data is
 * read only in a shown one), so they normally end earlier. */
export class HiddenTab {
  private since:number|null=null;
  constructor(private limitMs:number,private now:()=>number=()=>Date.now()){}
  set(hidden:boolean){this.since=hidden?this.since??this.now():null;}
  /** Hidden for too long: nothing new starts. */
  get rests(){return this.since!==null&&this.now()-this.since>=this.limitMs;}
}
