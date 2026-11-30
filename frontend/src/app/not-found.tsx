import Link from "next/link";

import { EmptyState, PageHeader } from "@/components/ui";

export default function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <EmptyState title="There is nothing at this address.">
        <Link href="/">Back to the dashboard</Link>
      </EmptyState>
    </>
  );
}
