import { AdministrationLayout } from "@/components/workspace/administration/administration-layout";

export default function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return <AdministrationLayout>{children}</AdministrationLayout>;
}
