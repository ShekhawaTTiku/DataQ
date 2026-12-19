---
name: DataQ
description: 'Redline. Ledger ink on cool paper, red only where the data is wrong. Inspect, score and clean tables locally.'
colors:
  ink: '#12281F'
  ink-2: '#3A4A41'
  muted: '#55645B'
  paper: '#F3F4F1'
  sheet: '#FFFFFF'
  wash: '#E9ECE7'
  rule: '#D3D8D1'
  edge: '#78857D'
  red: '#C8321E'
  red-wash: '#FBE9E5'
  green: '#0E6B3F'
  mark: '#FFE066'
  mark-wash: '#FFF4BD'
typography:
  numeral:
    fontFamily: 'Archivo Variable'
    fontSize: 'clamp(3.5rem, 22cqi, 10rem)'
    fontWeight: 600
    fontStretch: '122%'
    lineHeight: 0.9
    letterSpacing: '-0.04em'
  display:
    fontFamily: 'Archivo Variable'
    fontSize: 'clamp(2.25rem, 1.5rem + 3.2cqi, 4rem)'
    fontWeight: 650
    fontStretch: '108%'
    lineHeight: 1.02
    letterSpacing: '-0.035em'
  heading:
    fontFamily: 'Archivo Variable'
    fontSize: 'clamp(1.625rem, 1.2rem + 1.6cqi, 2.5rem)'
    fontWeight: 650
    fontStretch: '104%'
    lineHeight: 1.1
    letterSpacing: '-0.03em'
  title:
    fontFamily: 'Archivo Variable'
    fontSize: '1.25rem'
    fontWeight: 620
    lineHeight: 1.25
    letterSpacing: '-0.015em'
  body:
    fontFamily: 'Archivo Variable'
    fontSize: '1rem'
    fontWeight: 400
    lineHeight: 1.55
  action:
    fontFamily: 'Archivo Variable'
    fontSize: '0.9375rem'
    fontWeight: 600
    lineHeight: 1.35
  detail:
    fontFamily: 'Archivo Variable'
    fontSize: '0.875rem'
    fontWeight: 400
    lineHeight: 1.5
  data:
    fontFamily: 'IBM Plex Mono'
    fontSize: '0.875rem'
    fontWeight: 400
    lineHeight: 1.45
  data-sm:
    fontFamily: 'IBM Plex Mono'
    fontSize: '0.8125rem'
    fontWeight: 400
    lineHeight: 1.4
rounded:
  none: '0'
  control: '4px'
  dialog: '8px'
spacing:
  xs: '4px'
  sm: '8px'
  gap: '12px'
  md: '16px'
  lg: '24px'
  xl: '32px'
  section: '48px'
  chapter: '96px'
motion:
  control: '160ms'
  state: '220ms'
  shift: '320ms'
  fill: '700ms'
  ease-out: 'cubic-bezier(.2,.75,.25,1)'
  ease-in-out: 'cubic-bezier(.65,0,.35,1)'
components:
  button-primary:
    backgroundColor: '{colors.ink}'
    textColor: '{colors.sheet}'
    typography: '{typography.action}'
    rounded: '{rounded.control}'
    height: '44px'
    padding: '0 20px'
  button-primary-hover:
    backgroundColor: '#2A3B32'
  button-primary-disabled:
    backgroundColor: '{colors.rule}'
    textColor: '{colors.muted}'
  button-secondary:
    backgroundColor: '{colors.sheet}'
    textColor: '{colors.ink}'
    typography: '{typography.action}'
    rounded: '{rounded.control}'
    height: '44px'
    padding: '0 20px'
  button-secondary-hover:
    backgroundColor: '{colors.mark-wash}'
  button-link:
    textColor: '{colors.ink}'
    typography: '{typography.action}'
  field:
    backgroundColor: '{colors.sheet}'
    textColor: '{colors.ink}'
    rounded: '{rounded.control}'
    typography: '{typography.body}'
    height: '44px'
    padding: '10px 12px'
  step-current:
    backgroundColor: '{colors.mark-wash}'
    textColor: '{colors.ink}'
  sheet:
    backgroundColor: '{colors.sheet}'
    textColor: '{colors.ink}'
    rounded: '{rounded.none}'
  alert-caution:
    backgroundColor: '{colors.mark-wash}'
    textColor: '{colors.ink}'
  alert-error:
    backgroundColor: '{colors.red-wash}'
    textColor: '{colors.ink}'
