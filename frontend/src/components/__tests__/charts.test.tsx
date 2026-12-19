import {render,screen} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {it,expect} from "vitest";
import {Histogram} from "../charts/Histogram";

it("keeps the last interval closed and zero counts visible",async()=>{
  const user=userEvent.setup();
  render(<Histogram bins={[{low:1,high:2,count:0,right_closed:false},{low:2,high:3,count:4,right_closed:true}]}/>);
  expect(screen.getByRole("status")).toHaveTextContent("[1, 2) · 0");
  await user.click(screen.getByRole("button",{name:"Next bin"}));
  expect(screen.getByRole("status")).toHaveTextContent("[2, 3] · 4");
  expect(screen.getByRole("img").outerHTML).not.toMatch(/Infinity|NaN/);
});
