"use client";

import { createContext } from "react";

// 未定义: 公共路线或未知的认证。 null: 已确认已签出。
export const AuthQueryScopeContext = createContext<string | null | undefined>(
  undefined,
);
