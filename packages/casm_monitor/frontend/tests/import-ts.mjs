import {readFileSync,existsSync} from 'node:fs';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import ts from 'typescript';
const require=createRequire(import.meta.url),modules=new Map();
/** A TypeScript module as an importable data URL; `aliases` maps package names
 * to module URLs (a fake 'react' for hook tests), with its own module cache. */
export function tsModule(url,aliases=null,cache=aliases?aliasCache(aliases):modules) {
  if(cache.has(url.href))return cache.get(url.href);
  const text=url.pathname.endsWith('.json')?`export default ${readFileSync(url,'utf8')}`:readFileSync(url,'utf8');
  const js=ts.transpileModule(text,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText
    .replace(/from (['"])([^'"]+)\1/g,(_all,_quote,name)=>{
      if(name.startsWith('node:'))return `from '${name}'`;
      if(!name.startsWith('.'))return `from '${aliases?.[name]??pathToFileURL(require.resolve(name)).href}'`;
      const target=['','.ts','.tsx'].map(ext=>new URL(name+ext,url)).find(existsSync);
      return `from '${tsModule(target,aliases,cache)}'`;
    });
  const result='data:text/javascript;base64,'+Buffer.from(js).toString('base64');cache.set(url.href,result);return result;
}
const aliased=new Map();
function aliasCache(aliases){
  const key=JSON.stringify(aliases);
  if(!aliased.has(key))aliased.set(key,new Map());
  return aliased.get(key);
}
