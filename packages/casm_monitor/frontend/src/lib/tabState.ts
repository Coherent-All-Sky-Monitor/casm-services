/** Controls remembered while switching tabs (session memory, not across reloads). */
export const tabSelections=new Map<string,unknown>();

/** The remembered value of `key`, else `initial`, without subscribing. */
export function peekTabState<T>(key:string,initial:T):T{
  return tabSelections.has(key)?tabSelections.get(key) as T:initial;
}
