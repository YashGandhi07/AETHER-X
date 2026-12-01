import type { Metadata } from "next";

import { BenchmarkCompare } from "@/components/BenchmarkCompare";

export const metadata: Metadata = { title: "Compare experiments" };

export default function CompareBenchmarksPage() {
  return <BenchmarkCompare />;
}
