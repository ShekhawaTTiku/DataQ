import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import UploadStep from "../UploadStep";
import type { DatasetUploadResponse } from "../../types";

const MOCK_DATASET: DatasetUploadResponse = {
  dataset_id: "ds-1",
  filename: "orders.csv",
  sheet_name: null,
  row_count: 20,
  col_count: 3,
  overall_null_percentage: 16.67,
  columns: [
    {
      name: "order_id",
      inferred_type: "numeric",
      null_count: 0,
      null_percentage: 0,
      unique_count: 20,
      unique_percentage: 100,
      min_value: 1001,
      max_value: 1020,
    },
    {
      name: "customer_email",
      inferred_type: "text",
      null_count: 10,
      null_percentage: 50,
      unique_count: 9,
      unique_percentage: 90,
      min_value: null,
      max_value: null,
    },
    {
      name: "amount",
      inferred_type: "numeric",
      null_count: 0,
      null_percentage: 0,
      unique_count: 15,
      unique_percentage: 75,
      min_value: 10,
      max_value: 500,
    },
  ],
  preview_rows: [
    { order_id: 1001, customer_email: "alice@acme.com", amount: 150 },
    { order_id: 1002, customer_email: null, amount: 240 },
  ],
};

describe("UploadStep", () => {
  it.each(["csv", "xlsx", "xls", "txt", "json", "xml", "parquet"])("accepts the %s suffix case-insensitively", (suffix) => {
    const onUpload = vi.fn();
    render(<UploadStep dataset={null} error={null} onUpload={onUpload} onContinue={vi.fn()} isUploading={false}/>);
    const picker = screen.getByLabelText("Choose a dataset file");
    expect(picker).toHaveAttribute("accept", ".csv,.xlsx,.xls,.txt,.json,.xml,.parquet");
    const file = new File(["synthetic"], `source.${suffix.toUpperCase()}`);
    fireEvent.change(picker, {target: {files: [file]}});
    expect(onUpload).toHaveBeenCalledWith(file);
  });

  it("rejects an unsupported final suffix and allows a valid retry", () => {
    const onUpload = vi.fn();
    render(<UploadStep dataset={null} error={null} onUpload={onUpload} onContinue={vi.fn()} isUploading={false}/>);
    const picker = screen.getByLabelText("Choose a dataset file");
    fireEvent.change(picker, {target: {files: [new File(["x"], "source.txt.bin")]}});
    expect(screen.getByRole("alert")).toHaveTextContent("Unsupported file format");
    expect(onUpload).not.toHaveBeenCalled();
    fireEvent.change(picker, {target: {files: [new File(["id|value"], "source.txt")]}});
    expect(onUpload).toHaveBeenCalledTimes(1);
  });
  it("rejects a multiple drop, accepts a single retry and locks the target while busy", () => {
    const onUpload = vi.fn();
    const props = { dataset: null, error: null, onUpload, onContinue: vi.fn() };
    const { rerender } = render(<UploadStep {...props} isUploading={false} />);
    const zone = screen.getByRole("region", { name: "Grade your data before you trust it." });
    const file = new File(["a,b"], "test.csv");
    fireEvent.drop(zone, { dataTransfer: { files: [file, file] } });
    expect(screen.getByRole("alert")).toHaveTextContent("Choose one file");
    expect(onUpload).not.toHaveBeenCalled();
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(onUpload).toHaveBeenCalledWith(file);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(<UploadStep {...props} isUploading />);
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(screen.getByRole("button", { name: /Reading file/ })).toBeDisabled();
    expect(onUpload).toHaveBeenCalledTimes(1);
  });

  it("combines profile filters, recovers from no matches and resets the view on sheet change", async () => {
    const user = userEvent.setup();
    const props = { isUploading: false, error: null, onUpload: vi.fn(), onContinue: vi.fn() };
    const { rerender } = render(<UploadStep {...props} dataset={MOCK_DATASET} />);
    const search = screen.getByRole("searchbox");
    const missing = screen.getByLabelText("Missing values only");
    await user.click(missing);
    expect(screen.getByText("1 of 3 columns")).toBeVisible();
    await user.type(search, " ORDER ");
    expect(screen.getByText(/No columns match/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(search).toHaveFocus();
    expect(missing).not.toBeChecked();
    expect(screen.getByText("3 of 3 columns")).toBeVisible();
    await user.type(search, " ORDER ");
    expect(screen.getByText("order_id")).toBeVisible();
    expect(screen.queryByText("customer_email")).not.toBeInTheDocument();
    await user.click(screen.getByText(/Show data preview/));
    expect(await screen.findByRole("region", {name:"Preview rows"})).toBeVisible();
    rerender(<UploadStep {...props} dataset={{ ...MOCK_DATASET, selected_sheet: "Updated" }} />);
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(screen.getByRole("table", {name:"Column profile"})).toBeVisible();
    expect(screen.queryByRole("region", {name:"Preview rows"})).not.toBeInTheDocument();
  });

  it("keeps long profiles keyboard scrollable with an explicit expansion control", async () => {
    const user = userEvent.setup();
    const columns = Array.from({ length: 194 }, (_, i) => ({ ...MOCK_DATASET.columns[0], name: "field_" + i }));
    render(<UploadStep dataset={{ ...MOCK_DATASET, columns, col_count: columns.length }}
      isUploading={false} error={null} onUpload={vi.fn()} onContinue={vi.fn()} />);
    const profiles = screen.getByRole("region", { name: "Column profiles" });
    const toggle = screen.getByRole("button", { name: "Expand all 194 columns" });
    expect(profiles).toHaveAttribute("tabindex", "0");
    expect(toggle).toHaveAttribute("aria-controls", profiles.id);
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(profiles).not.toHaveAttribute("data-bounded");
    await user.click(toggle);
    expect(profiles).toHaveAttribute("data-bounded", "true");
  });
  it.each([
    [/Sales orders/i, "sales_orders.csv"],
    [/Product inventory/i, "inventory.csv"],
  ] as const)("uploads the built-in %s example as a CSV file", async (name, filename) => {
    const user = userEvent.setup();
    const onUpload = vi.fn();
    render(<UploadStep dataset={null} isUploading={false} error={null} onUpload={onUpload} onContinue={vi.fn()} />);
    await user.click(screen.getByRole("button", { name }));
    expect(onUpload).toHaveBeenCalledTimes(1);
    const file = onUpload.mock.calls[0][0];
    expect(file).toBeInstanceOf(File);
    expect(file).toMatchObject({ name: filename, type: "text/csv" });
    expect(file.size).toBeGreaterThan(0);
  });

  it("pairs returned percentages with counts in a column ledger", () => {
    render(
      <UploadStep
        dataset={MOCK_DATASET}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );

    const chart = screen.getByTestId("column-profile-chart");
    expect(chart).toBeInTheDocument();
    expect(within(chart).getByText("order_id")).toBeInTheDocument();
    expect(within(chart).getByText("customer_email")).toBeInTheDocument();
    expect(within(chart).getByText("50.0%")).toBeInTheDocument();
    expect(within(chart).getByText("100.0%")).toBeInTheDocument();
    expect(within(chart).getByText(/1001\s+to\s+1020/)).toBeInTheDocument();

    // The column ledger is visible while raw rows remain private.
    expect(screen.getByRole("table", {name:"Column profile"})).toBeVisible();
    expect(screen.queryByRole("region", {name:"Preview rows"})).not.toBeInTheDocument();
  });

  it("renders 0%, 100%, and null min/max bounds without invalid values", () => {
    render(
      <UploadStep
        dataset={MOCK_DATASET}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );

    const row = screen.getByRole("row", {name:/order_id/});
    expect(row).toHaveTextContent("0 (0.0%)");
    expect(row).toHaveTextContent("20 (100.0%)");
    const email = screen.getByRole("row", {name:/customer_email/});
    expect(email).toHaveTextContent("10 (50.0%)");
    expect(email).not.toHaveTextContent(/null|NaN/);
  });

  it("keeps 10-row data preview collapsed until requested and resets on new dataset", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <UploadStep
        dataset={MOCK_DATASET}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );

    expect(screen.queryByText("alice@acme.com")).not.toBeInTheDocument();

    const toggleBtn = screen.getByText(/Show Data Preview/i);
    expect(toggleBtn.closest("details")).not.toHaveAttribute("open");
    await user.click(toggleBtn);

    expect(toggleBtn.closest("details")).toHaveAttribute("open");
    expect(await screen.findByText("alice@acme.com")).toBeInTheDocument();
    expect(within(screen.getByRole("region",{name:"Preview rows"})).getByRole("table")).toBeVisible();

    rerender(
      <UploadStep
        dataset={{ ...MOCK_DATASET, dataset_id: "ds-2", filename: "next.csv" }}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );

    expect(screen.queryByText("alice@acme.com")).not.toBeInTheDocument();
    expect(screen.getByText(/Show Data Preview/i).closest("details")).not.toHaveAttribute("open");
  });

  it("renders cleanly when dataset has zero columns", () => {
    render(
      <UploadStep
        dataset={{ ...MOCK_DATASET, col_count: 0, columns: [], preview_rows: [] }}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );
    expect(screen.getByTestId("column-profile-chart")).toBeInTheDocument();
  });

  it("hides sheet selector when available_sheets has <= 1 sheet", () => {
    render(
      <UploadStep
        dataset={{
          ...MOCK_DATASET,
          selected_sheet: "OnlySheet",
          available_sheets: [{ name: "OnlySheet", row_count: 20, col_count: 3, is_empty: false }],
          warnings: [],
        }}
        isUploading={false}
        error={null}
        onUpload={vi.fn()}
        onContinue={vi.fn()}
      />
    );

    expect(screen.queryByTestId("sheet-selector")).not.toBeInTheDocument();
    expect(screen.queryByTestId("dataset-warnings")).not.toBeInTheDocument();
  });

  it("renders multi-sheet selector, disables empty sheets, triggers onSelectSheet, and displays warnings", async () => {
    const user = userEvent.setup();
    const onSelectSheet = vi.fn();
    render(
      <UploadStep
        dataset={{
          ...MOCK_DATASET,
          filename: "Data Sample.xlsx",
          sheet_name: "ZMM_PRPO_DATA",
          selected_sheet: "ZMM_PRPO_DATA",
          available_sheets: [
            { name: "ZMM_PRPO_DATA", row_count: 16, col_count: 25, is_empty: false },
            { name: "Power Connection", row_count: 10, col_count: 39, is_empty: false },
            { name: "EmptyTab", row_count: 0, col_count: 0, is_empty: true },
          ],
          warnings: ["Possible 1-column header shift detected on ZMM_PRPO_DATA."],
        }}
        isUploading={false}
        isSwitchingSheet={false}
        error={null}
        onUpload={vi.fn()}
        onSelectSheet={onSelectSheet}
        onContinue={vi.fn()}
      />
    );

    const selector = screen.getByTestId("sheet-selector");
    expect(selector).toBeInTheDocument();
    expect(within(selector).getByRole("radio", { name: /EmptyTab/i })).toBeDisabled();

    const warningsBanner = screen.getByTestId("dataset-warnings");
    expect(warningsBanner).toHaveTextContent(/Possible 1-column header shift detected/i);

    await user.click(within(selector).getByRole("radio", { name: /Power Connection/i }));
    expect(onSelectSheet).toHaveBeenCalledWith("Power Connection");
  });
});
