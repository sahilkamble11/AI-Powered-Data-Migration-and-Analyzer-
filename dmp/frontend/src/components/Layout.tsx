import { ArrowRightLeft, Database, History, LayoutDashboard, PlusCircle } from "lucide-react";
import { NavLink, Outlet } from "react-router-dom";
import { cn } from "@/lib/utils";

const nav = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/connections", label: "Connections", icon: Database },
  { to: "/transfers/new", label: "New transfer", icon: PlusCircle },
  { to: "/transfers", label: "Transfer history", icon: History, end: true },
];
export default function Layout() {
  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r bg-card md:flex">
        <div className="flex items-center gap-2 px-5 py-5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground"><ArrowRightLeft className="h-4 w-4" /></div>
          <div className="leading-tight"><div className="text-sm font-semibold">Data Migration</div><div className="text-xs text-muted-foreground">to Databricks</div></div>
        </div>
        <nav className="flex flex-col gap-1 px-3">
          {nav.map(({ to, label, icon: I, end }) => (
            <NavLink key={to} to={to} end={end} className={({ isActive }) => cn("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground", isActive && "bg-accent text-accent-foreground")}>
              <I className="h-4 w-4" />{label}</NavLink>))}
        </nav>
        <div className="mt-auto px-5 py-4 text-xs text-muted-foreground">Sources: MySQL<br />Destination: Databricks</div>
      </aside>
      <main className="min-w-0 flex-1"><div className="mx-auto max-w-6xl p-6 lg:p-8"><Outlet /></div></main>
    </div>
  );
}
export const PageHeader = ({ title, description, actions }: { title: string; description?: string; actions?: React.ReactNode }) => (
  <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
    <div><h1 className="text-2xl font-semibold tracking-tight">{title}</h1>{description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}</div>{actions}
  </div>
);
