import { expect, test, type Page } from "@playwright/test";
import axe from "axe-core";
import { attachRuntimeMonitors } from "../e2e/helpers";

async function check(page: Page, name: string, groups: Set<string>) {
  await page.mouse.move(0, 0);
  await page.evaluate(async () => {
    await document.fonts.ready;
    window.scrollTo(0, 0);
    await new Promise(requestAnimationFrame);
  });
  const state = await page.evaluate(async () => {
    const styles = new Set<string>();
    const issues = new Set<string>();
    const root = document.documentElement;
    if (root.scrollWidth > root.clientWidth) issues.add("Page overflow");
    if (document.getAnimations().length) issues.add("Unexpected motion");
    const controls = document.querySelectorAll<HTMLElement>("button,a[role=button],[class*=btn]");
    for (const el of controls) {
      if (!el.offsetHeight || el.matches(":disabled")) continue;
      const s = getComputedStyle(el);
      styles.add([s.backgroundColor,s.border,s.color,s.borderRadius,s.height,s.padding].join("|"));
      if (el.offsetHeight < 44 || el.offsetWidth < 44) issues.add("Target size " + el.className);
    }
    if (document.querySelectorAll(".button-primary").length > 1) issues.add("Multiple primary actions");
    for (const el of document.querySelectorAll<HTMLElement>("body *")) {
      if (!el.offsetHeight) continue;
      const s = getComputedStyle(el);
      if (s.boxShadow !== "none" && el.tagName !== "DIALOG") issues.add("Shadow on " + el.tagName);
      if (s.backdropFilter !== "none" || s.backgroundImage.includes("linear-gradient(")) issues.add("Effect on " + el.tagName);
      const font = s.fontFamily.split(",")[0].replaceAll('"',"");
      if (!["Archivo Variable","IBM Plex Mono"].includes(font)) issues.add("Font " + font);
    }
    const results = await window.axe.run(document, {runOnly:{type:"tag",values:[
      "wcag2a","wcag2aa","wcag21a","wcag21aa","wcag22aa","best-practice"
    ]}});
    for (const v of results.violations) {
      if (v.impact === "critical" || v.impact === "serious" || v.tags.some(t => t.startsWith("wcag")))
        issues.add(v.id + " " + v.nodes[0].target.join(", "));
    }
    return {styles:[...styles], issues:[...issues]};
  });
  for (const group of state.styles) groups.add(group);
  expect.soft(state.issues, name).toEqual([]);
}

