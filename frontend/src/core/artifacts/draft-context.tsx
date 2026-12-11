"use client";

import {
  createContext,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useState,
} from "react";

import type { ArtifactDraftState } from "@/core/artifacts/editing";

type Drafts = Record<string, ArtifactDraftState>;
type RouteDrafts = Record<string, Drafts>;
type DraftStore = {
  owner: string | null;
  generation: number;
  routes: RouteDrafts;
};
const EMPTY_DRAFTS: Drafts = {};
const useClientLayoutEffect =
  typeof window === "undefined" ? useEffect : useLayoutEffect;

const ArtifactDraftsContext = createContext<DraftStore | null>(null);
const ArtifactDraftsSetterContext = createContext<Dispatch<
  SetStateAction<DraftStore>
> | null>(null);

// RootLayout 幸存聊天导航和工作空间布局替换。
// 文件机构留在 React 记忆), 从未在浏览器存储或模块缓存中。
export function ArtifactDraftsProvider({ children }: { children: ReactNode }) {
  const [store, setStore] = useState<DraftStore>({
    owner: null,
    generation: 0,
    routes: {},
  });
  const hasUnsavedDrafts = Object.values(store.routes).some((drafts) =>
    Object.values(drafts).some(
      (draft) => draft.draftContent !== draft.baselineContent,
    ),
  );

  useEffect(() => {
    if (!hasUnsavedDrafts) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [hasUnsavedDrafts]);

  return (
    <ArtifactDraftsSetterContext.Provider value={setStore}>
      <ArtifactDraftsContext.Provider value={store}>
        {children}
      </ArtifactDraftsContext.Provider>
    </ArtifactDraftsSetterContext.Provider>
  );
}

// 每 AuthProvider 个(包括登录页)都会在所有
// 者更改时清除草稿，卸载一个认证版式来访问家时会有意保留。
export function useArtifactDraftOwner(owner: string | null | undefined) {
  const setStore = useContext(ArtifactDraftsSetterContext);
  useClientLayoutEffect(() => {
    // 无法获取的认证探针不是登录或账户更改。
    if (owner === undefined) return;
    setStore?.((current) =>
      current.owner === owner
        ? current
        : { owner, generation: current.generation + 1, routes: {} },
    );
  }, [owner, setStore]);
}

export function useArtifactDrafts(pathname: string, owner: string | null) {
  const store = useContext(ArtifactDraftsContext);
  const setStore = useContext(ArtifactDraftsSetterContext);
  if (!store || !setStore) {
    throw new Error("ArtifactsProvider must be inside ArtifactDraftsProvider");
  }
  const generation = store.generation;
  const setDrafts: Dispatch<SetStateAction<Drafts>> = useCallback(
    (update) => {
      setStore((current) => {
        // 账户更改后完成的保存/回放无法将另一个账
        // 户的商店重新与先前所有者的文件内容重集。
        if (current.owner !== owner || current.generation !== generation)
          return current;
        const drafts =
          typeof update === "function"
            ? update(current.routes[pathname] ?? EMPTY_DRAFTS)
            : update;
        return {
          ...current,
          routes: { ...current.routes, [pathname]: drafts },
        };
      });
    },
    [generation, owner, pathname, setStore],
  );
  // 永远不要出出前作的主人草稿，包括前作
  // AuthProvider 的渲染效果会约束新主人。
  return {
    drafts:
      store.owner === owner
        ? (store.routes[pathname] ?? EMPTY_DRAFTS)
        : EMPTY_DRAFTS,
    setDrafts,
  };
}
