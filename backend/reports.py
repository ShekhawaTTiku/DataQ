"""Offline renderers over a common, deliberately limited saved-run projection."""
import base64
import re
from dataclasses import dataclass
from html import escape
from pathlib import Path
from tempfile import SpooledTemporaryFile
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate, NextPageTemplate,
                                PageBreak, LongTable, Paragraph, TableStyle)
from starlette.background import BackgroundTask

from backend.schemas import QualityReportResponse, AnalyticsSnapshot
from backend.storage import DIMENSIONS

HEADERS = {
    "Summary": ["Measure","Saved value"],
    "Dimensions": ["Dimension","Status","Score %","Configured %","Effective %","Checked","Failed","Reason"],
    "Columns": ["Column","Type","Missing %","Distinct %","Findings"],
    "Findings": ["Dimension","Column","Finding"],
    "Statistics": ["Column","Metric","Value","Unavailable reason"],
    "Quantiles": ["Column","P05","P25","P50","P75","P90","P95"],
    "Histograms": ["Column","Low inclusive","High","Right closed","Count"],
    "Outliers": ["Column","Method","Measure","Value"],
    "Changes": ["Action","Finding or detail","Rows removed"]
}


@dataclass(frozen=True)
class ReportData:
    title: str
    sections: dict

    @classmethod
    def project(cls, r: QualityReportResponse, a: AnalyticsSnapshot | None):
        rows = {name:[] for name in HEADERS}
        config, meta = r.approved_config, r.run_summary
        cleaned = config.cleaning if config else None
        template = config.evidence.template if config and config.evidence else None
        offline = config.evidence.offline_provenance if config and config.evidence else None
        provider_label = "ollama" if offline else r.provider_used
        model_label = offline.model_name if offline else r.model_used
        rows["Summary"] = [
            ("Score / 100",r.overall_score),("Rating",r.health_status),
            ("Warnings"," · ".join(config.warnings) or "None" if config else None),
            ("File",cleaned.filename if cleaned else config.filename if config else meta.filename if meta else None),
            ("Sheet",config.selected_sheet if config else None),("Created UTC",r.created_at),
            ("Reference UTC",config.reference_utc if config else None),
            ("Rows",meta.row_count if meta else None),("Columns",len(r.column_diagnostics)),
            ("Scoring version",config.scoring_version if config else None),("Analytics version",a.analytics_version if a else "Unavailable"),
            ("Report version","1"),("Provider",provider_label),("Model",model_label),
            ("Template",f"{template.name} v{template.version}" if template else None),
            ("Dataset ID",r.dataset_id),("Blueprint ID",r.blueprint_id),("Run ID",r.run_id),
            ("Statistics","Finite float64 values. Linear percentiles, sample SD, adjusted skew and Fisher excess."),
            ("Candidates","Absolute sample Z > 3 or outside Q1 - 1.5 IQR to Q3 + 1.5 IQR. Rates use finite values. No grade effect.")]
        if offline:
            rows["Summary"].extend([
                ("Planning mode", offline.mode),
                ("Model digest", offline.model_digest),
                ("Review fingerprint", offline.review_fingerprint),
                ("Prompt version", offline.prompt_version),
                ("Correction prompt version", offline.correction_prompt_version or "None"),
                ("Catalogue version", offline.catalogue_version),
                ("Evidence version", offline.evidence_version),
                ("Offline status", offline.final_status),
                ("Offline retries", offline.retry_count),
            ])
        if cleaned:
            rows["Summary"].extend([("Original score",cleaned.original_score),("Source run ID",cleaned.source_run_id),
                ("Rows retained",cleaned.remaining_rows),("Rows removed",cleaned.original_rows-cleaned.remaining_rows),
                ("Columns retained",cleaned.remaining_columns),("Columns removed",cleaned.original_columns-cleaned.remaining_columns)])
            rows["Changes"] = [(x.action,x.label,x.rows_removed) for x in cleaned.changes]
            rows["Changes"].extend(("Skipped",x,None) for x in cleaned.skipped_checks)
        dims = {d.dimension:d for d in r.dimensions}
        for name in DIMENSIONS:
            d = dims.get(name)
            rows["Dimensions"].append((name,d.status,d.score,d.configured_weight,d.effective_weight,
                d.checked_count,d.failed_count,d.summary) if d else (name,"Unavailable",None,None,None,None,None,None))
            if d:
                rows["Findings"].extend((name,x.column,x.message) for x in d.issues)
        for c in r.column_diagnostics:
            rows["Columns"].append((c.name,c.inferred_type,c.null_percentage,c.unique_percentage,c.issue_count))
            rows["Findings"].extend(("Diagnostic",c.name,x) for x in c.issues)
        for s in a.numeric if a else []:
            for k,v in s.model_dump().items():
                if k=="name" or isinstance(v,(list,dict)):
                    continue
                rows["Statistics"].append((s.name,k.replace("_percentage"," %"),v,s.unavailable.get(k,"")))
            rows["Statistics"].extend((s.name,"mode",v,"") for v in s.modes)
            if not s.modes:
                rows["Statistics"].append((s.name,"mode",None,s.unavailable.get("modes")))
            rows["Quantiles"].append((s.name,s.p05,s.p25,s.p50,s.p75,s.p90,s.p95))
            rows["Histograms"].extend((s.name,b.low,b.high,b.right_closed,b.count) for b in s.bins)
            for key,m in [("z_score",s.z_score),("iqr_method",s.iqr_method)]:
                for k,v in m.model_dump().items():
                    rows["Outliers"].append((s.name,key,"rate %" if k=="percentage" else k,
                                             v if v is not None else s.unavailable.get(key+"."+k)))
            rows["Outliers"].extend((s.name,"IQR",f"Candidate × {x.count}",x.value) for x in s.outliers)
        for k,section in rows.items():
            if not section:
                reason = {"Findings":"No recorded findings","Changes":"No cleaning recorded"}.get(
                    k,"No numeric evidence" if a else "Statistics unavailable")
                section.append((reason,)+("",)*(len(HEADERS[k])-1))
        return cls(f"{r.overall_score:.2f} / 100 · {r.health_status}",rows)


