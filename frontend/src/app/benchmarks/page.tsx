import type { Metadata } from "next";

import { BenchmarkList } from "@/components/BenchmarkList";

export const metadata: Metadata = { title: "Benchmarks" };

export default function BenchmarksPage() {
  return <BenchmarkList />;
}
