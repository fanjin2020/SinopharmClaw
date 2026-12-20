"""生成五库测试矩阵、模拟 CSV 和报告。默认不连接数据库，不读项目凭据。"""

import argparse
import csv
import json
from pathlib import Path

from app.gateway.applications.profile_benchmark import plan, summarize

__all__ = ["plan", "summarize", "fixture", "write_report"]


def fixture(path, rows, width):
    """逐行写入确定性人工数字，不读入或复用任何业务记录。"""
    if not 1 <= rows <= 10_000_000 or not 1 <= width <= 1500:
        raise ValueError("模拟规模或列数超出范围")
    with path.open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["c" + str(i) for i in range(width)])
        for n in range(rows):
            writer.writerow(["" if (n + j) % 137 == 0 else ((n + 1) * (j + 3)) % 100003 - 2000 for j in range(width)])


def write_report(path, rows):
    with (path / "matrix.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (path / "matrix.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf8")
    lines = ["# 外库画像基准计划", "", "以下只核对语句构造。实采量、P95 和扫描量均须由实测补充。", "", "| 数据库 | 编译方言 | 计划行数 | 列数 | 读取策略 | P95 |", "| --- | --- | ---: | ---: | --- | --- |"]
    for item in rows:
        lines.append("| {engine} | {compile_as} | {rows} | {columns} | {method} | 未执行 |".format(**item))
    (path / "matrix.md").write_text("\n".join(lines) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--generate-rows", type=int, default=0)
    parser.add_argument("--width", type=int, default=24)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    cases = plan([10_000, 100_000, 1_000_000, 10_000_000], [1, 8, 24])
    write_report(args.out, cases)
    if args.generate_rows:
        fixture(args.out / f"fixture-{args.generate_rows}-{args.width}.csv", args.generate_rows, args.width)
    print(f"{len(cases)} 组离线测试计划，未连接外库。")


if __name__ == "__main__":
    main()
