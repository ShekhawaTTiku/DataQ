import {expect,test} from "@playwright/test";
import axe from "axe-core";
import {button,plan,score} from "./v2-helpers";

for(const [width,height] of [[1440,900],[1024,768],[768,1024],[390,844],[320,568]]){
  test.describe("Local evidence "+width,()=>{
    test.use({viewport:{width,height},reducedMotion:"reduce",hasTouch:width<500});
    test("supports keyboard retry, contrast and narrow ledgers",async({page})=>{
      await page.addInitScript({content:axe.source});
      await plan(page,"layout.csv");
      const brand=page.getByRole("img",{name:"DataQ"});
      await expect(brand).toHaveText("DataQ");
      await expect(brand.locator(".wordmark")).toBeVisible();
      expect(await brand.evaluate(el=>parseFloat(getComputedStyle(el.querySelector(".brand-q")!).fontSize)/
        parseFloat(getComputedStyle(el.querySelector(".wordmark")!).fontSize))).toBeCloseTo(1.5);
      await score(page);
      await page.route("**/analytics?*",route=>route.abort(),{times:1});
      await page.locator(".analytics > summary").press("Enter");
      await expect(page.getByRole("alert")).toBeFocused();
      await button(page,/Retry statistics/).click();
      await expect(page.getByRole("img",{name:"Frequency by interval"})).toBeVisible();
      if(width<500)await button(page,/Next bin/).tap();
      const violations=await page.evaluate(async()=> (await window.axe.run(document,{runOnly:{type:"tag",values:["wcag2a","wcag2aa","wcag21aa","wcag22aa"]}})).violations.map(v=>v.id));
      expect(violations).toEqual([]);
      await page.emulateMedia({forcedColors:"active"});
      await page.evaluate(()=>{document.documentElement.style.fontSize="200%"});
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
      await button(page,/^History$/).click();
      await expect(page.getByRole("heading",{name:"Run history"})).toBeFocused();
      expect(await page.locator(".button-primary").count()).toBeLessThanOrEqual(1);
    });
  });
}
