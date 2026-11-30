import type { Metadata } from "next";

import { BenchmarkDetail } from "@/components/BenchmarkDetail";

export const metadata: Metadata = { title: "Experiment" };

export default function BenchmarkDetailPage() {
  return <BenchmarkDetail />;
}
