import {expect,test} from "@playwright/test";
import {button,plan,score} from "./v2-helpers";

test("reopen recurring runs while preserving the active draft",async({page})=>{
  const name="series-"+Date.now()+".csv";
  for(let i=0;i<2;i++){await plan(page,name);await score(page)}
  await button(page,/Select all fixes/).click();
  await button(page,/Clean and re-score/).click();
  await expect(page.getByText("Cleaned quality score")).toBeVisible();
  await plan(page,"draft.csv");
  await page.getByText("Rule studio",{exact:true}).click();
  await button(page,/Add accuracy rule/).click();
  await page.getByLabel("Maximum",{exact:true}).fill("42");
  await button(page,/^History$/).click();
  await page.getByLabel("File name").fill(name);
  await page.getByRole("combobox",{name:"Run kind",exact:true}).selectOption("original");
  await button(page,/Search runs/).click();
  await expect(button(page,/^Open run$/)).toHaveCount(2);
  await button(page,/^Trends$/).first().click();
  await page.getByRole("combobox",{name:"Run kind",exact:true}).selectOption("cleaned");
  await expect(page.getByText(/One run\./)).toBeVisible();
  await page.getByRole("combobox",{name:"Run kind",exact:true}).selectOption("original");
  await page.getByRole("combobox",{name:"Group by",exact:true}).selectOption("schema");
  await expect(button(page,/Open selected run/)).toBeVisible();
  await page.getByRole("combobox",{name:"Group by",exact:true}).selectOption("source");
  await button(page,/Next run/).click();
  await page.getByRole("combobox",{name:"Dimension",exact:true}).selectOption("timeliness");
  await expect(page.locator(".trend-plot output")).toContainText("N/A");
  await button(page,/Open selected run/).click();
  await expect(button(page,/Download report/)).toBeVisible();
  await expect(button(page,/Review fixes/)).toHaveCount(0);
  await button(page,/Return to analysis/).click();
  await expect(page.getByLabel("Maximum",{exact:true})).toHaveValue("42");
});
