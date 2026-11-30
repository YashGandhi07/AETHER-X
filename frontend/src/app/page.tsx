import type { Metadata } from "next";

import { LiveDashboard } from "@/components/LiveDashboard";

export const metadata: Metadata = { title: "Dashboard" };

export default function DashboardPage() {
  return <LiveDashboard />;
}
