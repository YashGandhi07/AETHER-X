import type { Metadata } from "next";

import { TelemetryHistoryView } from "@/components/TelemetryHistoryView";

export const metadata: Metadata = { title: "Telemetry History" };

export default function TelemetryHistoryPage() {
  return <TelemetryHistoryView />;
}
