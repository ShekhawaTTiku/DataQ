import { useRef, useState } from "react";
import type { BlueprintResponse, ContextQuestionnaire, DimensionKey, DimensionWeights, OfflineReview, SuggestedRules } from "../types";
import { isOfflineBlueprint } from "../offline";
import { OfflineReviewPanel } from "./OfflineReview";
import { Button } from "./ui/Button";
import { Alert, Disclosure, Ledger, RequestError } from "./ui/Controls";
import { useListExpansion } from "./useListExpansion";

import {RuleStudio,type Changes} from "./RuleStudio";
interface BlueprintStepProps {
  columns?:string[];
  revise?:(changes:Changes)=>void;
  invalidate?:()=>void;
  activeOfflineReview?: OfflineReview | null;
  isPreviewing?: boolean;
  previewError?: string | null;
  reviewConfirmed?: boolean;
  onConfirmReview?: (confirmed: boolean) => void;
  onPreviewOffline?: () => void;
  onSwitchBaseline?: () => void;
  questionnaire?: ContextQuestionnaire;
  blueprint: BlueprintResponse;
  weights: DimensionWeights;
  rules: SuggestedRules;
  isScoring: boolean;
  error: string | null;
  onWeightsChange: (next: DimensionWeights) => void;
  onRulesChange: (next: SuggestedRules) => void;
  onBack: () => void;
  onRunScore: () => void;
}

const DIMENSION_LABELS: { key: DimensionKey; label: string }[] = [
  { key: "completeness", label: "Completeness" },
  { key: "uniqueness", label: "Uniqueness" },
  { key: "validity", label: "Validity" },
  { key: "timeliness", label: "Timeliness" },
  { key: "consistency", label: "Consistency" },
  { key: "accuracy", label: "Accuracy" },
];

const GROUPS = [
  { key: "validity_checks", title: "Validity" },
  { key: "consistency_rules", title: "Consistency" },
  { key: "accuracy_rules", title: "Accuracy" },
] as const;

export function ruleLabel(rule: SuggestedRules[keyof SuggestedRules][number]) {
  if ("expected_format" in rule) return rule.column + " is " + rule.expected_format.replace(/_/g, " ");
  if ("left_col" in rule) return [rule.left_col, rule.operator, rule.right_col].join(" ");
  if (rule.rule_type === "range") return rule.column + " (" + (rule.min_val ?? "−∞") + " to " + (rule.max_val ?? "∞") + ")";
  return rule.column + " in " + (rule.allowed_values ?? []).join(", ");
}

