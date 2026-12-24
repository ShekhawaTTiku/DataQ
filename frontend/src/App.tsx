import {HistoryView} from "./components/HistoryView";
import type {Choice} from "./components/TemplatePicker";
import { useEffect, useRef, useState } from "react";
import { Button } from "./components/ui/Button";
import { Alert, Dialog } from "./components/ui/Controls";
import { FileContext } from "./components/ui/FileContext";
import { StepBar, STEPS } from "./components/ui/StepBar";
import { travel } from "./components/ui/motion";
import { HelpContent } from "./components/Method";
import "./components/ui/ui.css";
import "./components/results.css";
import "./components/planning.css";
import "./components/upload.css";
import "./shell.css";
import mark from "./dataq.svg";
import {
  post,
  datasetPath,
  fetchHealth,
  generateBlueprint,
  generateOfflineBlueprint,
  previewOfflineBlueprint,
  runQualityScore,
  selectDatasetSheet,
  uploadDataset,
} from "./api";
import {
  isOfflineBlueprint,
  validateOfflineBlueprintResponse,
  validateOfflineReview,
  validateOfflineScoreResponse,
  type PlanningMode,
} from "./offline";
import BlueprintStep from "./components/BlueprintStep";
import ContextStep from "./components/ContextStep";
import DashboardStep from "./components/DashboardStep";
import UploadStep from "./components/UploadStep";
import type {
  BlueprintResponse,
  ContextQuestionnaire,
  DatasetUploadResponse,
  DimensionWeights,
  HealthResponse,
  OfflineReview,
  QualityReportResponse,
  SuggestedRules,
} from "./types";

const INITIAL_QUESTIONNAIRE: ContextQuestionnaire = {
  business_domain: "",
  custom_business_domain: null,
  business_purpose: "",
  primary_key_column: null,
  date_column: null,
  freshness: "historical",
  critical_rules_notes: null,
};

