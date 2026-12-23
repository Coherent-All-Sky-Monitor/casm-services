import { NavLink } from "react-router-dom";
import {useCachedResource} from './CachedResource';

export default function DiagnosticNav() {
  const {data}=useCachedResource<{enabled:boolean}>('/api/beams/config',60000,{maxAge:30000});
  const links = [["/observation", "Overview"], ["/search", "Search (T1)"], ["/injections", "Injections"],
    ["/vis", "Visibilities"], ...(data?.enabled?[["/beams","Beams"]]:[]), ["/snaps", "SNAPs"], ["/sources", "Source history"],
    ["/cands", "Candidates"], ["/cal", "Calibration"]];
  return <nav className="diagnostic-nav" aria-label="Main navigation">{links.map(([to, label]) => <NavLink key={to} to={to}>
    <span>{label}</span>
  </NavLink>)}</nav>;
}