export default function BlueprintStep({
  blueprint, questionnaire, columns,revise,invalidate,
  activeOfflineReview = null, isPreviewing = false, previewError = null,
  reviewConfirmed = false, onConfirmReview, onPreviewOffline, onSwitchBaseline,
  weights,
  rules,
  isScoring,
  error,
  onWeightsChange,
  onRulesChange,
  onBack,
  onRunScore,
}: BlueprintStepProps) {
  const [dirty,change]=useState(false);
  const [rulesExpanded, setRulesExpanded] = useState(false);
  const scoreAction = useRef<HTMLButtonElement>(null);
  const totalWeight = Number(
    DIMENSION_LABELS.reduce((acc, d) => acc + (Number(weights[d.key]) || 0), 0).toFixed(2)
  );
  const isSumValid = totalWeight === 100;
  const difference = Math.abs(totalWeight - 100);
  const adjustment = `${totalWeight > 100 ? "Remove" : "Add"} ${difference.toFixed(2)} percentage point${difference === 1 ? "" : "s"}`;
  const edited = DIMENSION_LABELS.some(({key}) => weights[key] !== blueprint.weights[key]);
  const checks = GROUPS.flatMap(({key}) => [...rules[key]]);
  const enabledRules = checks.filter((rule) => rule.enabled).length;
  const local = blueprint.provider_used === "default_fallback";
  const offline = isOfflineBlueprint(blueprint);
  const initialOffline = blueprint.offline_review ?? null;
  const freshOffline = offline && activeOfflineReview && !dirty && !isPreviewing && !previewError
    ? activeOfflineReview
    : null;
  const derivedRuleIds = new Set(
    offline && initialOffline
      ? initialOffline.initial_corrections
          .filter((c) => c.action === "derived_technical_check" && c.rule_id !== null)
          .map((c) => c.rule_id as string)
      : []
  );
  const offlineReady = !offline || Boolean(
    freshOffline &&
    freshOffline.weight_report.is_usable &&
    reviewConfirmed
  );

  const provider = blueprint.template
    ? "Saved template · "+blueprint.template.name+" v"+blueprint.template.version
    : offline
      ? "Planned offline by local Ollama"
      : local
        ? "Planned on this computer"
        : blueprint.provider_used === "gemini"
          ? "Planned by Gemini"
          : "Planned by Groq";
  const ruleCounts: Record<DimensionKey, number> = {
    completeness: 1, uniqueness: 1,
    validity: rules.validity_checks.filter(rule => rule.enabled).length,
    timeliness: questionnaire?.date_column && questionnaire.freshness !== "historical" ? 1 : 0,
    consistency: rules.consistency_rules.filter(rule => rule.enabled).length,
    accuracy: rules.accuracy_rules.filter(rule => rule.enabled).length,
  };
  const view = useListExpansion(checks.length, "rules");
  const handleNormalize = () => {
    const rawTotal = DIMENSION_LABELS.reduce((acc, d) => acc + Math.max(0, weights[d.key]), 0);
    const next = { ...weights };
    if (rawTotal <= 0) {
      const equal = Number((100 / DIMENSION_LABELS.length).toFixed(2));
      for (const d of DIMENSION_LABELS) next[d.key] = equal;
    } else {
      for (const d of DIMENSION_LABELS) {
        next[d.key] = Number(((Math.max(0, weights[d.key]) / rawTotal) * 100).toFixed(2));
      }
    }
    const sum = Object.values(next).reduce((a, b) => a + b, 0);
    const diff = Number((100 - sum).toFixed(2));
    if (diff !== 0) {
      const largest = DIMENSION_LABELS.reduce((a, b) => (next[a.key] >= next[b.key] ? a : b));
      next[largest.key] = Number(Math.max(0, next[largest.key] + diff).toFixed(2));
    }
    onWeightsChange(next);
  };

  const toggleRule = (group: keyof SuggestedRules, id: string) => {
    onRulesChange({
      ...rules,
      [group]: rules[group].map((rule) => rule.id === id ? { ...rule, enabled: !rule.enabled } : rule),
    });
  };

  const setWeight = (key: DimensionKey, value: string) => {
    const next = Math.max(0, Math.min(100, Number(value) || 0));
    onWeightsChange({ ...weights, [key]: Number(next.toFixed(2)) });
  };


  const active = (key:DimensionKey) =>
    freshOffline
      ? !freshOffline.weight_report.unavailable_dimensions.includes(key)
      : key === "validity" || ruleCounts[key] > 0;

  const offlineStatusCell = (key: DimensionKey) => {
    if (!freshOffline) {
      if (key === "validity" && !ruleCounts.validity) return <span className="detail">Automatic (pending)</span>;
      return <span className="number">{ruleCounts[key]}</span>;
    }
    const unavailable = freshOffline.weight_report.unavailable_dimensions.includes(key);
    if (key === "completeness") {
      return unavailable ? <span className="detail">0 · N/A (0 cells)</span> : <span className="number">1</span>;
    }
    if (key === "uniqueness") {
      return unavailable ? <span className="detail">0 · N/A (0 rows)</span> : <span className="number">1</span>;
    }
    if (key === "timeliness") {
      if (unavailable) return <span className="detail">0 · N/A (historical/no date)</span>;
      if (freshOffline.weight_report.timeliness_all_blank) return <span className="detail">1 · All blank (scores 0)</span>;
      return <span className="detail">1 · Active</span>;
    }
    if (key === "validity") {
      if (freshOffline.implicit_validity_active) {
        const autoPrev = freshOffline.previews.filter((p) => p.is_implicit_auto);
        const evalAuto = autoPrev.filter((p) => p.status === "evaluated" && p.checked > 0).length;
        return unavailable
          ? <span className="detail">Auto · 0 eligible (N/A)</span>
          : <span className="detail">Auto · {evalAuto}/{autoPrev.length} evaluable</span>;
      }
      const valIds = new Set(rules.validity_checks.filter((r) => r.enabled).map((r) => r.id));
      const evalVal = freshOffline.previews.filter(
        (p) => !p.is_implicit_auto && valIds.has(p.rule_id) && p.status === "evaluated" && p.checked > 0
      ).length;
      return unavailable
        ? <span className="detail">{ruleCounts.validity} enabled · 0 eligible (N/A)</span>
        : <span className="detail">{ruleCounts.validity} enabled · {evalVal} evaluable</span>;
    }
    const groupKey = key === "consistency" ? "consistency_rules" : "accuracy_rules";
    const enabledIds = new Set(rules[groupKey].filter((r) => r.enabled).map((r) => r.id));
    const evalCount = freshOffline.previews.filter(
      (p) => p.rule_group === groupKey && enabledIds.has(p.rule_id) && p.status === "evaluated" && p.checked > 0
    ).length;
    if (ruleCounts[key] === 0) {
      return <span className="detail">0 · N/A (add in Rule Studio)</span>;
    }
    if (unavailable) {
      return <span className="detail">{ruleCounts[key]} enabled · 0 eligible (N/A)</span>;
    }
    return <span className="detail">{ruleCounts[key]} enabled · {evalCount} evaluable</span>;
  };

  const offlineGapIssues = freshOffline
    ? freshOffline.unresolved_issues.filter((i) =>
        i.code === "technical_coverage_gap" ||
        i.code === "weighted_unavailable_dimension" ||
        i.code === "suspect_comparison_direction" ||
        i.code === "zero_eligible_check"
      )
    : [];
  return (
    <fieldset disabled={isScoring} className="blueprint">
      <legend className="sr-only">Scoring plan</legend>
      <h1 tabIndex={-1}>{blueprint.template?"Template":offline?"Offline AI":local ? "Local" : "AI"} scoring blueprint review</h1>
      <p className="provenance"><strong>{provider}</strong>{!local && <> <span className="data">{blueprint.model_used}</span></>}</p>
      {blueprint.fallback_triggered && blueprint.fallback_reason && (
        <Alert kind="caution"><strong>Planning switched automatically.</strong> {blueprint.fallback_reason}</Alert>
      )}
      <p className="strategy">{blueprint.overall_strategy}</p>
      {offline && (
        <p className="detail offline-scope-note">
          Initial draft strategy and rationales describe the original verified proposal before analyst edits.
        </p>
      )}
      <section className="weights">
        <div className="split">
          <h2 className="title">Dimension weights</h2>
          <Button disabled={!edited} onClick={() => onWeightsChange({...blueprint.weights})}>Restore weights</Button>
        </div>
        <div className="weight-bar" aria-hidden="true">
          {DIMENSION_LABELS.map(({key,label})=><div key={key} className="weight-part" style={{flexGrow:weights[key]}}>
            <span className="weight-caption">
              <span className="weight-name">{label}</span>
              <span className="number">{weights[key]}%</span>
            </span>
            <span className={active(key) ? "weight-fill" : "weight-fill hatch"}/>
          </div>)}
        </div>
        <p className="detail weight-note">
          {offline
            ? freshOffline
              ? freshOffline.weight_report.is_usable
                ? "Hatching marks dimensions with no usable evaluated checks (unavailable for scoring). Their weight is redistributed across assessed dimensions."
                : "Hatching marks dimensions with no usable evaluated checks (unavailable for scoring). No usable weight remains; assign positive weight to an applicable dimension before redistribution."
              : "Applicability is pending preview refresh. Hatching updates once Preview current changes succeeds."
            : "Hatching marks dimensions with no active checks. Only assessed dimensions contribute to the final score."}
        </p>
        <Ledger label="Dimension weights" className="weight-ledger">
          <thead><tr><th scope="col">Dimension</th><th scope="col">Adjust weight</th>
            <th scope="col" className="numeric">Weight</th><th scope="col" className="numeric">Enabled rules</th></tr></thead>
          <tbody>{DIMENSION_LABELS.map(({key,label}) =>
            <tr key={key} className="interactive weight-row">
              <th scope="row">
                <label htmlFor={"weight-" + key}>{label}</label>
                <p className="detail" id={"reason-" + key}>{blueprint.dimension_rationales[key]}</p>
              </th>
              <td><input type="range" min={0} max={100} step={0.01}
                aria-label={label + " weight slider"} aria-valuetext={weights[key] + "%"} value={weights[key]}
                onChange={e => setWeight(key, e.target.value)}/></td>
              <td data-label="Weight">
                <div className="percent">
                  <input id={"weight-" + key} type="number" min={0} max={100} step={0.01}
                    aria-label={label + " weight"} value={weights[key]} aria-describedby={"reason-" + key}
                    onFocus={e=>e.currentTarget.select()} onChange={e => setWeight(key, e.target.value)}/>
                  <span>%</span>
                </div>
              </td>
              <td data-label="Enabled rules" className="numeric">
                {offline ? offlineStatusCell(key) : (key==="validity" && !ruleCounts.validity ? <span className="detail">Automatic</span> : <span className="number">{ruleCounts[key]}</span>)}
              </td>
            </tr>)}</tbody>
          <tfoot className="double-rule"><tr><th scope="row" colSpan={4}>
            <div className="split weight-total">
              <p role="status" aria-atomic="true">Total <span className="number">{totalWeight.toFixed(2)}%</span></p>
              {!isSumValid && <div className="actions">
                <p id="weight-reason" className="detail">{adjustment} to run the checks.</p>
                <Button variant="secondary" onClick={()=>{
                  handleNormalize();
                  requestAnimationFrame(()=>scoreAction.current?.focus());
                }}>Normalize weights</Button>
              </div>}
            </div>
          </th></tr></tfoot>
        </Ledger>
      </section>
      <Disclosure className="rules" disabled={isScoring} onToggle={e=>setRulesExpanded(e.currentTarget.open)}
        title={<><span>Suggested rules (<span className="data">{checks.length}</span>)</span>
          <span className="detail rule-count"><span className="data">{enabledRules}/{checks.length}</span> enabled</span></>}>
        {rulesExpanded && <>
          <p className="detail">{rules.validity_checks.some(rule => rule.enabled)
            ? "Turn off checks that don’t fit this dataset."
            : "Numeric and date columns will receive automatic type checks."}</p>
          {view.toggle}
          {checks.length ? <div {...view.listProps} role="region" aria-label="Suggested rules">
            <Ledger label="Suggested rules" className="rule-ledger">
              <thead><tr><th scope="col">Include</th><th scope="col">Column</th><th scope="col">Rule</th><th scope="col">Dimension</th></tr></thead>
              {GROUPS.map(({key,title})=>rules[key].length ? <tbody key={key}>
                {checks.length > 12 && <tr className="group-heading"><th scope="rowgroup" colSpan={4}>{title}</th></tr>}
                {rules[key].map(rule=><tr className="interactive" key={rule.id}>
                  <td data-label="Include"><label className="check-label">
                    <input type="checkbox" checked={rule.enabled} onChange={()=>toggleRule(key,rule.id)}/>
                    <span className="sr-only">{ruleLabel(rule)}</span>
                  </label></td>
                  <th data-label="Column" scope="row" className="data">{"left_col" in rule ? rule.left_col + ", " + rule.right_col : rule.column}</th>
                  <td data-label="Rule"><span>{rule.description || ruleLabel(rule)}</span>
                    {rule.description && rule.description !== ruleLabel(rule) && <span className="detail rule-test">{ruleLabel(rule)}</span>}
                    {offline && derivedRuleIds.has(rule.id) && <span className="detail rule-test">DataQ-derived technical check</span>}</td>
                  <td data-label="Dimension">{title}</td>
                </tr>)}
              </tbody> : null)}
            </Ledger>
          </div> : <Alert kind="note">The planner didn’t suggest any additional rules.</Alert>}
        </>}
      </Disclosure>
      {offline && freshOffline && (freshOffline.executable_total_count === 0 || offlineGapIssues.length > 0) && (
        <Alert kind={offlineGapIssues.length > 0 ? "caution" : "note"}>
          {freshOffline.executable_total_count === 0 && (
            <span className="detail">
              <strong>0/0 stated executable requirements.</strong> This reflects stated requirements only, not complete dataset or technical coverage.{" "}
            </span>
          )}
          {offlineGapIssues.length > 0 && (
            <span className="detail">
              <strong>{offlineGapIssues.length} review notice(s) flagged</strong> (e.g., technical gaps, unavailable weighted dimensions, zero-eligible checks, or suspect comparison direction). Supply explicit requirements in context or use Rule Studio before confirming.
            </span>
          )}
        </Alert>
      )}
      {columns && revise && blueprint.profile_id && <RuleStudio plan={blueprint} columns={columns} rules={rules}
        valid={isSumValid} dirty={dirty} change={v=>{change(v);invalidate?.()}} apply={revise}/>}
      {offline && initialOffline && onPreviewOffline && onConfirmReview && onSwitchBaseline && (
        <OfflineReviewPanel
          initialReview={initialOffline}
          activeReview={activeOfflineReview}
          currentWeights={weights}
          currentRules={rules}
          isPreviewing={isPreviewing}
          isSumValid={isSumValid}
          studioDirty={dirty}
          previewError={previewError}
          confirmed={reviewConfirmed}
          busy={isScoring}
          onConfirmChange={onConfirmReview}
          onPreview={onPreviewOffline}
          onSwitchBaseline={onSwitchBaseline}
        />
      )}
      {dirty&&<p>Apply or cancel your rule changes before scoring.</p>}
      {blueprint.parent_blueprint_id&&!dirty&&<p role="status">Review the revised checks before running them.</p>}
      {error && <RequestError message={error}>Check your weights and rules before trying again.</RequestError>}
      <div className="split step-actions">
        <Button onClick={onBack}>Back to context</Button>
        <div className="action-dock">
          {!isSumValid ? <span className="detail">Weights must total 100%.</span> :
            offline && !offlineReady ? <span id="offline-confirm-reason" className="detail">Preview and confirm the current offline review to run checks.</span> :
            <span className="detail">DataQ runs these checks locally.</span>}
          <Button ref={scoreAction} variant="primary" onClick={onRunScore} disabled={!isSumValid||dirty||!offlineReady||isPreviewing}
            aria-describedby={!isSumValid ? "weight-reason" : offline && !offlineReady ? "offline-confirm-reason" : undefined} busyLabel={isScoring ? "Scoring dataset…" : undefined}>Run quality checks</Button>
        </div>
      </div>
    </fieldset>
  );
}
