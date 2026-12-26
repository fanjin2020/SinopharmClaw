import { usePathname } from "next/navigation";
import {
  createContext,
  type Dispatch,
  useCallback,
  useContext,
  useEffect,
  type ReactNode,
  type SetStateAction,
} from "react";

import { useSidebar } from "@/components/ui/sidebar";
import { useArtifactDrafts } from "@/core/artifacts/draft-context";
import type { ArtifactDraftState } from "@/core/artifacts/editing";
import { useAuth } from "@/core/auth/AuthProvider";
import { useHydrated } from "@/core/use-committed-value";
import { useScopedState } from "@/core/use-scoped-state";
import { env } from "@/env";

export interface ArtifactsContextType {
  artifacts: string[];
  setArtifacts: (artifacts: string[]) => void;

  selectedArtifact: string | null;
  autoSelect: boolean;
  select: (artifact: string, autoSelect?: boolean) => void;
  deselect: () => void;

  open: boolean;
  autoOpen: boolean;
  setOpen: (open: boolean) => void;

  drafts: Record<string, ArtifactDraftState>;
  setDrafts: Dispatch<SetStateAction<Record<string, ArtifactDraftState>>>;
  editingPath: string | null;
  setEditingPath: Dispatch<SetStateAction<string | null>>;
}

const ArtifactsContext = createContext<ArtifactsContextType | undefined>(
  undefined,
);

const ARTIFACTS_STORAGE_PREFIX = "deerflow:artifacts:v1";

type PersistedArtifactsState = {
  artifacts: string[];
  selectedArtifact: string | null;
  open: boolean;
};

function storageKey(pathname: string) {
  return `${ARTIFACTS_STORAGE_PREFIX}:${encodeURIComponent(pathname)}`;
}

function readPersistedState(pathname: string): PersistedArtifactsState | null {
  try {
    const raw = window.sessionStorage.getItem(storageKey(pathname));
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as Partial<PersistedArtifactsState>;
    if (
      !Array.isArray(parsed.artifacts) ||
      !parsed.artifacts.every((artifact) => typeof artifact === "string") ||
      !(
        parsed.selectedArtifact === null ||
        typeof parsed.selectedArtifact === "string"
      ) ||
      typeof parsed.open !== "boolean"
    ) {
      return null;
    }
    return {
      artifacts: parsed.artifacts,
      selectedArtifact: parsed.selectedArtifact,
      open: parsed.open,
    };
  } catch {
    return null;
  }
}

interface ArtifactsProviderProps {
  children: ReactNode;
}

export function ArtifactsProvider({ children }: ArtifactsProviderProps) {
  const { setOpen: setSidebarOpen } = useSidebar();
  const pathname = usePathname();
  const { user } = useAuth();
  const hydrated = useHydrated();
  const scope = hydrated ? pathname : null;
  const [persisted] = useScopedState(scope, () =>
    scope ? readPersistedState(scope) : null,
  );
  const [artifacts, setArtifacts] = useScopedState<string[]>(
    scope,
    persisted?.artifacts ?? [],
  );
  const [selectedArtifact, setSelectedArtifact] = useScopedState<string | null>(
    scope,
    persisted?.selectedArtifact ?? null,
  );
  const [autoSelect, setAutoSelect] = useScopedState(
    scope,
    !persisted?.selectedArtifact,
  );
  const [open, setOpen] = useScopedState(
    scope,
    persisted?.open ?? env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true",
  );
  const [autoOpen, setAutoOpen] = useScopedState(scope, true);
  const [editingPath, setEditingPath] = useScopedState<string | null>(
    scope,
    null,
  );
  const { drafts, setDrafts } = useArtifactDrafts(
    pathname ?? "",
    user?.id ?? null,
  );
  useEffect(() => {
    if (!pathname || !hydrated) {
      return;
    }
    try {
      window.sessionStorage.setItem(
        storageKey(pathname),
        JSON.stringify({ artifacts, selectedArtifact, open }),
      );
    } catch {
      // 浏览器存储器可以被禁用或被完全关闭。面板状态必须持续工作。
    }
  }, [artifacts, hydrated, open, pathname, selectedArtifact]);

  const select = useCallback(
    (artifact: string, autoSelect = false) => {
      setSelectedArtifact(artifact);
      if (env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true") {
        setSidebarOpen(false);
      }
      if (!autoSelect) {
        setAutoSelect(false);
      }
    },
    [setSidebarOpen, setSelectedArtifact, setAutoSelect],
  );

  const deselect = useCallback(() => {
    setSelectedArtifact(null);
    setAutoSelect(true);
    setOpen(false);
  }, [setAutoSelect, setOpen, setSelectedArtifact]);

  const value: ArtifactsContextType = {
    artifacts,
    setArtifacts,

    open,
    autoOpen,
    autoSelect,
    setOpen: (isOpen: boolean) => {
      if (!isOpen && autoOpen) {
        setAutoOpen(false);
        setAutoSelect(false);
      }
      setOpen(isOpen);
    },

    selectedArtifact,
    select,
    deselect,

    drafts,
    setDrafts,
    editingPath,
    setEditingPath,
  };

  return (
    <ArtifactsContext.Provider value={value}>
      {children}
    </ArtifactsContext.Provider>
  );
}

export function useArtifacts() {
  const context = useContext(ArtifactsContext);
  if (context === undefined) {
    throw new Error("useArtifacts must be used within an ArtifactsProvider");
  }
  return context;
}