---

# DataQ design system

## Overview

**Redline** treats a dataset as a worksheet under review. The analyst should be able to trace a grade to a check, then see which records a proposed fix would remove. Lead with the verdict, follow with the evidence and keep the next action near the decision.

Give each step one focal point. Upload demonstrates three findings in a fictional sheet. Context shows exactly what the selected planner receives. Blueprint lays out the configured weights. Dashboard pairs the returned score with a Point Strip and a ledger of findings.

These rules govern the DataQ interface. Use [PRODUCT.md](PRODUCT.md) for workflow and privacy constraints. Inspect tokens and states on the development-only `/__system` page, and validate CSS tokens against this specification with `npm --prefix frontend run design:lint`.

## Colors

- **Paper and sheet.** Put narration, headings and the verdict on cool paper. Reserve white for evidence, forms, the example sheet and Help.
- **Ink and structure.** Use ink for actions and primary text, ink-2 for explanations and muted for captions. Wash identifies table headers. Rule separates rows. Edge defines interactive borders. Set required instructions in readable text beside the control.
- **Selection.** Use mark for selected text and the active cloud mode. Use mark-wash behind current steps, linked evidence, drop targets, interactive row highlights and cautions. Keep the text in ink.
- **Findings.** Reserve red for findings, their unearned ticks and errors. Give each mark a nearby word, a count or an accessible description. A provisional warning sits above the verdict on mark-wash with a 2px ink left rule. An error uses red-wash, a 2px red left rule and a flag.
- **Ratings.** Print the server rating verbatim. Excellent and Good use a check in ink. Needs Attention uses a flag, red text and a 1px red outline. Critical uses a white flag and white text on red. A positive rating and check turn green only when both the issue count and failed count are zero. Apply the same condition to the cleaned double rule. Keep unresolved findings visible after partial cleaning.

Use the palette, radii and shadow from this system in the Tailwind theme. Recheck contrast whenever a token or its background changes. Target WCAG 2.2 AA, including 3:1 for control boundaries and focus indicators.

## Typography

Serve the Latin Archivo Variable weight and width axes and IBM Plex Mono 400 and 500 locally through Fontsource and Vite. Use `font-display: swap` and preload Archivo and regular Plex. Follow Archivo with Helvetica Neue, Arial and sans-serif. Follow Plex with ui-monospace, SF Mono, Menlo, Consolas and monospace.

| Role | Use |
| --- | --- |
| Numeral | The returned overall or cleaned score only. Archivo at weight 600 and 122% width keeps the decimal and similar digits distinct. Keep both decimal places, including `100.00`, on one line. |
| Display, heading, title | Use display for the Upload headline, heading for pages and sections, and title for groups and the rating word. Balance headings. |
| Body, action, detail | Set prose, controls, navigation, labels, instructions and captions in Archivo. Use sentence case and plain verbs. Limit paragraphs to 68ch and use pretty wrapping. |
| Data, data-sm | Set file and column names, cell contents, identifiers, counts and comparable numbers in Plex. Use tabular figures. Reserve the smaller size for scale marks and the example grid. |

Body text and inputs start at 16px, detail at 14px and scale marks at 13px. Let long names wrap. At tiny widths a profile count may separate from its percentage. Keep individual values legible.

## Layout

Center a maximum 70rem of content within gutters of `clamp(16px, 4cqi, 48px)`. Align words left and comparable values right. Use 24px column gaps, 48px section breaks and 96px between teaching sections. Narrow layouts reduce the latter two gaps to 32px and 48px. Query the app container in rem so enlarged type changes the layout. The 56px minimum brand header scrolls away.

