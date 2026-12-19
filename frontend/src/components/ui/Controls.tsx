import { forwardRef, useEffect, useId, useRef, type ReactNode, type ComponentPropsWithoutRef } from "react";
import { ChevronRight, TriangleAlert, X } from "lucide-react";
import { Button } from "./Button";

export function Field({ id, label, helper, error, children }: {
  id: string; label: ReactNode; helper?: ReactNode; error?: string; children: ReactNode;
}) {
  return <div className="field">
    <label htmlFor={id}>{label}</label>
    {children}
    {helper && <p className="detail" id={id + "-hint"}>{helper}</p>}
    {error && <p id={id + "-error"} className="field-error" role="alert"><Flag />{error}</p>}
  </div>;
}

export function Flag({ label }: { label?: string }) {
  return <span className="flag" aria-hidden={!label || undefined}>
    {label && <span className="sr-only">{label}</span>}
  </span>;
}

export function Alert({ kind, children, action }: {
  kind: "note" | "caution" | "error"; children: ReactNode; action?: ReactNode;
}) {
  const notice = useRef<HTMLDivElement>(null);
  const failed = kind === "error" && !action;
  useEffect(() => {
    if (!failed || !notice.current) return;
    notice.current.focus({preventScroll:true});
    notice.current.scrollIntoView?.({block:"center"});
  }, [failed]);
  if (kind === "note") return <p className="detail note"><strong>Note</strong> {children}</p>;
  return <div ref={notice} tabIndex={failed ? -1 : undefined}
    role={kind === "error" ? "alert" : "status"} className={"alert alert-" + kind}>
    {kind === "caution" ? <TriangleAlert size={20} aria-hidden="true" /> : <Flag label="Error" />}
    <div>{children}</div>
    {action}
  </div>;
}

export function RequestError({ message, children }: { message: string; children?: ReactNode }) {
  const offline = /failed to fetch|networkerror|load failed|network request failed/i.test(message);
  return <Alert kind="error" key={message}>{offline
    ? "DataQ lost its connection to the server. Check that the server is running and try again."
    : <>{message}{/[.!?]$/.test(message) ? " " : ". "}{children}</>}
  </Alert>;
}

export function Disclosure({ title, children, className = "", onToggle, disabled, ...props }:
  Omit<ComponentPropsWithoutRef<"details">, "title"> & { title: ReactNode; disabled?: boolean }) {
  const body = useRef<HTMLDivElement>(null);
  return <details data-motion="m9" className={"disclosure " + className}
    onToggle={event => {
      const details = event.currentTarget;
      const moveFocus = () => {
        if (details.open && document.activeElement === details.firstElementChild)
          body.current?.focus({ preventScroll: true });
      };
      onToggle?.(event);
      if (!details.open) return;
      moveFocus();
      // Chrome can keep ::details-content unfocusable past the first frame.
      // Retry only while focus remains on the summary, including on interruption.
      if (document.activeElement === details.firstElementChild) requestAnimationFrame(() => {
        moveFocus();
        if (!details.open || document.activeElement !== details.firstElementChild) return;
        const opening = details.getAnimations?.({subtree:true})
          .filter(animation => "transitionProperty" in animation) ?? [];
        void Promise.allSettled(opening.map(animation => animation.finished)).then(moveFocus);
      });
    }} {...props}>
    <summary aria-disabled={disabled || undefined} tabIndex={disabled ? -1 : undefined}
      onClick={event => { if (disabled) event.preventDefault(); }}><ChevronRight size={18} aria-hidden="true" />{title}</summary>
    <div className="disclosure-body" ref={body} tabIndex={-1}>{children}</div>
  </details>;
}

export const Dialog = forwardRef<HTMLDialogElement, {title: string; children: ReactNode}>(function Dialog(
  { title, children }, ref
) {
  const heading = useId();
  return <dialog ref={ref} aria-labelledby={heading} data-motion="m11" className="help-dialog">
    <div className="dialog-head split">
      <h2 id={heading}>{title}</h2>
      <Button variant="secondary" aria-label="Close help" className="close-dialog"
        onClick={event => event.currentTarget.closest("dialog")?.close()}>
        <X size={20} aria-hidden="true" />
      </Button>
    </div>
    <div className="dialog-body flow">{children}</div>
  </dialog>;
});

export function Ledger({ label, className = "", children, ...props }: ComponentPropsWithoutRef<"table"> & {label:string}) {
  return <table aria-label={label} className={("ledger " + className).trim()} {...props}>{children}</table>;
}
