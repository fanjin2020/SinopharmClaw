import { Suspense } from "react";

import { AdministrationLayout } from "@/components/workspace/administration/administration-layout";

export default function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <Suspense>
      <AdministrationLayout>{children}</AdministrationLayout>
    </Suspense>
  );
}
