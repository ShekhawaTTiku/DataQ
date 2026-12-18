import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import * as api from "../api";
import type {
  BlueprintResponse,
  DatasetUploadResponse,
  QualityReportResponse,
} from "../types";

vi.mock("../api", () => ({
  fetchHealth: vi.fn(),
  uploadDataset: vi.fn(),
  selectDatasetSheet: vi.fn(),
  generateBlueprint: vi.fn(),
  runQualityScore: vi.fn(),
}));

const MOCK_UPLOAD: DatasetUploadResponse = {
  dataset_id: "ds-1",
  filename: "orders.csv",
  sheet_name: null,
  row_count: 20,
  col_count: 3,
  overall_null_percentage: 0,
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
      name: "order_date",
      inferred_type: "datetime",
      null_count: 0,
      null_percentage: 0,
      unique_count: 15,
      unique_percentage: 75,
      min_value: "2026-12-01",
      max_value: "2026-12-10",
    },
    {
      name: "amount",
      inferred_type: "numeric",
      null_count: 0,
      null_percentage: 0,
      unique_count: 18,
      unique_percentage: 90,
      min_value: 10,
      max_value: 500,
    },
  ],
  preview_rows: [{ order_id: 1001, order_date: "2026-12-01", amount: 150 }],
};

const MOCK_BLUEPRINT: BlueprintResponse = {
  blueprint_id: "bp-1",
  dataset_id: "ds-1",
  provider_used: "gemini",
  model_used: "gemini-4-hydrogen",
  fallback_triggered: false,
  fallback_reason: null,
  weights: {
    completeness: 20,
    uniqueness: 20,
    validity: 20,
    timeliness: 15,
    consistency: 15,
    accuracy: 10,
  },
  overall_strategy: "Balanced blueprint.",
  dimension_rationales: {
    completeness: "c",
    uniqueness: "u",
    validity: "v",
    timeliness: "t",
    consistency: "co",
    accuracy: "a",
  },
  suggested_rules: {
    validity_checks: [
      {
        id: "val_1",
        enabled: true,
        column: "order_date",
        expected_format: "datetime",
        description: "Validate order date format",
      },
    ],
    consistency_rules: [],
    accuracy_rules: [],
  },
};

const MOCK_REPORT: QualityReportResponse = {
  run_id: "run-1",
  dataset_id: "ds-1",
  blueprint_id: "bp-1",
  overall_score: 95.0,
  health_status: "Excellent",
  dimensions: [
    {
      dimension: "completeness",
      status: "evaluated",
      score: 100,
      configured_weight: 20,
      effective_weight: 20,
      summary: "All cells populated.",
      checked_count: 60,
      failed_count: 0,
      issues: [],
    },
  ],
  column_diagnostics: [],
  provider_used: "gemini",
  model_used: "gemini-4-hydrogen",
  created_at: "2026-12-11T12:00:00Z",
};