| App width | Layout and behavior |
| --- | --- |
| At least 64rem | Twelve columns. Upload splits 5 and 7. Context, fixes and changes split 4 and 8. Above 520px viewport height, pin the steps at the top and short rails 72px below it. |
| 44rem to below 64rem | Eight columns. Stack the sections. Keep the example sheet, Point Strip labels and aligned tables. Put the fix count and submission after the list. |
| Below 44rem | One column. Show all four step positions and the current label. Stack ledger rows with local labels. Hide the example sheet, sample field names and strip labels. Fold the three teaching sections into How it works. |
| Below 23rem | Hide the stack mark and keep the DataQ wordmark, release the Help header and stack diagnostics and dimension values in one column. Fit the dashboard numeral with `min(21cqi, 10rem)`. |

**Action placement.** Profile and Context actions follow their fields in normal flow. On screens taller than 520px with an app width from 23rem to below 44rem, only the Blueprint and fixes action bars stick to the bottom. Release the Blueprint bar while an input has focus. Leave room for the bottom safe area. On wide layouts, release rails containing alerts below 740px height and the Context rail with its cloud ledger below 800px. Keep focused content clear of sticky elements.

**Long tables.** Let up to eight records flow with the page. Give longer profile, rule, fix, change and diagnostic lists a named keyboard-scrollable region and an explicit expand or collapse control. Only the opt-in preview scrolls horizontally inside its labeled region. Keep the page within the viewport at 320px and with enlarged text.

## Elevation & Depth

Separate sections with space and 1px rules. Give ledgers a 2px ink top edge. Only the native Help dialog uses a shadow (`0 20px 80px #12281F33`) and backdrop (`#12281F99`). Use solid colors throughout.

## Shapes

Use square sheets, 4px controls and an 8px dialog. Preserve the brand mark geometry in ink. Set the DataQ wordmark on one baseline with the Q at 1.5 times the size of Data. Use six functional icons only. Upload and Download identify file transfers. Check indicates completion or confirms a state. ChevronRight signals disclosure. TriangleAlert identifies cautions. X closes Help.

## Marks

| Mark | Meaning |
| --- | --- |
| 10px corner flag | A finding or error with a text equivalent |
| 1.5px ink strike | A selected removal or superseded value, including wrapped text |
| 2px ink selection box | Current step, selected worksheet, active cell, linked evidence or drop target |
| 3px double rule | A total in the ledger. Two strokes also identify the cleaned verdict. |
| Diagonal hatch | A missing cell, empty sheet, inactive check or unassessed dimension |
| 100 ticks | One point per tick. Ink shows the earned part. Outline the remainder in red for segments with findings and in rule otherwise. |

**Point Strip.** Draw a single repeating SVG scale with shared fractional boundaries. Each assessed segment spans its effective weight. Its earned span is `effective_weight × score ÷ 100` in chart coordinates. Use only evaluated dimensions with a score. Require at least one, finite scores and effective weights in the range 0–100, weights totaling 100 and earned spans totaling the returned score. Both totals allow a tolerance of 0.01. If any check fails, draw one unsegmented strip using the returned overall score.

Keep the numeric verdict and evidence visible regardless of geometry. Use an image role and accessible description with the returned overall and assessed scores. Put 0, 50 and 100 below the track. When labels fit, link each segment label to its dimension row. Keep the segment boundaries on narrow layouts. The teaching example uses a blank scale without any assigned grade.

## Components

