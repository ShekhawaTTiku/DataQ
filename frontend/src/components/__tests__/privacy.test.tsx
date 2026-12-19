import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import source from "../../../../backend/llm_service.py?raw";
import scoring from "../../../../backend/scoring.py?raw";
import { DimensionDefinitions, PrivacyLedger, sharedFields } from "../Method";
import { dimensionNames } from "../ui/PointStrip";

describe("Planner disclosure", () => {
  it("mirrors every allowlisted field in the server payload", () => {
    const body = source.split("def build_prompt_payload(")[1].split("return payload")[0];
    const keys = (s:string) => Array.from(s.matchAll(/"([a-z_]+)"\s*:/g), m=>m[1]);
    const payload = body.split("payload = {")[1];
    expect(keys(payload)).toEqual(["dataset_summary","row_count","col_count","columns","questionnaire"]);
    expect(keys(payload.split('"dataset_summary": {')[1].split("}")[0])).toEqual(sharedFields.dataset_summary);
    expect(keys(body.split("sanitized_columns = [")[1].split("for col in")[0])).toEqual(sharedFields.columns);
    const answers = body.split("include={")[1].split("}")[0];
    expect(Array.from(answers.matchAll(/"([a-z_]+)"/g), m=>m[1])).toEqual(sharedFields.questionnaire);
    render(<PrivacyLedger/>);
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
    expect(rows.filter(r=>r.textContent?.endsWith("Sent")).map(r=>within(r).getByRole("rowheader").textContent))
      .toEqual(["Row and column counts","Column names and inferred types","Null and unique counts and percentages","Your context answers"]);
    expect(rows.filter(r=>r.textContent?.endsWith("Never sent"))).toHaveLength(4);
    expect(body).not.toMatch(/"(analytics|numeric|bins|outliers|missing_counts|rules|templates|history)"/);
    expect(screen.getByText(/Analytics, outliers/).closest("tr")).toHaveTextContent("Never sent");
  });

  it("describes the same dimensions as the scoring engine", () => {
    render(<DimensionDefinitions/>);
    const headers=screen.getAllByRole("rowheader").map(h=>h.textContent);
    expect(headers).toEqual(Object.values(dimensionNames));
    for (const key of Object.keys(dimensionNames)) expect(scoring).toContain('"' + key + '"');
  });
});