describe("App strict step locking and defaults", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: true,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: true,
      groq_model: "openai/gpt-oss-120b",
    });
    vi.mocked(api.uploadDataset).mockResolvedValue(MOCK_UPLOAD);
    vi.mocked(api.generateBlueprint).mockResolvedValue(MOCK_BLUEPRINT);
    vi.mocked(api.runQualityScore).mockResolvedValue(MOCK_REPORT);
  });

  it("preserves the skip link on arrival and moves focus to the profile after upload", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Local mode");
    await user.tab();
    expect(screen.getByRole("link", { name: "Skip to workspace" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: /Sales orders/ }));
    await screen.findByRole("heading", { name: "Dataset profile" });
    expect(screen.getByRole("heading", { name: "Dataset profile" })).toHaveFocus();
    expect(document.title).toBe("Dataset profile | DataGrade");
  });

  it("blocks forward step skipping, defaults primary key to None, and unlocks completed steps for back/forward travel", async () => {
    const user = userEvent.setup();
    render(<App />);

    const step1Btn = () => screen.getByRole("button", { name: /Upload & Profile/i });
    const step2Btn = () => screen.getByRole("button", { name: /Dataset Context/i });
    const step3Btn = () => screen.getByRole("button", { name: /Blueprint Review/i });
    const step4Btn = () => screen.getByRole("button", { name: /Quality Dashboard/i });

    await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());

    // Initial state: only Step 1 enabled
    expect(step1Btn()).toBeEnabled();
    expect(step2Btn()).toBeDisabled();
    expect(step3Btn()).toBeDisabled();
    expect(step4Btn()).toBeDisabled();

    // Upload CSV containing order_id
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const csvFile = new File(["order_id,order_date,amount\n1001,2026-12-01,100"], "orders.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, csvFile);

    await screen.findByTestId("column-profile-chart");

    // Still in Step 1 until user completes Step 1 by clicking Continue
    expect(step2Btn()).toBeDisabled();

    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));

    // Now in Step 2: Step 1 & 2 enabled, Step 3 & 4 disabled
    expect(step1Btn()).toBeEnabled();
    expect(step2Btn()).toBeEnabled();
    expect(step3Btn()).toBeDisabled();
    expect(step4Btn()).toBeDisabled();

    // Verify can go back to Step 1 and come back to Step 2
    await user.click(step1Btn());
    expect(screen.getByTestId("column-profile-chart")).toBeInTheDocument();
    await user.click(step2Btn());

    // Fill compulsory purpose and verify PK defaults strictly to None ("")
    await user.selectOptions(screen.getByLabelText(/1\. Business Domain/i), "Financial Reporting");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "Revenue audit");
    await user.click(screen.getByText("Optional questions"));
    const pkSelect = await screen.findByLabelText(/Primary Key/i) as HTMLSelectElement;
    expect(pkSelect.value).toBe("");

    expect(screen.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    // Generate Blueprint -> moves to Step 3
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/AI Scoring Blueprint Review/i);

    expect(step1Btn()).toBeEnabled();
    expect(step2Btn()).toBeEnabled();
    expect(step3Btn()).toBeEnabled();
    expect(step4Btn()).toBeDisabled();

    // If user jumps back to Step 2 and clears Dataset Purpose, Step 3 locks
    await user.click(step2Btn());
    await user.clear(screen.getByLabelText(/Dataset Purpose/i));
    expect(step3Btn()).toBeDisabled();

    // Restore purpose -> Step 3 unlocks again, then Run Score -> Step 4 unlocks
    await user.selectOptions(screen.getByLabelText(/1\. Business Domain/i), "Financial Reporting");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "Revenue audit");
    expect(step3Btn()).toBeEnabled();
    await user.click(step3Btn());
    await user.click(screen.getByRole("button", { name: /Run quality checks/i }));
    await screen.findByText(/Overall Quality Score/i);

    expect(api.runQualityScore).toHaveBeenCalledWith(
      "ds-1",
      expect.objectContaining({ rules: MOCK_BLUEPRINT.suggested_rules })
    );
    expect(step4Btn()).toBeEnabled();

    await user.click(step3Btn());
    const weight = screen.getByRole("spinbutton", { name: /Completeness weight/i });
    await user.clear(weight);
    expect(step4Btn()).toBeDisabled();
    expect(screen.getByRole("button", { name: /Run quality checks/i })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /Normalize weights/i }));
    expect(screen.getByRole("button", { name: /Run quality checks/i })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: /Run quality checks/i }));
    await screen.findByText(/Overall Quality Score/i);
    // Regenerating blueprint in Step 2 clears stale Step 4 report and locks Step 4 until re-scored
    await user.click(step2Btn());
    await user.type(screen.getByLabelText(/Dataset Purpose/i), " v2");
    expect(step3Btn()).toBeDisabled();
    expect(step4Btn()).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/AI Scoring Blueprint Review/i);
    expect(step4Btn()).toBeDisabled();

    // Re-uploading a new file in Step 1 resets downstream progress back to Step 1
    await user.click(step1Btn());
    vi.mocked(api.uploadDataset).mockResolvedValueOnce({ ...MOCK_UPLOAD, dataset_id: "ds-2" });
    const fileInput2 = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(fileInput2, csvFile);
    await waitFor(() => expect(step2Btn()).toBeDisabled());
    expect(step3Btn()).toBeDisabled();
    expect(step4Btn()).toBeDisabled();
  });

  it("disables top stepper while async requests are in flight and clears stale errors across resets", async () => {
    const user = userEvent.setup();
    let resolveBlueprint!: (value: BlueprintResponse) => void;
    vi.mocked(api.generateBlueprint).mockImplementationOnce(
      () =>
        new Promise<BlueprintResponse>((resolve) => {
          resolveBlueprint = resolve;
        })
    );

    render(<App />);
    const step1Btn = () => screen.getByRole("button", { name: /Upload & Profile/i });
    const step2Btn = () => screen.getByRole("button", { name: /Dataset Context/i });

    await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const csvFile = new File(["order_id,order_date,amount\n1001,2026-12-01,100"], "orders.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, csvFile);
    await screen.findByTestId("column-profile-chart");
    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));

    await user.selectOptions(screen.getByLabelText(/1\. Business Domain/i), "Financial Reporting");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "Audit");
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));

    // While blueprint request is pending, stepper buttons must be disabled
    expect(step1Btn()).toBeDisabled();
    expect(step2Btn()).toBeDisabled();

    // Finish with an error, then jump back to Step 1 and re-upload -> stale planError should clear
    resolveBlueprint(MOCK_BLUEPRINT);
    await screen.findByText(/AI Scoring Blueprint Review/i);

    // Trigger a scoring error on Step 3
    vi.mocked(api.runQualityScore).mockRejectedValueOnce(new Error("Score engine timeout"));
    await user.click(screen.getByRole("button", { name: /Run quality checks/i }));
    await screen.findByText(/Score engine timeout/i);

    // Regenerating blueprint from Step 2 should clear stale scoreError
    await user.click(step2Btn());
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/AI Scoring Blueprint Review/i);
    expect(screen.queryByText(/Score engine timeout/i)).not.toBeInTheDocument();

    // Trigger a blueprint planning error on Step 2, then upload new dataset -> stale planError clears
    await user.click(step2Btn());
    vi.mocked(api.generateBlueprint).mockRejectedValueOnce(new Error("Planner unavailable"));
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/Planner unavailable/i);

    await user.click(step1Btn());
    vi.mocked(api.uploadDataset).mockResolvedValueOnce({ ...MOCK_UPLOAD, dataset_id: "ds-3" });
    const fileInput3 = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(fileInput3, csvFile);
    await screen.findByTestId("column-profile-chart");
    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));
    expect(screen.queryByText(/Planner unavailable/i)).not.toBeInTheDocument();
  });

  it("scrolls to top (0, 0) whenever navigating to a new step", async () => {
    const user = userEvent.setup();
    const scrollSpy = vi.spyOn(window, "scrollTo");

    render(<App />);
    await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());
    expect(scrollSpy).toHaveBeenCalledWith(0, 0);
    scrollSpy.mockClear();

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const csvFile = new File(["order_id,order_date,amount\n1001,2026-12-01,100"], "orders.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, csvFile);
    await screen.findByTestId("column-profile-chart");

    // Moving to Step 2 scrolls to top
    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));
    expect(scrollSpy).toHaveBeenCalledWith(0, 0);
    scrollSpy.mockClear();

    // Moving to Step 3 scrolls to top
    await user.selectOptions(screen.getByLabelText(/1\. Business Domain/i), "Financial Reporting");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "Audit");
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/AI Scoring Blueprint Review/i);
    expect(scrollSpy).toHaveBeenCalledWith(0, 0);
    scrollSpy.mockClear();

    // Moving back to Step 1 via stepper scrolls to top
    await user.click(screen.getByRole("button", { name: /Upload & Profile/i }));
    expect(scrollSpy).toHaveBeenCalledWith(0, 0);
  });

  it("forwards trimmed custom_business_domain (or null when blank) when Other is selected", async () => {
    const user = userEvent.setup();
    render(<App />);
    await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const csvFile = new File(["order_id,order_date,amount\n1001,2026-12-01,100"], "orders.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, csvFile);
    await screen.findByTestId("column-profile-chart");
    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));

    await user.selectOptions(screen.getByLabelText(/Business Domain/i), "Other");
    await user.type(screen.getByLabelText(/Specify Business Domain/i), "   ");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "Audit orders");
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));

    await waitFor(() =>
      expect(api.generateBlueprint).toHaveBeenCalledWith(
        "ds-1",
        expect.objectContaining({
          business_domain: "Other",
          custom_business_domain: null,
        })
      )
    );

    // Non-blank padded custom_business_domain trims cleanly and forwards to both generateBlueprint and runQualityScore
    await user.click(screen.getByRole("button", { name: /Dataset Context/i }));
    const customInput = screen.getByLabelText(/Specify Business Domain/i);
    await user.clear(customInput);
    await user.type(customInput, "  Healthcare Claims  ");
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));

    await waitFor(() =>
      expect(api.generateBlueprint).toHaveBeenLastCalledWith(
        "ds-1",
        expect.objectContaining({
          business_domain: "Other",
          custom_business_domain: "Healthcare Claims",
        })
      )
    );

    await user.click(screen.getByRole("button", { name: /Run quality checks/i }));
    await screen.findByText(/Overall Quality Score/i);
    expect(api.runQualityScore).toHaveBeenLastCalledWith(
      "ds-1",
      expect.objectContaining({
        questionnaire: expect.objectContaining({
          business_domain: "Other",
          custom_business_domain: "Healthcare Claims",
        }),
      })
    );
  });

  it.each(["xlsx", "xls"])("switches %s workbook sheets, locks stepper, and resets downstream steps 2-4", async (format) => {
    const user = userEvent.setup();
    const newProfile = format === "xls";
    vi.mocked(api.uploadDataset).mockResolvedValueOnce({
      ...MOCK_UPLOAD,
      filename: `Data Sample.${format}`,
      profile_id: newProfile ? "profile-a" : undefined,
      sheet_name: "ZMM_PRPO_DATA",
      selected_sheet: "ZMM_PRPO_DATA",
      available_sheets: [
        { name: "ZMM_PRPO_DATA", row_count: 20, col_count: 3, is_empty: false },
        { name: "Power Connection", row_count: 10, col_count: 2, is_empty: false },
      ],
      warnings: ["Possible 1-column header shift detected."],
    });
    vi.mocked(api.selectDatasetSheet).mockResolvedValueOnce({
      ...MOCK_UPLOAD,
      filename: `Data Sample.${format}`,
      profile_id: newProfile ? "profile-b" : undefined,
      sheet_name: "Power Connection",
      selected_sheet: "Power Connection",
      row_count: 10,
      col_count: 2,
      available_sheets: [
        { name: "ZMM_PRPO_DATA", row_count: 20, col_count: 3, is_empty: false },
        { name: "Power Connection", row_count: 10, col_count: 2, is_empty: false },
      ],
      warnings: [],
      columns: [
        {
          name: "Receipt No",
          inferred_type: "numeric",
          null_count: 0,
          null_percentage: 0,
          unique_count: 10,
          unique_percentage: 100,
          min_value: 1,
          max_value: 10,
        },
        {
          name: "Application Date",
          inferred_type: "datetime",
          null_count: 0,
          null_percentage: 0,
          unique_count: 10,
          unique_percentage: 100,
          min_value: "2026-12-01",
          max_value: "2026-12-10",
        },
      ],
    });

    render(<App />);
    await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const xlsxFile = new File(["workbook-bytes"], `Data Sample.${format}`, {
      type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    });
    await user.upload(fileInput, xlsxFile);
    await screen.findByTestId("sheet-selector");

    // Complete Steps 1 -> 2 -> 3 first
    await user.click(screen.getByRole("button", { name: /Continue to Context Questions/i }));
    await user.selectOptions(screen.getByLabelText(/1\. Business Domain/i), "Financial Reporting");
    await user.type(screen.getByLabelText(/Dataset Purpose/i), "First sheet audit");
    await user.click(screen.getByRole("radio", { name: "Plan with a cloud model" }));
    await user.click(screen.getByRole("button", { name: /Generate AI Scoring Blueprint/i }));
    await screen.findByText(/AI Scoring Blueprint Review/i);
    expect(screen.getByRole("button", { name: /Blueprint Review/i })).toBeEnabled();
    if (newProfile) expect(api.generateBlueprint).toHaveBeenCalledWith("ds-1", expect.any(Object), true, "profile-a");

    // Go back to Step 1 and switch sheet -> resets Steps 2-4 and maxReachedStep back to 1
    await user.click(screen.getByRole("button", { name: /Upload & Profile/i }));
    await user.click(screen.getByRole("radio", { name: /Power Connection/i }));

    await waitFor(() => {
      if (newProfile) expect(api.selectDatasetSheet).toHaveBeenCalledWith("ds-1", "Power Connection", "profile-a");
      else expect(api.selectDatasetSheet).toHaveBeenCalledWith("ds-1", "Power Connection");
    });
    expect(screen.getByRole("button", { name: /Dataset Context/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Blueprint Review/i })).toBeDisabled();
    expect(screen.queryByTestId("dataset-warnings")).not.toBeInTheDocument();
  });
});
