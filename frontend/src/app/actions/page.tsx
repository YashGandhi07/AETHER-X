import type { Metadata } from "next";

import { ActionsView } from "@/components/ActionsView";

export const metadata: Metadata = { title: "Actions" };

export default function ActionsPage() {
  return <ActionsView />;
}
