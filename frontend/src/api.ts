import type {
  BlueprintResponse,
  CleaningAction,
  ContextQuestionnaire,
  DatasetUploadResponse,
  HealthResponse,
  OfflineReview,
  QualityReportResponse,
  ScoreRequest,
} from "./types";

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function checkResponse(response: Response): Promise<void> {
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    let code: string | undefined;
    try {
      const payload = await response.json();
      if (typeof payload?.detail === "string") {
        detail = payload.detail;
      } else if (Array.isArray(payload?.detail)) {
        detail = payload.detail.map((item: { msg?: string }) => item.msg || "Validation error").join("; ");
      }
      if (typeof payload?.code === "string") {
        code = payload.code;
      }
    } catch {
      // Fallback to status message if response is non-JSON
    }
    throw new ApiError(detail, response.status, code);
  }
}

async function handleJsonResponse<T>(response: Response): Promise<T> {
  await checkResponse(response);
  return response.json() as Promise<T>;
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch("/api/health");
  return handleJsonResponse<HealthResponse>(res);
}

export async function uploadDataset(file: File): Promise<DatasetUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch("/api/datasets/upload", {
    method: "POST",
    body: formData,
  });
  return handleJsonResponse<DatasetUploadResponse>(res);
}

export async function selectDatasetSheet(
  datasetId: string,
  sheetName: string,
  profileId?: string | null
): Promise<DatasetUploadResponse> {
  const query = profileId ? `?expected_profile_id=${encodeURIComponent(profileId)}` : "";
  const res = await fetch(`/api/datasets/${encodeURIComponent(datasetId)}/select-sheet${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sheet_name: sheetName }),
  });
  return handleJsonResponse<DatasetUploadResponse>(res);
}

export async function generateBlueprint(
  datasetId: string,
  questionnaire: ContextQuestionnaire,
  useCloud = true,
  profileId?: string | null
): Promise<BlueprintResponse> {
  const query = new URLSearchParams({use_cloud: String(useCloud)});
  if (profileId) query.set("expected_profile_id", profileId);
  const res = await fetch(`/api/datasets/${encodeURIComponent(datasetId)}/blueprint?${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(questionnaire),
  });
  return handleJsonResponse<BlueprintResponse>(res);
}

export async function generateOfflineBlueprint(
  datasetId: string,
  questionnaire: ContextQuestionnaire,
  profileId: string,
  signal?: AbortSignal
): Promise<BlueprintResponse> {
  const query = new URLSearchParams({
    mode: "offline",
    use_cloud: "false",
    expected_profile_id: profileId,
  });
  const res = await fetch(`/api/datasets/${encodeURIComponent(datasetId)}/blueprint?${query}`, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(questionnaire),
  });
  return handleJsonResponse<BlueprintResponse>(res);
}

export async function previewOfflineBlueprint(
  datasetId: string,
  blueprintId: string,
  payload: ScoreRequest,
  signal?: AbortSignal
): Promise<OfflineReview> {
  const res = await fetch(
    `/api/datasets/${encodeURIComponent(datasetId)}/blueprints/${encodeURIComponent(blueprintId)}/preview`,
    {
      method: "POST",
      signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleJsonResponse<OfflineReview>(res);
}

export async function runQualityScore(
  datasetId: string,
  payload: ScoreRequest,
  options?: { offlineReviewFingerprint?: string; signal?: AbortSignal }
): Promise<QualityReportResponse> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (options?.offlineReviewFingerprint) {
    headers["X-DataQ-Offline-Review"] = options.offlineReviewFingerprint;
  }
  const res = await fetch(`/api/datasets/${encodeURIComponent(datasetId)}/score`, {
    method: "POST",
    signal: options?.signal,
    headers,
    body: JSON.stringify(payload),
  });
  return handleJsonResponse<QualityReportResponse>(res);
}

export function runPath(report: Pick<QualityReportResponse,"dataset_id"|"run_id">) {
  return `/api/datasets/${encodeURIComponent(report.dataset_id)}/runs/${encodeURIComponent(report.run_id)}`;
}

export async function cleanDataset(report: QualityReportResponse, actions: CleaningAction[]) {
  const response = await fetch(`${runPath(report)}/clean`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ actions }),
  });
  return handleJsonResponse<QualityReportResponse>(response);
}

export async function downloadCleaned(report: QualityReportResponse, filename: string) {
  const response = await fetch(`${runPath(report)}/download`);
  return saveFile(response,filename);
}

export async function downloadReport(report:QualityReportResponse,format:string){
  const response=await fetch(runPath(report)+"/report?format="+encodeURIComponent(format));
  const name=response.headers.get("Content-Disposition")?.split("UTF-8''")[1];
  return saveFile(response,name?decodeURIComponent(name):"quality_report."+format);
}

async function saveFile(response:Response,filename:string){
  await checkResponse(response);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.download = filename;
  link.href = url;
  document.body.appendChild(link);
  try {link.click()} finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export async function query<T>(path:string, signal?:AbortSignal):Promise<T> {
  return handleJsonResponse<T>(await fetch(path,{signal}));
}
export async function post<T>(path:string, body:unknown, signal?:AbortSignal):Promise<T> {
  return handleJsonResponse<T>(await fetch(path,{method:"POST",signal,
    headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}));
}
export const datasetPath = (id:string)=>"/api/datasets/"+encodeURIComponent(id);
