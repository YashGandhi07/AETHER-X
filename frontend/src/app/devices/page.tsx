import type { Metadata } from "next";

import { DevicesView } from "@/components/DevicesView";

export const metadata: Metadata = { title: "Devices" };

export default function DevicesPage() {
  return <DevicesView />;
}