- **Actions.** Use `Button` for primary, secondary and link actions. Give each task one primary and each action one entry point. Use ink fill for primary, white with a 1px ink border for secondary and an underline for links. On focus or fine-pointer hover, apply ink-hover, mark-wash or a thicker underline respectively. A disabled primary uses rule and muted with an adjacent reason. Keep targets at least 44px and the secondary Help close control 44px square.
- **Focus and navigation.** Start with Skip to workspace. Use a 3px ink focus ring with 3px offset, inset inside clipped regions. Keep connection or planning mode beside Help. Use an ordered progress list with four cells, a check for completed steps and `aria-current="step"` for the current step. Lock unavailable steps and conflicting actions during requests. Move focus to the destination heading. Show file name, dimensions and selected worksheet below the steps from profile through comparison.
- **Upload.** Provide one target and a keyboard-operable picker for one CSV, XLSX, XLS, TXT, JSON, XML or Parquet file up to 50 MiB. Use a dashed edge and Browse files for a fine pointer with hover, a solid edge and Choose a file on touch. Keep the headline, summary and action in the first phone viewport. Label the HTML example as fictional. Give the hidden grid a text equivalent and visible legend. Read column names and sample sizes from the bundled files. Make each sample row one target. Flag only Sales orders. State that saved files and results survive starting over. Explain cleaned XLS to XLSX and TXT, JSON, XML and Parquet to CSV conversion in Help and at cleaning and download.
- **Ledgers and filters.** Use semantic tables, wash headers, ruled rows and `aria-expanded` on row controls. Highlight interactive rows on focus within and fine-pointer hover. In the profile, pair each count with its returned percentage. Missing uses all rows and distinct uses populated entries. When a search yields no rows, announce “No columns match” and provide Clear search to reset both filters and focus the search field.
- **Forms and profile.** Keep visible labels, associated help and flagged field errors. Use native inputs, radios, checkboxes, selects and ranges. Pair dragging with a keyboard alternative. Show sheet sizes beside radios and disable empty sheets. Flag possible header shifts above the ledger. Keep the raw preview closed until explicitly opened. Reset preview, answers, planning choice and downstream results on a new file or sheet.
- **Context.** Require a domain and purpose before unlocking optional questions. Default to local planning. When cloud planning is available and selected, show the dataset-specific sharing ledger under the radios. List table dimensions, column names, inferred types, null and unique counts and percentages, and context answers. Exclude rows, cell values, previews, bounds, file names and sheet names. Explain the local fallback. Require a new plan after answers or mode change.
- **Blueprint.** Show the actual planner, model when applicable and any fallback reason. Pair the configured weight bar with a ledger of native ranges, numbers, rationales and enabled checks. Update it directly on edits. Apply inline-size containment only to `.weight-caption` so the 16px ink or hatched fill stays visible in full-page captures. Hide the caption text when its container is narrower than 4rem. At app widths below 64rem hide the names and below 44rem hide all captions. Keep every exact value in the ledger. Put Normalize weights beside an invalid total and Restore weights above the bar. Keep suggested rules closed initially and group more than twelve by dimension. Require explicit approval to run checks.
- **Dashboard.** Place the provisional caution before the numeral, followed by the rating, finding count, Point Strip and assessed rows. Expand a dimension for configured and effective weights, checks and findings. Consolidate unassessed dimensions into one hatched Why disclosure with returned reasons and N/A. Keep saved settings, source fingerprint, rule decisions and searchable diagnostics available when supplied.
- **Cleaning.** Review fixes focuses Clean a copy. Start with nothing selected. Group by dimension, show affected rows and use a select only for real choices. Changing a choice selects the fix. Explain blocked or overlapping removals. Keep the original score and file intact. Compare both saved scores, show retained rows, grouped removals, excluded checks and remaining findings. Review changes focuses What changed. Offer one download there in the returned format. Change fixes returns to the prior choices.
- **Feedback.** Announce busy states and replace action labels in place. Use `RequestError` for failed operations. Translate network failures into a server connection message with a check-and-retry instruction. For other failures, pair the error with a remedy specific to the operation. Focus the alert and preserve the current work for retry. A failed startup health check instead offers Refresh this page. Keep notes plain with a bold Note label.
- **Disclosure and Help.** Use native details with a full-width summary. Move focus into the opened content when the summary had focus. Open Help as a native modal dialog and return focus to its trigger on close. Reuse the privacy ledger and six dimension definitions from Upload. Keep the method sections off the working screens after a file loads.

