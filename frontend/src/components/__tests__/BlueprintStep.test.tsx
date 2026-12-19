import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import BlueprintStep from "../BlueprintStep";
import type { BlueprintResponse } from "../../types";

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
  overall_strategy: "Balanced enterprise scoring strategy.",
  dimension_rationales: {
    completeness: "Checks missingness.",
    uniqueness: "Checks PK uniqueness.",
    validity: "Checks email and numeric formats.",
    timeliness: "Checks 30-day freshness.",
    consistency: "Checks ship >= order date.",
    accuracy: "Checks amount range.",
  },
  suggested_rules: {
    validity_checks: [
      {
        id: "val_1",
        enabled: true,
        column: "customer_email",
        expected_format: "email",
        description: "Validate customer email format",
      },
    ],
    consistency_rules: [
      {
        id: "con_1",
        enabled: true,
        left_col: "ship_date",
        operator: ">=",
        right_col: "order_date",
        description: "Ship date must be on or after order date",
      },
    ],
    accuracy_rules: [],
  },
};

describe("BlueprintStep", () => {
  it("recovers an invalid total using the original weights without changing the rule choices", async () => {
    const user = userEvent.setup();
    const onWeightsChange = vi.fn();
    const onRulesChange = vi.fn();
    render(<BlueprintStep blueprint={MOCK_BLUEPRINT}
      weights={{ ...MOCK_BLUEPRINT.weights, accuracy: 18 }} rules={MOCK_BLUEPRINT.suggested_rules}
      isScoring={false} error={null} onWeightsChange={onWeightsChange} onRulesChange={onRulesChange}
      onBack={vi.fn()} onRunScore={vi.fn()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Total 108.00%");
    expect(screen.getByText(/Remove 8.00 percentage points/)).toBeVisible();
    expect(screen.getByRole("button", { name: /Run quality checks/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Restore weights" }));
    expect(onWeightsChange).toHaveBeenCalledWith(MOCK_BLUEPRINT.weights);
    expect(onWeightsChange.mock.calls[0][0]).not.toBe(MOCK_BLUEPRINT.weights);
    expect(onRulesChange).not.toHaveBeenCalled();
  });

  it("offers normalization at the scoring action even if all six weights are zero", async () => {
    const user = userEvent.setup();
    const onWeightsChange = vi.fn();
    render(<BlueprintStep blueprint={MOCK_BLUEPRINT}
      weights={{ completeness: 0, uniqueness: 0, validity: 0, timeliness: 0, consistency: 0, accuracy: 0 }}
      rules={MOCK_BLUEPRINT.suggested_rules} isScoring={false} error={null}
      onWeightsChange={onWeightsChange} onRulesChange={vi.fn()} onBack={vi.fn()} onRunScore={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Normalize weights" }));
    const weights = Object.values<number>(onWeightsChange.mock.calls[0][0]);
    expect(weights).toHaveLength(6);
    expect(weights.reduce((sum, value) => sum + value, 0)).toBeCloseTo(100, 6);
  });

  it("keeps suggested rules collapsed by default and opens when clicked", async () => {
    const user = userEvent.setup();
    render(
      <BlueprintStep
        blueprint={MOCK_BLUEPRINT}
        weights={MOCK_BLUEPRINT.weights}
        rules={MOCK_BLUEPRINT.suggested_rules}
        isScoring={false}
        error={null}
        onWeightsChange={vi.fn()}
        onRulesChange={vi.fn()}
        onBack={vi.fn()}
        onRunScore={vi.fn()}
      />
    );

    const toggleBtn = screen.getByText(/Suggested rules/).closest("summary")!;
    expect(toggleBtn.closest("details")).not.toHaveAttribute("open");
    expect(screen.queryByText("Validate customer email format")).not.toBeInTheDocument();
    expect(screen.queryByText("Ship date must be on or after order date")).not.toBeInTheDocument();

    await user.click(toggleBtn);
    expect(toggleBtn.closest("details")).toHaveAttribute("open");
    expect(await screen.findByText("Validate customer email format")).toBeVisible();
    expect(screen.getByText("Ship date must be on or after order date")).toBeInTheDocument();

    await user.click(toggleBtn);
    expect(toggleBtn.closest("details")).not.toHaveAttribute("open");
    await waitFor(() => expect(screen.queryByText("Validate customer email format")).not.toBeInTheDocument());
  });

  it("allows running scoring even while suggested rules remain collapsed", async () => {
    const user = userEvent.setup();
    const onRunScore = vi.fn();
    render(
      <BlueprintStep
        blueprint={MOCK_BLUEPRINT}
        weights={MOCK_BLUEPRINT.weights}
        rules={MOCK_BLUEPRINT.suggested_rules}
        isScoring={false}
        error={null}
        onWeightsChange={vi.fn()}
        onRulesChange={vi.fn()}
        onBack={vi.fn()}
        onRunScore={onRunScore}
      />
    );

    await user.click(screen.getByRole("button", { name: /Run quality checks/i }));
    expect(onRunScore).toHaveBeenCalledTimes(1);
  });
});

it("disables a copied proposal and requires review before scoring", async()=>{
  const user=userEvent.setup(), revise=vi.fn(),run=vi.fn();
  render(<BlueprintStep blueprint={{...MOCK_BLUEPRINT,profile_id:"profile"}}
    columns={["customer_email","ship_date","order_date"]} revise={revise}
    weights={MOCK_BLUEPRINT.weights} rules={MOCK_BLUEPRINT.suggested_rules}
    isScoring={false} error={null} onWeightsChange={vi.fn()} onRulesChange={vi.fn()}
    onBack={vi.fn()} onRunScore={run}/>);
  await user.click(screen.getByText("Rule studio"));
  await user.click(screen.getAllByText("Edit as custom")[0]);
  expect(screen.getByRole("button",{name:/Run quality checks/})).toBeDisabled();
  await user.click(screen.getByText("Cancel changes"));
  expect(screen.getByRole("button",{name:/Run quality checks/})).toBeEnabled();
  await user.click(screen.getAllByText("Edit as custom")[0]);
  await user.selectOptions(screen.getByLabelText("Expected format"),"non_empty_string");
  await user.click(screen.getByText("Apply rule changes"));
  expect(revise.mock.calls[0][0].switches[0]).toEqual({id:"val_1",enabled:false});
  expect(revise.mock.calls[0][0].custom[0]).toMatchObject({source_rule_id:"val_1",expected_format:"non_empty_string"});
  expect(run).not.toHaveBeenCalled();
});
