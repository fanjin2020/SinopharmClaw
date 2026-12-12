"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { Building2, ChevronDown, ChevronRight, Network } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";
import {
  loadOrganizationUnits,
  ORGANIZATION_QUERY_KEY,
  type OrganizationNode,
} from "@/core/organization/api";
import { cn } from "@/lib/utils";

export function OrganizationTree({ viewerId }: { viewerId: string }) {
  return <OrganizationBranch viewerId={viewerId} parentId={null} />;
}

function OrganizationBranch({
  viewerId,
  parentId,
}: {
  viewerId: string;
  parentId: string | null;
}) {
  const { t } = useI18n();
  const text = t.administration.organization;
  const branch = useInfiniteQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "tree", parentId],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      loadOrganizationUnits(parentId, pageParam, signal),
    getNextPageParam: (page) => page.next_offset ?? undefined,
  });
  const statusClass = "text-muted-foreground px-2 py-2 text-sm";
  if (branch.isPending) {
    return (
      <p role="status" className={statusClass}>
        {text.loading}
      </p>
    );
  }
  if (branch.isError && !branch.isFetchNextPageError) {
    return (
      <div className="space-y-2 px-2 py-2">
        <p role="alert" className="text-destructive text-sm">
          {text.failed}
        </p>
        <Button
          size="sm"
          variant="outline"
          disabled={branch.isFetching}
          onClick={() => void branch.refetch()}
        >
          {t.administration.reload}
        </Button>
      </div>
    );
  }
  const nodes = branch.data?.pages.flatMap((page) => page.items) ?? [];
  if (nodes.length === 0) {
    return (
      <p className={statusClass}>
        {parentId === null ? text.empty : text.emptyBranch}
      </p>
    );
  }
  return (
    <ul className={cn("space-y-1", parentId !== null && "ml-4 border-l pl-2")}>
      {nodes.map((node) => (
        <OrganizationTreeNode key={node.id} node={node} viewerId={viewerId} />
      ))}
      {branch.hasNextPage && (
        <li className="space-y-1 px-2 py-1">
          {branch.isFetchNextPageError && (
            <p role="alert" className="text-destructive text-sm">
              {text.failed}
            </p>
          )}
          <Button
            size="sm"
            variant="outline"
            disabled={branch.isFetchingNextPage}
            onClick={() => void branch.fetchNextPage()}
          >
            {text.loadMore}
          </Button>
        </li>
      )}
    </ul>
  );
}

function OrganizationTreeNode({
  node,
  viewerId,
}: {
  node: OrganizationNode;
  viewerId: string;
}) {
  const { t } = useI18n();
  const text = t.administration.organization;
  const [expanded, setExpanded] = useState(false);
  const KindIcon = node.kind === "company" ? Building2 : Network;
  const ToggleIcon = expanded ? ChevronDown : ChevronRight;
  const rowClass =
    "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm";
  const label = (
    <>
      <KindIcon aria-hidden className="text-muted-foreground size-4 shrink-0" />
      <span className="sr-only">
        {node.kind === "company" ? text.company : text.department}
      </span>
      <span className="min-w-0 flex-1 font-medium wrap-break-word">
        {node.name}
      </span>
      <span className="text-muted-foreground max-w-[35%] truncate font-mono text-xs">
        {[node.code, node.set_id].filter(Boolean).join(" · ")}
      </span>
      {!node.active && (
        <span className="text-muted-foreground shrink-0 rounded border px-1.5 text-xs">
          {text.inactive}
        </span>
      )}
    </>
  );
  return (
    <li>
      {node.has_children ? (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          className={cn(
            rowClass,
            "hover:bg-muted focus-visible:ring-ring focus-visible:ring-2",
          )}
        >
          <ToggleIcon aria-hidden className="size-4 shrink-0" />
          {label}
        </button>
      ) : (
        <div className={rowClass}>
          <span aria-hidden className="size-4 shrink-0" />
          {label}
        </div>
      )}
      {node.has_children && expanded && (
        <OrganizationBranch viewerId={viewerId} parentId={node.id} />
      )}
    </li>
  );
}