## Motion

Use only the registry below. Tag animated roots with `data-motion`. Use CSS, Web Animations and progressive View Transitions. Apply ease-out for arrivals and ease-in-out for travel. Finish running sequences or skip snapshots on new input, resize or a motion preference change. Render the update once even when transitions are unavailable. Key score sequences by run ID. Keep the number at its returned value throughout.

| ID | Trigger and presentation |
| --- | --- |
| M1 | On the first visible example after fonts load, move the box to each of three fictional cells over 360ms. Update the caption instantly, stamp each flag over 180ms, dwell 500ms and fade the box over 160ms at the end. Finish on interaction. Keep the flags. |
| M2 | On fine-pointer drag, switch to the selection outline, apply the wash in 160ms and sink the example 6px to 35% opacity over 220ms. Reverse on exit. |
| M3 | On first file acceptance, replace the example with the file name, size and M10 indeterminate line. Say “Reading rows. Computing SHA-256.” The fingerprint supports later change detection. Show dimensions only when the profile returns and move the file context into place over 320ms where supported. |
| M4 | Move the step selection over 220ms. On step navigation crossfade content with a directional 12px translation over 120ms out and 220ms in. Keep the shell and file context steady. |
| M5 | Once per original run, reveal earned ticks over 700ms, reveal outlines at 500ms for 180ms and stamp up to six finding flags in reading order from 700ms, 160ms each and 80ms apart. |
| M6 | Strike selected fixes over 180ms and reverse over 120ms. Update the politely announced count immediately. |
| M7 | Once per cleaned run, place the scores in 320ms and strike the original over 180ms starting at 220ms. Reveal recovered spans only where segment positions and widths stayed fixed, over 360ms with a 40ms stagger. Remove resolved flags at 560ms over 160ms. Finish the double rule with two 120ms strokes starting at 880ms and 960ms. Keep unresolved flags. |
| M8 | Highlight matching segments, rows and groups immediately on focus or fine-pointer hover. Release after 120ms. |
| M9 | Rotate the disclosure chevron over 160ms and interpolate content size over 220ms where supported. Otherwise use native disclosure behavior. |
| M10 | After 250ms pending, sweep one 2px line every 1.1s linearly until the request resolves. This is the only loop. Reduced motion keeps the text and a static line at 40% opacity. |
| M11 | Change action colors and underline over 160ms. Press 1px over 90ms, keeping the sample hit area anchored. Fade the Help backdrop over 160ms and raise the panel 8px over 180ms. Close in 120ms. |

Reduced motion renders the final state immediately, including View Transition snapshots. In forced colors use system colors for focus, selection, hatch, flags, outlines and ticks. Keep a static line-through in both modes.

## Do's and Don'ts

- Do check the production build, keyboard paths, errors, contrast, forced colors and motion guards with isolated offline storage and synthetic examples.
- Do inspect 1440×900, 1024×768, 768×1024, 390×844 and 320×568 layouts, including enlarged text.
- Do keep the sharing ledger, scores, hashes, exclusions and download filenames faithful to the server.
- Don't add decorative loops, scroll effects, gradients, card grids, tracked labels, extra action variants or remote runtime assets.
- Don't derive a grade, projected improvement, score delta or points lost in the browser. The editor changes configuration. The server owns effective weights and scoring.
- Don't claim that the upload was verified or show a percentage for SHA-256 computation.

## Local evidence and history

Keep statistics collapsed after the profile and diagnostics. Use ink SVG marks, hatching for missing bands and neutral circles for candidates. Provide native selection, exact text and ledger access. Rule Studio applies a revision before approval. Template mode stays local. History preserves the wizard and offers read-only evidence with separate report and verified data downloads. Break trend lines at configuration changes and missing scores.
