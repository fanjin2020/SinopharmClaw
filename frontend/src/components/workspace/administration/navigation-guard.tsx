"use client";

import { createContext, useContext, useEffect } from "react";

type RegisterCheck = (check: () => boolean) => () => void;
export const AdministrationGuard = createContext<RegisterCheck | null>(null);

export function useAdministrationGuard(check: () => boolean) {
  const register = useContext(AdministrationGuard);
  useEffect(() => register?.(check), [register, check]);
}