def display(value):
    return "N/A" if value is None else str(value)


def html(data,out):
    def emit(s):
        out.write(s.encode("utf-8"))
    emit("""<!doctype html><html lang="en"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
    content="default-src 'none'; style-src 'unsafe-inline'; font-src data:"><title>DataQ quality report</title><style>""")
    for family,path in [("Archivo","@fontsource-variable/archivo/files/archivo-latin-standard-normal.woff2"),
                        ("Plex","@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2")]:
        file = Path(__file__).resolve().parents[1]/"frontend"/"node_modules"/path
        if file.is_file():
            encoded = base64.b64encode(file.read_bytes()).decode()
            emit("@font-face{font-family:"+family+";src:url(data:font/woff2;base64,"+encoded+")}")
    emit("""body{font:1rem Archivo,sans-serif;color:#12281F;margin:4%;max-width:70rem}
    table{width:100%;border-collapse:collapse;border-top:2px solid}th,td{text-align:left;padding:.6rem;
    border-bottom:1px solid #D3D8D1;overflow-wrap:anywhere}th{background:#E9ECE7}td{font: .875rem Plex,monospace}
    @media print{tr{break-inside:avoid}h2{break-after:avoid}td{font-size:8pt}}</style><body>""")
    emit('<header><strong>Data<span style="font-size:1.5em">Q</span></strong> · Quality report</header>')
    emit("<h1>"+escape(data.title)+"</h1>")
    for name,rows in data.sections.items():
        emit("<h2>"+name+"</h2><table><thead><tr>"+"".join("<th>"+s+"</th>" for s in HEADERS[name])+"</tr></thead><tbody>")
        for row in rows:
            emit("<tr>"+"".join("<td>"+escape(display(v))+"</td>" for v in row)+"</tr>")
        emit("</tbody></table>")
    emit("</body></html>")


def chunks(row,size):
    pieces = []
    for value in row:
        if not isinstance(value,str):
            pieces.append([value])
            continue
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]",lambda m:f"[U+{ord(m[0]):04X}]",value)
        pieces.append([text[i:i+size] for i in range(0,len(text),size)] or [""])
    for i in range(max(map(len,pieces))):
        yield [("" if i>=len(p) else f"[part {i+1}] {p[i]}" if i else p[i]) for p in pieces]


_FORMULA_PREFIX_RE = re.compile(r"^[\t\r ]*[=+\-@]|^[\t\r]")


def _safe_xlsx_value(value):
    if isinstance(value, str) and _FORMULA_PREFIX_RE.match(value):
        return "'" + value
    return value


