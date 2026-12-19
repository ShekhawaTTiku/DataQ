import {expect,test} from "@playwright/test";
import {button,plan,score} from "./v2-helpers";
import {readFileSync} from "node:fs";

test("compare retained analytics and reopen offline exports",async({page},info)=>{
  await plan(page,"distribution.csv");
  await score(page);
  await page.locator(".analytics > summary").click();
  await button(page,/Next row band/).click();
  await page.getByRole("combobox",{name:"Bin",exact:true}).press("ArrowDown");
  await button(page,/Next statistic/).click();
  await expect(page.getByText(/4 finite/)).toBeVisible();
  await button(page,/Select all fixes/).click();
  await button(page,/Clean and re-score/).click();
  await expect(page.getByText("Cleaned quality score")).toBeVisible();
  await page.locator(".analytics > summary").click();
  await expect(page.getByText(/3 finite/)).toBeVisible();
  for(const format of ["pdf","html","xlsx"]){
    await page.getByRole("combobox",{name:"Report format",exact:true}).selectOption(format);
    const pending=page.waitForEvent("download");
    await button(page,/Download report/).click();
    const download=await pending;
    const file=info.outputPath(download.suggestedFilename());
    await download.saveAs(file);
    const content=readFileSync(file);
    expect(content.length).toBeGreaterThan(500);
    if(format==="html"){
      const offline=await page.context().newPage();
      const requests:string[]=[];
      offline.on("request",r=>requests.push(r.url()));
      await offline.setContent(content.toString());
      await expect(offline.getByRole("heading",{name:"Histograms"})).toBeVisible();
      expect(requests).toEqual([]);
      await offline.close();
    }
  }
  await page.reload();
  await button(page,/^History$/).click();
  await page.getByLabel("File name").fill("distribution.csv");
  await page.getByRole("combobox",{name:"Run kind",exact:true}).selectOption("cleaned");
  await button(page,/Search runs/).click();
  await page.getByRole("row").filter({hasText:"distribution.csv"}).first().getByRole("button",{name:"Open run"}).click();
  await page.locator(".analytics > summary").click();
  await expect(page.getByText(/3 finite/)).toBeVisible();
  const saved=page.waitForEvent("download");
  await button(page,/Download report/).click();
  expect((await saved).suggestedFilename()).toContain("_quality_report.pdf");
});
