import { Navigate, Route, Routes } from "react-router-dom";
import AlertLine from "./components/AlertLine";
import Header from "./components/Header";
import DiagnosticNav from "./components/DiagnosticNav";
import OperationsPage from "./pages/OperationsPage";
import ArrayVisibilityPage from "./pages/ArrayVisibilityPage";
import CalibrationComparisonPage from "./pages/CalibrationComparisonPage";
import ReviewPage from "./pages/ReviewPage";
import T1Page from "./pages/T1Page";
import InjectionsPage from './pages/InjectionsPage';
import BeamsPage from './pages/BeamsPage';
import CalibrationWorkspacePage from "./pages/CalibrationWorkspacePage";
import SourceHistoryPage from "./pages/SourceHistoryPage";
import SnapWorkspacePage from "./pages/SnapWorkspacePage";
import SnapSpectraPage from "./pages/SnapSpectraPage";
import TransitPage from "./pages/TransitPage";
import ReadinessPage from "./pages/ReadinessPage";
import CandEventPage from "./pages/CandEventPage";
import CandsPage from "./pages/CandsPage";
import EventsPage from "./pages/EventsPage";
import {useEarlyStripPrefetch} from "./components/vis/useStripWaterfalls";
import { useSnapPrefetch } from "./components/SnapPrefetch";

export default function App() {
  // While no Visibilities page is mounted, idle download of its recent strip views.
  useEarlyStripPrefetch();
  useSnapPrefetch();
  return (
    <>
      <Header />
      <AlertLine />
      <DiagnosticNav />
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/observation" replace />} />
          <Route path="/observation" element={<OperationsPage />} />
          <Route path="/readiness" element={<ReadinessPage />} />
          <Route path="/antennas" element={<SnapWorkspacePage />} />
          <Route path="/snaps" element={<SnapSpectraPage />} />
          <Route path="/vis" element={<ArrayVisibilityPage />} />
          <Route path="/search" element={<T1Page />} />
          <Route path="/injections" element={<InjectionsPage />} />
          <Route path="/beams" element={<BeamsPage />} />
          <Route path="/review" element={<ReviewPage />} />
          <Route path="/sources" element={<SourceHistoryPage />} />
          <Route path="/cal" element={<CalibrationWorkspacePage />} />
          <Route path="/cal/compare" element={<CalibrationComparisonPage />} />
          <Route path="/cal/transit" element={<TransitPage />} />
          <Route path="/cal/:tag" element={<CalibrationWorkspacePage />} />
          <Route path="/cands" element={<CandsPage />} />
          <Route path="/cands/:name" element={<CandEventPage />} />
          <Route path="/events" element={<EventsPage />} />
          <Route path="*" element={<Navigate to="/observation" replace />} />
        </Routes>
      </main>
    </>
  );
}