def xlsx(data,out):
    book = Workbook(write_only=True)
    book.properties.creator = "DataQ"
    book.properties.title = "DataQ quality report"
    for name,rows in data.sections.items():
        def append(values,header=False):
            cells = []
            for value in values:
                raw = "N/A" if value is None else value
                cell = WriteOnlyCell(sheet,value=_safe_xlsx_value(raw))
                if isinstance(cell.value,str):
                    cell.data_type = "s"
                cell.alignment = Alignment(wrap_text=True,vertical="top")
                if header:
                    cell.font = Font(bold=True)
                cells.append(cell)
            sheet.append(cells)
        index = 0
        for row in rows:
            for part in chunks(row,16000):
                number,pos = divmod(index,1048575)
                if not pos:
                    sheet = book.create_sheet(name+(f" {number+1}" if number else ""))
                    sheet.freeze_panes = "A2"
                    for j in range(len(HEADERS[name])):
                        sheet.column_dimensions[get_column_letter(j+1)].width = 42 if j==0 or j==len(HEADERS[name])-1 else 22
                    append(HEADERS[name],True)
                append(part)
                index += 1
    book.save(out)


def pdf(data,out):
    portrait,wide = A4,landscape(A4)
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body",fontName="Helvetica",fontSize=9,leading=12,splitLongWords=True)
    mono = ParagraphStyle("data",parent=body,fontName="Courier-Bold",fontSize=9)
    def safe(value):
        return escape("".join(c if c.isprintable() and c.encode("cp1252","ignore") else f"[U+{ord(c):04X}]" for c in display(value)))
    def footer(canvas,doc):
        if doc.page == 1:
            canvas.setFillColor(colors.HexColor("#12281F"))
            canvas.setFont("Helvetica-Bold", 12)
            canvas.drawString(36,portrait[1]-30,"Data")
            canvas.setFont("Helvetica-Bold", 18)
            canvas.drawString(36+canvas.stringWidth("Data","Helvetica-Bold",12),portrait[1]-30,"Q")
        canvas.setFont("Helvetica",9)
        canvas.drawString(36,20,f"DataQ    /    {doc.page}    /    [U+....] denotes an unsupported Unicode character")
    doc = BaseDocTemplate(out,pagesize=portrait,title="DataQ quality report")
    for name,size in [("summary",portrait),("appendix",wide)]:
        doc.addPageTemplates(PageTemplate(id=name,pagesize=size,onPage=footer,
            frames=[Frame(30,36,size[0]-60,size[1]-68)]))
    story = [Paragraph(safe(data.title),styles["Title"])]
    for name,rows in data.sections.items():
        if name=="Dimensions":
            story.extend([NextPageTemplate("appendix"),PageBreak()])
        story.append(Paragraph(name,styles["Heading2"]))
        widths = {"Summary":[145,373],"Dimensions":[94,98,55,68,64,60,50,263]}.get(name)
        table = [[Paragraph(h,body) for h in HEADERS[name]]]
        for row in rows:
            for part in chunks(row,240):
                table.append([Paragraph(safe(v),mono if isinstance(v,(float,int)) else body) for v in part])
        story.append(LongTable(table,colWidths=widths or [754/len(table[0])]*len(table[0]),repeatRows=1,
            style=TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#E9ECE7")),
                              ("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,-1),.4,colors.HexColor("#D3D8D1"))])))
    doc.build(story)


def download(report,raw,fmt):
    out = SpooledTemporaryFile(max_size=4*1024*1024)
    try:
        data = ReportData.project(report,AnalyticsSnapshot.model_validate_json(raw) if raw and raw!="null" else None)
        renderer,mime = {"pdf":(pdf,"application/pdf"),"html":(html,"text/html; charset=utf-8"),
            "xlsx":(xlsx,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}[fmt]
        renderer(data,out)
        out.seek(0)
    except Exception as exc:
        out.close()
        raise HTTPException(500,"Could not render this report. Retry or select another format.") from exc
    config = report.approved_config
    name = config.cleaning.filename if config and config.cleaning else config.filename if config else "dataset"
    def clean(value):
        return re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]',"_",value).strip(". ")[:120] or "dataset"
    filename = f"{clean(Path(name).stem)}_{clean(report.run_id)}_quality_report.{fmt}"
    def stream():
        with out:
            while block := out.read(65536):
                yield block
    return StreamingResponse(stream(),media_type=mime,background=BackgroundTask(out.close),headers={
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Content-Disposition":"attachment; filename*=UTF-8''"+quote(filename,safe="")})
