"use client";

import { redirect } from "next/navigation";

import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export default function AdminPage() {
  const { user } = useAuth();
  redirect(
    user?.system_role === "regional_admin"
      ? ADMIN_PAGES.users
      : ADMIN_PAGES.organization,
  );
}
