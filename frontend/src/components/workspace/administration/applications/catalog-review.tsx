import { Button } from "@/components/ui/button";
import type { Source } from "@/core/organization/applications";

function date(value: string) {
  return new Date(value).toLocaleString("zh-CN", {
    dateStyle: "short",
    timeStyle: "short",
  });
}

export function CatalogReview({
  source,
  disabled,
  retry,
}: {
  source: Source;
  disabled: boolean;
  retry: () => void;
}) {
  const review = source.review;
  if (!review) return null;
  const seconds = review.remaining_seconds;
  const expired = seconds === 0;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums">
      <span>
        上次核验成功{" "}
        {review.last_success_at ? date(review.last_success_at) : "暂无"}
      </span>
      {seconds !== null && (
        <span className={expired ? "text-destructive" : undefined}>
          {expired
            ? "核验已过期，暂停读取"
            : `核验剩余 ${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分钟`}
        </span>
      )}
      <span className={review.alerting ? "text-destructive" : undefined}>
        连续失败 {review.failures} 次
        {review.category && `（${review.category}）`}
      </span>
      {review.recovered_at && <span>上次恢复 {date(review.recovered_at)}</span>}
      <span className="text-muted-foreground">核验编号 {review.reference}</span>
      {(review.failures > 0 || expired) && (
        <Button size="sm" variant="outline" disabled={disabled} onClick={retry}>
          重试核验
        </Button>
      )}
    </div>
  );
}