for (const [width,height] of [[1440,900],[1024,768],[768,1024],[390,844],[320,568]]) {
  test.describe("Redline at " + width, () => {
    test.use({viewport:{width,height}, reducedMotion:"reduce", hasTouch: width < 500, isMobile: width < 500});
    test("keeps each step usable and renders only the approved controls and marks", async ({page}) => {
      const monitor = attachRuntimeMonitors(page, {allow4xx: true});
      const groups = new Set<string>();
      const inspect = (label:string) => check(page,label,groups);
      const b = (name: string | RegExp) => page.getByRole("button",{name,exact:typeof name === "string"});
      await page.addInitScript({ content: axe.source });
      await page.goto("/");
      await expect(page.getByText("Local mode",{exact:true})).toBeVisible();
      await expect(b(width < 500 ? "Choose a file" : "Browse files")).toBeInViewport({ratio:1});
      await inspect("Upload");
      await b("Help").click();
      await inspect("Help");
      await b("Close help").click();
      await page.locator("input[type=file]").setInputFiles({name:"wrong.bin",mimeType:"application/octet-stream",buffer:Buffer.from("invalid")});
      await expect(page.getByRole("alert")).toContainText("Unsupported file format");
      const rejected = page.waitForResponse(r => r.url().endsWith("/datasets/upload"));
      await page.locator("input[type=file]").setInputFiles({name:"wrong.txt",mimeType:"text/plain",buffer:Buffer.from("invalid")});
      expect((await rejected).status()).toBe(400);
      await expect(page.getByRole("alert")).toContainText("TXT must have");
      await inspect("Error");
      await b(/Sales orders/).click();
      await b(/Continue to context/).waitFor();
      await inspect("Profile");
      await page.getByLabel("Filter columns").fill("not-a-column");
      await inspect("Empty");
      await b("Clear search").click();
      await page.locator(".preview-disclosure summary").click();
      await page.getByRole("region",{name:"Preview rows"}).waitFor();
      await inspect("Preview");
      await b(/Continue to context/).click();
      await inspect("Context");
      await page.locator("#ctx-domain").selectOption("Sales / CRM");
      await page.locator("#ctx-purpose").fill("Check order tracking");
      await page.locator(".optional summary").click();
      await page.locator("#ctx-pk").selectOption("order_id");
      await inspect("Context with key");
      await b(/Generate local/).click();
      await b("Run quality checks").waitFor();
      await inspect("Blueprint");
      // A full-page capture forces a second layout. CSS height alone can pass
      // even when Chrome has dropped all six segments from that layout.
      await page.screenshot({fullPage:true});
      const fills = page.locator(".weight-part .weight-fill");
      await expect(fills).toHaveCount(6);
      await expect(page.locator(".weight-part .weight-fill.hatch")).toHaveCount(3);
      expect(await fills.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height)))
        .toEqual([16,16,16,16,16,16]);
      await page.locator("#weight-completeness").fill("39.5");
      await inspect("Invalid total");
      await page.locator("#weight-uniqueness").fill("1");
      await expect(page.locator(".weight-part").nth(1).locator(".weight-caption .number")).toBeHidden();
      await expect(page.locator("#weight-uniqueness")).toHaveValue("1");
      await b("Restore weights").click();
      await page.locator(".rules summary").click();
      await inspect("Rules");
      await b("Run quality checks").click();
      await expect(page.locator(".numeral")).toHaveText("96.89");
      await expect(page.locator(".point-strip")).toHaveAttribute("data-segmented","true");
      await expect(page.locator(".point-segment")).toHaveCount(3);
      const spans = await page.locator(".earned rect").evaluateAll(nodes =>
        nodes.reduce((total,el)=>total+Number(el.getAttribute("width")),0));
      expect(spans/10).toBeCloseTo(96.89,2);
      await inspect("Dashboard");
      await b("Completeness").click();
      await page.locator(".unassessed summary").click();
      await page.locator(".settings > summary").click();
      await inspect("Evidence");
      await expect(page.locator(".fix-list input:checked")).toHaveCount(0);
      await page.locator(".fix-list input").first().check();
      await b("Clean and re-score").click();
      await expect(page.locator(".numeral")).toHaveText("97.13");
      await inspect("Partial clean");
      await b("Change fixes").click();
      await expect(page.locator(".fix-list input:checked")).toHaveCount(1);
      await b("Select all fixes").click();
      await inspect("Selected");
      await b("Clean and re-score").click();
      await expect(page.locator(".numeral")).toHaveText("100.00");
      await expect(page.locator(".retention")).toContainText("Kept 13 of 20 rows");
      await inspect("Cleaned");
      expect([...groups]).toHaveLength(3);
      await page.evaluate(() => document.documentElement.style.fontSize="200%");
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await expect(page.locator(".numeral")).toHaveCSS("white-space","nowrap");
      await page.emulateMedia({forcedColors:"active",reducedMotion:"reduce"});
      await b("Change fixes").focus();
      await expect(b("Change fixes")).toHaveCSS("outline-width","3px");
      monitor.assertClean();
    });
  });
}

test("a non-reconciling response keeps the server score and falls back to a single strip", async ({page}) => {
  await page.route("**/score", async route => {
    const response = await route.fetch();
    const json = await response.json();
    json.overall_score = 71.34;
    await route.fulfill({response,json});
  });
  await page.goto("/");
  await page.getByRole("button",{name:/Sales orders/}).click();
  await page.getByRole("button",{name:/Continue to context/}).click();
  await page.locator("#ctx-domain").selectOption("Other");
  await page.locator("#ctx-purpose").fill("Test reconciliation");
  await page.getByRole("button",{name:/Generate local/}).click();
  await page.getByRole("button",{name:"Run quality checks"}).click();
  await expect(page.locator(".numeral")).toHaveText("71.34");
  await expect(page.locator(".point-strip")).toHaveAttribute("data-segmented","false");
  await expect(page.locator(".earned rect")).toHaveCount(1);
  await expect(page.locator(".dimension-row").first()).toBeVisible();
});
