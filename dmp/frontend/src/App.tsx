import { Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import Connections from "./pages/Connections";
import Dashboard from "./pages/Dashboard";
import History from "./pages/History";
import TransferDetail from "./pages/TransferDetail";
import Wizard from "./pages/Wizard";

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="connections" element={<Connections />} />
        <Route path="transfers" element={<History />} />
        <Route path="transfers/new" element={<Wizard />} />
        <Route path="transfers/:id" element={<TransferDetail />} />
        <Route path="*" element={<div className="text-sm text-muted-foreground">Page not found.</div>} />
      </Route>
    </Routes>
  );
}
