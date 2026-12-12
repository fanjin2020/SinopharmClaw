import { redirect } from "next/navigation";

import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export default function AdminPage() {
  redirect(ADMIN_PAGES.organization);
}
