import {expect,type Page} from "@playwright/test";

export const button=(page:Page,name:RegExp)=>page.getByRole("button",{name});
export async function context(page:Page,name:string,raw="amount,cap,label\n1,5,A\n2,6,B\n9,7,A\n4,8,\n"){
  await page.goto("/");
  await page.locator("input[type=file]").setInputFiles({name,mimeType:"text/csv",buffer:Buffer.from(raw)});
  await button(page,/Continue to context/).click();
  await page.locator("#ctx-domain").selectOption("Sales / CRM");
  await page.locator("#ctx-purpose").fill("Check order amounts");
}
export async function score(page:Page){
  await button(page,/Run quality checks/).click();
  await expect(page.getByRole("heading",{name:"Quality dashboard"})).toBeVisible();
}
export async function plan(page:Page,name:string){
  await context(page,name);
  await button(page,/Generate local/).click();
  await expect(button(page,/Run quality checks/)).toBeEnabled();
}
