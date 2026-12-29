import { useState } from "react";

import { Button } from "@/components/ui/button";

type Basis = "期末在岗人数" | "月均在岗人数";
type Comparison = "同比" | "环比";

// 只练习编写流程，不调用业务接口。练习条件不会进入真实草稿、回归案例或订阅。
export function StudioWalkthrough() {
  const [basis, setBasis] = useState<Basis>();
  const [period, setPeriod] = useState<10 | 11>();
  const [comparison, setComparison] = useState<Comparison>("同比");
  const [draft, setDraft] = useState<Comparison>("同比");
  const [editing, setEditing] = useState(false);
  const next = comparison === "同比" ? "环比" : "同比";

  function restart() {
    setBasis(undefined);
    setPeriod(undefined);
    setComparison("同比");
    setDraft("同比");
    setEditing(false);
  }

  return (
    <details className="rounded-xl border text-sm">
      <summary className="cursor-pointer p-4 font-medium">
        上手练习 · 用一份模拟月报了解编写流程
      </summary>
      <div className="space-y-4 px-4 pb-4">
        <p className="text-muted-foreground">
          仅供练习，不访问数据库、不调用模型、不保存到账号。
        </p>
        <p className="bg-muted rounded-lg p-3">
          按公司制作 11 月人力月报，比较人数与人工成本的同比变化，只列汇总。
        </p>
        <div aria-live="polite" className="space-y-3">
          {!basis ? (
            <>
              <p className="font-medium">人数用哪个口径？</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="outline"
                  type="button"
                  onClick={() => setBasis("期末在岗人数")}
                >
                  期末在岗人数
                </Button>
                <Button
                  variant="outline"
                  type="button"
                  onClick={() => setBasis("月均在岗人数")}
                >
                  月均在岗人数
                </Button>
              </div>
              <p className="text-muted-foreground">
                期末数看月末当天，月均数看整月平均。真实编写时需选择已审核的指标版本。
              </p>
            </>
          ) : !period ? (
            <>
              <p>
                已选{basis}。假设 11 月人工成本尚未结账，最近完整月份是 10 月。
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setPeriod(11)}
                >
                  保留 11 月，标注待结账
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setPeriod(10)}
                >
                  改看完整的 10 月
                </Button>
              </div>
            </>
          ) : (
            <>
              <p className="font-medium">模拟预览 · {period} 月 · 按公司汇总</p>
              <p>
                {basis}与{comparison === "同比" ? "上年同期" : "上月"}
                比较。人工成本
                {period === 11
                  ? "待结账，不补零、不计算变化率"
                  : "可按同一期间对比"}
                。
              </p>
              <p>
                本次试跑用{comparison}，练习草稿默认{draft}。
              </p>
              {editing ? (
                <>
                  <p>
                    改成{next}
                    后保留月份、指标和公司范围。同步更新会同时调整草稿里的比较规则和示例问法。
                  </p>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      onClick={() => {
                        setComparison(next);
                        setEditing(false);
                      }}
                    >
                      只改本次试跑
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => {
                        setComparison(next);
                        setDraft(next);
                        setEditing(false);
                      }}
                    >
                      同步更新练习草稿
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      onClick={() => setEditing(false)}
                    >
                      取消修改
                    </Button>
                  </div>
                </>
              ) : (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setEditing(true)}
                >
                  改成{next}
                </Button>
              )}
            </>
          )}
        </div>
        {basis && (
          <Button variant="ghost" type="button" size="sm" onClick={restart}>
            重新练习
          </Button>
        )}
      </div>
    </details>
  );
}
