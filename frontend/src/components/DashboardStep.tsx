import ReportEvidence from "./ReportEvidence";
import type {ComponentProps} from "react";

export default function DashboardStep(props:Omit<ComponentProps<typeof ReportEvidence>,"saved">){
  return <ReportEvidence {...props}/>;
}