export default function App() {
  const [history,browse]=useState(false);
  const historyButton=useRef<HTMLButtonElement>(null);
  const scroll=useRef(0);
  const [step, setStep] = useState<number>(1);
  const navigate = (next: number) => {
    if (step !== next) void travel("m4", () => setStep(next), next < step);
  };
  const [maxReachedStep, setMaxReachedStep] = useState<number>(1);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const [dataset, setDataset] = useState<DatasetUploadResponse | null>(null);
  const [questionnaire, setQuestionnaire] = useState<ContextQuestionnaire>(INITIAL_QUESTIONNAIRE);
  const [before,setBefore]=useState<ContextQuestionnaire>();
  const [choice,pick]=useState<Choice>();
  const [useCloud, setUseCloud] = useState(false);
  const [planningMode, setPlanningMode] = useState<PlanningMode>("local");
  const [plannedContext, setPlannedContext] = useState<string | null>(null);
  const [blueprint, setBlueprint] = useState<BlueprintResponse | null>(null);
  const [editedWeights, setEditedWeights] = useState<DimensionWeights | null>(null);
  const [editedRules, setEditedRules] = useState<SuggestedRules | null>(null);
  const [activeOfflineReview, setActiveOfflineReview] = useState<OfflineReview | null>(null);
  const [isPreviewing, setIsPreviewing] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [reviewConfirmed, setReviewConfirmed] = useState(false);
  const [report, setOriginal] = useState<QualityReportResponse | null>(null);
  const [cleaned, setCleaned] = useState<QualityReportResponse | null>(null);
  const [isCleaning, setIsCleaning] = useState(false);
  const setReport = (next: QualityReportResponse | null) => {
    setOriginal(next);
    setCleaned(null);
  };

  const [isUploading, setIsUploading] = useState(false);
  const [isSwitchingSheet, setIsSwitchingSheet] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [isPlanning, setIsPlanning] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const [isScoring, setIsScoring] = useState(false);
  const [scoreError, setScoreError] = useState<string | null>(null);

  const dataGen = useRef(0);
  const planGen = useRef(0);
  const reviewGen = useRef(0);
  const scoreGen = useRef(0);
  const planCtrl = useRef<AbortController | null>(null);
  const reviewCtrl = useRef<AbortController | null>(null);
  const scoreCtrl = useRef<AbortController | null>(null);

  const cancelScore = () => {
    scoreGen.current += 1;
    scoreCtrl.current?.abort();
    scoreCtrl.current = null;
    setIsScoring(false);
  };
  const cancelReview = () => {
    reviewGen.current += 1;
    reviewCtrl.current?.abort();
    reviewCtrl.current = null;
    setIsPreviewing(false);
    cancelScore();
  };
  const cancelPlan = () => {
    planGen.current += 1;
    planCtrl.current?.abort();
    planCtrl.current = null;
    setIsPlanning(false);
    cancelReview();
  };
  useEffect(() => () => {
    planCtrl.current?.abort();
    reviewCtrl.current?.abort();
    scoreCtrl.current?.abort();
  }, []);

  const workspace = useRef<HTMLElement>(null);
  const previousPage = useRef({ step, dataset });
  useEffect(() => {
    window.scrollTo(0, 0);
    if (previousPage.current.step === step && previousPage.current.dataset === dataset) return;
    previousPage.current = { step, dataset };
    workspace.current?.querySelector("h1")?.focus({ preventScroll: true });
  }, [step, dataset]);

  useEffect(() => {
    const page = step === 1 && dataset ? "Dataset profile" : STEPS[step - 1].title;
    document.title = `${page} | DataQ`;
  }, [step, dataset]);

  useEffect(() => {
    let active = true;
    fetchHealth()
      .then((res) => {
        if (active) {
          setHealth(res);
          setHealthError(null);
        }
      })
      .catch((err) => {
        if (active) {
          setHealthError(err instanceof Error ? err.message : "Backend unreachable");
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const applyNewProfileState = (res: DatasetUploadResponse) => {
    cancelPlan();
    setDataset(res);
    setBefore(undefined);pick(undefined);
    setUseCloud(false);
    setPlanningMode("local");
    setMaxReachedStep(1);
    setStep(1);
    setBlueprint(null);
    setEditedWeights(null);
    setEditedRules(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setPreviewError(null);
    setPlanError(null);
    setScoreError(null);
    setReport(null);

    setPlannedContext(null);
    setQuestionnaire(INITIAL_QUESTIONNAIRE);
  };

  const handleUpload = async (file: File) => {
    const myGen = ++dataGen.current;
    cancelPlan();
    setUploadError(null);
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setIsUploading(true);
    try {
      const res = await uploadDataset(file);
      if (myGen !== dataGen.current) return;
      if (dataset) applyNewProfileState(res);
      else await travel("m3", () => {
        if (myGen !== dataGen.current) return;
        applyNewProfileState(res);
        setIsUploading(false);
      });
    } catch (err) {
      if (myGen !== dataGen.current) return;
      setUploadError(err instanceof Error ? err.message : "Failed to upload file.");
    } finally {
      if (myGen === dataGen.current) setIsUploading(false);
    }
  };

  const handleSelectSheet = async (sheetName: string) => {
    if (!dataset) return;
    const myGen = ++dataGen.current;
    cancelPlan();
    setUploadError(null);
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setIsSwitchingSheet(true);
    try {
      const res = dataset.profile_id
        ? await selectDatasetSheet(dataset.dataset_id, sheetName, dataset.profile_id)
        : await selectDatasetSheet(dataset.dataset_id, sheetName);
      if (myGen !== dataGen.current) return;
      applyNewProfileState(res);
    } catch (err) {
      if (myGen !== dataGen.current) return;
      setUploadError(err instanceof Error ? err.message : "Failed to switch worksheet.");
    } finally {
      if (myGen === dataGen.current) setIsSwitchingSheet(false);
    }
  };

  const getNormalizedQuestionnaire = (): ContextQuestionnaire => ({
    ...questionnaire,
    business_purpose: questionnaire.business_purpose.trim(),
    critical_rules_notes: questionnaire.critical_rules_notes?.trim() || null,
    custom_business_domain:
      questionnaire.business_domain === "Other" && questionnaire.custom_business_domain?.trim()
        ? questionnaire.custom_business_domain.trim()
        : null,
  });

  const cloudAvailable = Boolean(health?.gemini_configured || health?.groq_configured);
  const offlineAvailable = Boolean(health?.offline_ai_enabled && dataset?.profile_id);
  const cloudEnabled = cloudAvailable && useCloud && planningMode === "cloud";
  const offlineEnabled = offlineAvailable && planningMode === "offline";
  const contextKey = JSON.stringify([getNormalizedQuestionnaire(), cloudEnabled, offlineEnabled, dataset?.profile_id, !!before, choice?.match.template.template_id, choice?.match.template.version, choice?.ack]);
  const planMatches = contextKey === plannedContext;

  const invalidateReport = () => {
    cancelReview();
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setPreviewError(null);
    setReport(null);
    setScoreError(null);
    setMaxReachedStep(3);
  };

  const clearOfflineIfActive = () => {
    if (isOfflineBlueprint(blueprint) || report?.provider_used === "ollama") {
      setReport(null);
      setPlannedContext(null);
      setBlueprint(null);
      setEditedWeights(null);
      setEditedRules(null);
      setActiveOfflineReview(null);
      setReviewConfirmed(false);
      setPreviewError(null);
      setScoreError(null);
      setMaxReachedStep((prev) => Math.min(prev, 2));
    }
  };

  const handleModeChange = (nextMode: PlanningMode) => {
    cancelPlan();
    clearOfflineIfActive();
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    if (nextMode === "template") {
      setBefore(questionnaire);
      setUseCloud(false);
      setPlanningMode("template");
      return;
    }
    if (before) setQuestionnaire(before);
    setBefore(undefined);
    pick(undefined);
    setUseCloud(nextMode === "cloud" && cloudAvailable);
    setPlanningMode(nextMode === "offline" && !offlineAvailable ? "local" : nextMode);
  };

  const handleQuestionnaireChange = (next: ContextQuestionnaire) => {
    cancelPlan();
    clearOfflineIfActive();
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setQuestionnaire(next);
  };

  const handleSwitchToLocalBaseline = () => {
    cancelPlan();
    if (before) setQuestionnaire(before);
    setBefore(undefined);
    pick(undefined);
    setUseCloud(false);
    setPlanningMode("local");
    setPlannedContext(null);
    setBlueprint(null);
    setEditedWeights(null);
    setEditedRules(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setReport(null);
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setMaxReachedStep(2);
    setStep(2);
  };

  const handleGenerateBlueprint = async () => {
    if (!dataset) return;
    if (before && !choice) return;
    cancelPlan();
    const myGen = planGen.current;
    const ctrl = new AbortController();
    planCtrl.current = ctrl;
    setPlanError(null);
    setPreviewError(null);
    setScoreError(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setIsPlanning(true);
    try {
      const normalized = getNormalizedQuestionnaire();
      const res = before && choice
        ? await post<BlueprintResponse>(datasetPath(dataset.dataset_id) + "/apply-template", {
            profile_id: dataset.profile_id,
            template_id: choice.match.template.template_id,
            version: choice.match.template.version,
            acknowledge_type_changes: choice.ack,
            questionnaire: normalized,
          }, ctrl.signal)
        : offlineEnabled && dataset.profile_id
          ? await generateOfflineBlueprint(dataset.dataset_id, normalized, dataset.profile_id, ctrl.signal)
          : dataset.profile_id
            ? await generateBlueprint(dataset.dataset_id, normalized, cloudEnabled, dataset.profile_id)
            : cloudEnabled
              ? await generateBlueprint(dataset.dataset_id, normalized)
              : await generateBlueprint(dataset.dataset_id, normalized, false);
      if (myGen !== planGen.current) return;
      if (offlineEnabled && dataset.profile_id) {
        if (
          !validateOfflineBlueprintResponse(res, {
            dataset_id: dataset.dataset_id,
            profile_id: dataset.profile_id,
          })
        ) {
          setPlanError("Local Offline AI returned an unverified or mismatched draft. Retry or switch to the local baseline.");
          return;
        }
      }
      setPlannedContext(contextKey);
      setBlueprint(res);
      setEditedWeights({ ...res.weights });
      setEditedRules({
        validity_checks: res.suggested_rules.validity_checks.map((r) => ({ ...r })),
        consistency_rules: res.suggested_rules.consistency_rules.map((r) => ({ ...r })),
        accuracy_rules: res.suggested_rules.accuracy_rules.map((r) => ({ ...r })),
      });
      setActiveOfflineReview(res.offline_review ?? null);
      setReviewConfirmed(false);
      setReport(null);
      setMaxReachedStep(3);
      await travel("m4", () => {
        if (myGen === planGen.current) setStep(3);
      });
    } catch (err) {
      if (myGen !== planGen.current) return;
      setPlanError(err instanceof Error ? err.message : "Failed to generate scoring blueprint.");
    } finally {
      if (myGen === planGen.current) {
        planCtrl.current = null;
        setIsPlanning(false);
      }
    }
  };

  const handlePreviewOffline = async () => {
    if (!dataset || !blueprint || !editedWeights || !editedRules || !isOfflineBlueprint(blueprint) || !planMatches) return;
    cancelReview();
    const myGen = reviewGen.current;
    const ctrl = new AbortController();
    reviewCtrl.current = ctrl;
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setPreviewError(null);
    setScoreError(null);
    setIsPreviewing(true);
    const expectedDatasetId = dataset.dataset_id;
    const expectedBlueprintId = blueprint.blueprint_id;
    const expectedProfileId = blueprint.profile_id ?? "";
    const weightsSnapshot = { ...editedWeights };
    const rulesSnapshot = editedRules;
    try {
      const res = await previewOfflineBlueprint(
        expectedDatasetId,
        expectedBlueprintId,
        {
          blueprint_id: expectedBlueprintId,
          weights: weightsSnapshot,
          rules: rulesSnapshot,
          questionnaire: getNormalizedQuestionnaire(),
        },
        ctrl.signal
      );
      if (myGen !== reviewGen.current) return;
      if (
        !validateOfflineReview(res, {
          blueprint_id: expectedBlueprintId,
          profile_id: expectedProfileId,
          weights: weightsSnapshot,
          rules: rulesSnapshot,
        })
      ) {
        setActiveOfflineReview(null);
        setReviewConfirmed(false);
        setPreviewError("Local Offline AI preview returned an unverified or mismatched response. Retry or switch to the local baseline.");
        return;
      }
      setActiveOfflineReview(res);
      setReviewConfirmed(false);
    } catch (err) {
      if (myGen !== reviewGen.current) return;
      setActiveOfflineReview(null);
      setReviewConfirmed(false);
      setPreviewError(err instanceof Error ? err.message : "Failed to preview offline changes.");
    } finally {
      if (myGen === reviewGen.current) {
        reviewCtrl.current = null;
        setIsPreviewing(false);
      }
    }
  };

  const handleRunScore = async () => {
    if (!dataset || !blueprint || !editedWeights || !editedRules || !planMatches) return;
    const offlineDraft = isOfflineBlueprint(blueprint);
    if (offlineDraft && (!activeOfflineReview || !reviewConfirmed || isPreviewing || !activeOfflineReview.weight_report.is_usable)) {
      return;
    }
    cancelScore();
    const myGen = scoreGen.current;
    const ctrl = new AbortController();
    scoreCtrl.current = ctrl;
    setScoreError(null);
    setIsScoring(true);
    const expectedDatasetId = dataset.dataset_id;
    const expectedBlueprintId = blueprint.blueprint_id;
    const expectedProfileId = blueprint.profile_id ?? "";
    const expectedFingerprint = activeOfflineReview?.review_fingerprint ?? "";
    const weightsSnapshot = { ...editedWeights };
    const rulesSnapshot = editedRules;
    const questionnaireSnapshot = getNormalizedQuestionnaire();
    try {
      const payload = {
        blueprint_id: expectedBlueprintId,
        weights: weightsSnapshot,
        rules: rulesSnapshot,
        questionnaire: questionnaireSnapshot,
      };
      const res = offlineDraft && activeOfflineReview
        ? await runQualityScore(expectedDatasetId, payload, {
            offlineReviewFingerprint: expectedFingerprint,
            signal: ctrl.signal,
          })
        : await runQualityScore(expectedDatasetId, payload);
      if (myGen !== scoreGen.current) return;
      if (
        offlineDraft &&
        !validateOfflineScoreResponse(res, {
          dataset_id: expectedDatasetId,
          blueprint_id: expectedBlueprintId,
          profile_id: expectedProfileId,
          review_fingerprint: expectedFingerprint,
          weights: weightsSnapshot,
          rules: rulesSnapshot,
          questionnaire: questionnaireSnapshot,
        })
      ) {
        setActiveOfflineReview(null);
        setReviewConfirmed(false);
        setScoreError("The saved offline score response did not match the verified approval identity.");
        return;
      }
      setReport(res);
      setMaxReachedStep((prev) => Math.max(prev, 4));
      setStep(4);
    } catch (err) {
      if (myGen !== scoreGen.current) return;
      const msg = err instanceof Error ? err.message : "Failed to run quality score.";
      if (offlineDraft) {
        setReviewConfirmed(false);
        if (/stale|review|fingerprint|profile|source|pin/i.test(msg)) {
          setActiveOfflineReview(null);
        }
      }
      setScoreError(msg);
    } finally {
      if (myGen === scoreGen.current) {
        scoreCtrl.current = null;
        setIsScoring(false);
      }
    }
  };

  const handleReset = () => {
    dataGen.current += 1;
    cancelPlan();
    setPlannedContext(null);
    setDataset(null);
    setBefore(undefined);pick(undefined);
    setUseCloud(false);
    setPlanningMode("local");
    setMaxReachedStep(1);
    setQuestionnaire(INITIAL_QUESTIONNAIRE);
    setBlueprint(null);
    setEditedWeights(null);
    setEditedRules(null);
    setActiveOfflineReview(null);
    setReviewConfirmed(false);
    setPreviewError(null);
    setReport(null);
    setUploadError(null);
    setPlanError(null);
    setScoreError(null);
    setStep(1);
  };

  const isContextValid =
    questionnaire.business_domain.trim().length > 0 &&
    questionnaire.business_purpose.trim().length > 0;
  const isBusy = isUploading || isSwitchingSheet || isPlanning || isPreviewing || isScoring || isCleaning;


  const help = useRef<HTMLDialogElement>(null);
  const status = healthError ? "Server offline" : !health ? "Connecting…" : offlineEnabled ? "Offline AI mode" : cloudEnabled ? "Cloud planning on" : "Local mode";
  const pending = isUploading ? "Reading your dataset…" : isSwitchingSheet ? "Reading worksheet…" :
    isPlanning ? (offlineEnabled ? "Planning locally with Ollama…" : "Creating the scoring blueprint…") :
    isPreviewing ? "Re-verifying offline review…" :
    isScoring ? "Checking the dataset…" :
    isCleaning ? (cleaned ? "Preparing download…" : "Cleaning and scoring…") : "";

  const available = [
    true, !!dataset && maxReachedStep >= 2,
    !!blueprint && maxReachedStep >= 3 && isContextValid && planMatches,
    !!report && maxReachedStep >= 4 && isContextValid && planMatches,
  ];

  return (
    <>
      <a className="skip-link" href="#workspace">Skip to workspace</a>
      <header className="app-header container-page split">
        <div className="brand" role="img" aria-label="DataQ">
          <img src={mark} width="32" height="32" alt="" />
          <span className="wordmark">Data<span className="brand-q">Q</span></span>
        </div>
        <div className="tools">
          <span role="status" className={"connection detail" + (cloudEnabled ? " cloud" : "")}>{status}</span>
          {!history&&<Button disabled={isBusy} ref={historyButton} onClick={()=>{scroll.current=window.scrollY;browse(true)}}>History</Button>}
          <Button aria-haspopup="dialog" onClick={() => help.current?.showModal()}>Help</Button>
        </div>
      </header>
      {!history&&<StepBar step={step} available={available} busy={isBusy} onStep={navigate} />}
      <Dialog title="How DataQ works" ref={help}>
        <HelpContent health={health} unavailable={!!healthError}/>
      </Dialog>

      <span className="sr-only" role="status">{pending}</span>
      <main id="workspace" ref={workspace} tabIndex={-1} className="container-page workspace">
        {history&&<HistoryView back={()=>{
          browse(false);
          document.title=(step===1&&dataset?"Dataset profile":STEPS[step-1].title)+" | DataQ";
          requestAnimationFrame(()=>{historyButton.current?.focus({preventScroll:true});window.scrollTo(0,scroll.current)});
        }}/>}
        <div hidden={history} ref={el=>el?.toggleAttribute("inert",history)}>
        {healthError && <Alert kind="error" action={<Button onClick={() => window.location.reload()}>Refresh this page</Button>}>
          DataQ can’t reach the server. Start the app and refresh this page.
        </Alert>}
        {dataset && (step === 2 || step === 3) && <div className="file-heading">
          <FileContext name={dataset.filename} rows={dataset.row_count} columns={dataset.col_count}
            sheet={dataset.selected_sheet ?? dataset.sheet_name} />
          {!!dataset.warnings?.length && <Alert kind="caution">
            Possible header shift. Confirm the column labels before using these results.
          </Alert>}
        </div>}
        <div className="step-content" data-motion="m4" key={step}>
        {step === 1 && (
          <UploadStep
            dataset={dataset}
            isUploading={isUploading}
            isSwitchingSheet={isSwitchingSheet}
            error={uploadError}
            onUpload={handleUpload}
            health={health}
            onSelectSheet={handleSelectSheet}
            onContinue={() => {
              setMaxReachedStep((prev) => Math.max(prev, 2));
              navigate(2);
            }}
          />
        )}

        {step === 2 && dataset && (
          <ContextStep
            dataset={dataset}
            questionnaire={questionnaire}
            isPlanning={isPlanning}
            cloudAvailable={cloudAvailable}
            offlineAvailable={offlineAvailable}
            offlineMode={offlineEnabled}
            health={health}
            useCloud={cloudEnabled}
            templateMode={!!before} choice={choice}
            onModeChange={handleModeChange}
            onRetryOffline={handleGenerateBlueprint}
            onCancelPlanning={cancelPlan}
            onUseLocalBaseline={handleSwitchToLocalBaseline}
            onTemplate={()=>handleModeChange("template")}
            pick={next=>{
              cancelPlan();
              clearOfflineIfActive();
              if(next?.match!==choice?.match)setQuestionnaire(next?.match.template.questionnaire??before??questionnaire);
              pick(next);
            }}
            onCloudChange={enabled=>handleModeChange(enabled ? "cloud" : "local")}
            contextChanged={blueprint !== null && !planMatches}
            error={planError}
            onChange={handleQuestionnaireChange}
            onBack={() => { cancelPlan(); navigate(1); }}
            onSubmit={handleGenerateBlueprint}
          />
        )}

        {step === 3 && blueprint && editedWeights && editedRules && (
          <BlueprintStep key={blueprint.blueprint_id} columns={dataset?.columns.map(c=>c.name)} invalidate={invalidateReport}
            activeOfflineReview={activeOfflineReview}
            isPreviewing={isPreviewing}
            previewError={previewError}
            reviewConfirmed={reviewConfirmed}
            onConfirmReview={setReviewConfirmed}
            onPreviewOffline={handlePreviewOffline}
            onSwitchBaseline={handleSwitchToLocalBaseline}
            revise={async changes=>{
              cancelReview();
              const myGen = reviewGen.current;
              const ctrl = new AbortController();
              reviewCtrl.current = ctrl;
              setActiveOfflineReview(null);
              setReviewConfirmed(false);
              setPreviewError(null);
              setIsScoring(true);setScoreError(null);
              const wasOffline = isOfflineBlueprint(blueprint);
              const expectedDatasetId = blueprint.dataset_id;
              const expectedProfileId = blueprint.profile_id ?? "";
              const parentBlueprintId = blueprint.blueprint_id;
              try {
                const next=await post<BlueprintResponse>(datasetPath(expectedDatasetId)+"/blueprints/"+encodeURIComponent(parentBlueprintId)+"/revisions",
                  {...changes,profile_id:expectedProfileId,weights:editedWeights,questionnaire:getNormalizedQuestionnaire()}, ctrl.signal);
                if (myGen !== reviewGen.current) return;
                if (
                  wasOffline &&
                  !validateOfflineBlueprintResponse(next, {
                    dataset_id: expectedDatasetId,
                    profile_id: expectedProfileId,
                    parent_blueprint_id: parentBlueprintId,
                  })
                ) {
                  setActiveOfflineReview(null);
                  setReviewConfirmed(false);
                  setScoreError("The revised offline blueprint failed provenance or review verification.");
                  return;
                }
                setBlueprint(next);
                setEditedRules(next.suggested_rules);
                setEditedWeights(next.weights);
                setActiveOfflineReview(next.offline_review ?? null);
                setReviewConfirmed(false);
              } catch(e){
                if (myGen !== reviewGen.current) return;
                setScoreError((e as Error).message);
              } finally {
                if (myGen === reviewGen.current) {
                  reviewCtrl.current = null;
                  setIsScoring(false);
                }
              }
            }}
            blueprint={blueprint}
            weights={editedWeights}
            questionnaire={questionnaire}
            rules={editedRules}
            isScoring={isScoring}
            error={scoreError}
            onWeightsChange={(next) => { invalidateReport(); setEditedWeights(next); }}
            onRulesChange={(next) => { invalidateReport(); setEditedRules(next); }}
            onBack={() => { cancelReview(); navigate(2); }}
            onRunScore={handleRunScore}
          />
        )}

        {step === 4 && report && dataset && (
          <DashboardStep
            key={report.run_id}
            dataset={dataset}
            original={report}
            cleaned={cleaned}
            onCleaned={next => next ? travel("m7", () => setCleaned(next)) : setCleaned(null)}
            busy={isCleaning}
            onBusy={setIsCleaning}
            onBackToBlueprint={() => navigate(3)}
            onAnalyzeNew={handleReset}
          />
        )}
        </div>
        </div>
      </main>
    </>
  );
}
