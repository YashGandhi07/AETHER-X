import type { Metadata } from "next";

import { LiveDashboard } from "@/components/LiveDashboard";

// The root layout's title template applies only to child routes, so the home
// page spells out the full title.
export const metadata: Metadata = { title: { absolute: "Dashboard · NORTHFLINT" } };

export default function DashboardPage() {
  return <LiveDashboard />;
}
