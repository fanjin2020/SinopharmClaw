import { afterEach, beforeEach, describe, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

const state = rs.hoisted(() => ({
  result: {
    rows: [] as string[][],
    columnCount: 2,
    limited: false,
    unevenRows: false,
  },
  status: "ready",
  retry: rs.fn(),
}));
rs.mock("@/core/artifacts/use-delimited-preview", () => ({
  useDelimitedPreview: () => state,
}));
import { ArtifactTablePreview } from "@/components/workspace/artifacts/artifact-table-preview";
import { I18nProvider } from "@/core/i18n/context";

function mount() {
  return render(
    <I18nProvider initialLocale="en-US">
      <ArtifactTablePreview
        content="fixture"
        delimiter=","
        truncated={false}
        identity="file-1"
      />
    </I18nProvider>,
  );
}
afterEach(cleanup);
beforeEach(() => {
  state.status = "ready";
  state.result = {
    rows: [
      ["ID", "Note"],
      ["00123", "<script>alert(1)</script>"],
    ],
    columnCount: 2,
    limited: false,
    unevenRows: false,
  };
});

describe("ArtifactTablePreview", () => {
  it("preserves literal data and lets the first row become data", () => {
    const { container } = mount();
    expect(screen.getByRole("columnheader", { name: "ID" })).toBeTruthy();
    expect(screen.getByText("00123")).toBeTruthy();
    expect(container.querySelector("script")).toBeNull();
    fireEvent.click(
      screen.getByRole("checkbox", { name: "First row as header" }),
    );
    expect(screen.getByRole("columnheader", { name: "Column 1" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "ID" })).toBeTruthy();
  });
  it("paginates locally and labels bounded samples honestly", () => {
    state.result.rows = [
      ["ID", "Note"],
      ...Array.from({ length: 202 }, (_, i) => [String(i + 1), "note"]),
    ];
    mount();
    expect(screen.getByText("Preview of first 200 rows")).toBeTruthy();
    expect(screen.getByText("1–50 of preview")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("51–100 of preview")).toBeTruthy();
    expect(screen.getByRole("cell", { name: "51" })).toBeTruthy();
    expect(screen.queryByRole("cell", { name: "1" })).toBeNull();
  });
  it("keeps long fields available without enlarging every row", () => {
    const longText = "first line\n" + "x".repeat(200);
    state.result.rows = [
      ["ID", "Note"],
      ["00123", longText],
    ];
    mount();
    fireEvent.click(
      screen.getByRole("button", { name: "View cell: row 1, column 2" }),
    );
    expect(
      screen.getByRole<HTMLTextAreaElement>("textbox", {
        name: "Cell value",
      }).value,
    ).toBe(longText);
  });
  it("cuts a long cell by code points so an emoji never splits", () => {
    // 120个代码点但121个 UTF -16个单元:单元格
    // 符合并保持其最后一个字符，而不是丢失给一个单位取的切口。
    const fits = `${"a".repeat(118)}😀b`;
    // 122码点:被割去的地块整个"情感"之后，从不在里面。
    const overflows = `${"a".repeat(119)}😀bc`;
    state.result.rows = [
      ["ID", "Note"],
      ["00123", fits],
      ["00456", overflows],
    ];
    mount();
    // 120个代码点在预算范围内:完全没有扩展控制。
    expect(screen.getByRole("cell", { name: fits })).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "View cell: row 1, column 2" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "View cell: row 2, column 2" })
        .textContent,
    ).toBe(`${"a".repeat(119)}😀`);
  });
  it("offers an explicit retry without displaying stale data on failure", () => {
    state.status = "error";
    mount();
    expect(screen.queryByRole("table")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry preview" }));
    expect(state.retry).toHaveBeenCalled();
  });
});
