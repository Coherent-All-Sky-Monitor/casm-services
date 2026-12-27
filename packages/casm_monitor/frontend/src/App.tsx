import { type ComponentType, useEffect, useState } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import AlertLine from "./components/AlertLine";
import Header from "./components/Header";
import DiagnosticNav from "./components/DiagnosticNav";
import { type PageName, loadOtherPages, loadPage, loadedPage, reloadWhenServed } from "./pages/parts";
import routes from "./pages/routes.json";

// After the open page's own first requests.
const OTHER_PAGES_DELAY_MS = 2500;

function Page({ name }: { name: PageName }) {
  // Functions in state need the wrapping arrow: React calls a bare one.
  const [Content, setContent] = useState<ComponentType | undefined>(() => loadedPage(name));
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (Content) return;
    let active = true;
    loadPage(name).then(page => { if (active) setContent(() => page); })
      .catch(async () => { if (!await reloadWhenServed() && active) setFailed(true); });
    return () => { active = false; };
  }, [Content, name]);
  if (Content) return <Content />;
  return <p className="muted" role="status">{failed ? "This page did not load. Reload to try again." : "Loading…"}</p>;
}

export default function App() {
  const [Background, setBackground] = useState<ComponentType | null>(null);
  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      import("./components/BackgroundReads").then(m => { if (active) setBackground(() => m.default); }).catch(() => undefined);
      void loadOtherPages();
    }, OTHER_PAGES_DELAY_MS);
    return () => { active = false; window.clearTimeout(timer); };
  }, []);
  return (
    <>
      <Header />
      <AlertLine />
      <DiagnosticNav />
      {Background && <Background />}
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/observation" replace />} />
          {Object.entries(routes).map(([path, name]) => (
            <Route key={path} path={path} element={<Page key={name} name={name as PageName} />} />
          ))}
          <Route path="*" element={<Navigate to="/observation" replace />} />
        </Routes>
      </main>
    </>
  );
}
