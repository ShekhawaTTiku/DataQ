// The development panel can be rebuilt from DESIGN.md without touching the app bundle.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
const path = name => new URL("../" + name, import.meta.url);
const { parse } = createRequire(path("frontend/package.json"))("yaml");
const text = readFileSync(path("DESIGN.md"), "utf8").replaceAll("\r", "");
const { colors, typography, rounded, motion, components } = parse(text.split("---")[1]);
const section = key => text.split("## " + key + "\n")[1].split("\n## ")[0].trim();
const named = key => key.replaceAll("-", " ").replace(/^./, c => c.toUpperCase());
const entries = (values, map) => Object.fromEntries(Object.entries(values).map(([key,v]) => [key, map(key,v)]));
const role = key => ({ink:"primary", red:"error", green:"success", mark:"secondary", "mark-wash":"secondary"})[key] ?? "neutral";
const ramps = {ink:["ink","ink-2","muted","edge","rule","wash","paper","sheet"],red:["red","red-wash"], mark:["mark","mark-wash"]};
const sample = {
  "button-primary": ["button", "Browse files"], "button-secondary": ["button","Adjust blueprint"],
  "button-link": ["button","Review fixes"], field:["input","Business purpose"],
  "step-current": ["nav","2 Context"], sheet:["custom","customer_email"],
  "alert-error": ["custom","The file could not be read. Choose another file."],
  "alert-caution": ["custom","Provisional. Check the column labels."],
};
const component = ([key, [kind, label]]) => {
  const token = components[key];
  const resolve = value => value?.replace(/\{colors\.([\w-]+)\}/g, (_, k) => colors[k]);
  const fill = resolve(token.backgroundColor) ?? "transparent";
  const border = key === "button-secondary" ? colors.ink : key === "field" ? colors.edge : "transparent";
  const name = named(key);
  const tag = kind === "input" ? "input" : kind === "button" ? "button" : "div";
  const html = tag === "input" ? '<label>' + label + ' <input class="example" /></label>' : '<'+tag+' class="example">'+label+'</'+tag+'>';
  const css = `.example {box-sizing:border-box; min-height:44px; color:${resolve(token.textColor)}; background:${fill}; border:1px solid ${border}; padding:${token.padding ?? "10px 12px"}; border-radius:${kind==="custom"||kind==="nav" ? 0 : rounded.control}; font:${kind==="button"?600:400} 15px/1.4 "Archivo Variable",sans-serif; ${key==="button-link"?"text-decoration:underline;padding:0":""} ${kind==="nav"?"outline:2px solid "+colors.ink:""} ${key==="sheet"?"border-top:2px solid "+colors.ink+";font-family:'IBM Plex Mono',monospace":""} ${key.startsWith("alert")?"border-left:2px solid "+(key==="alert-error"?colors.red:colors.ink):""}}`;
  return {name,kind,refersTo:key,description:label,html,css};
};
const rules = section("Do's and Don'ts").split("\n").map(l=>l.replace(/^- /,""));
const output = {
  schemaVersion:2, generatedAt:new Date().toISOString(), title:"DataQ design system",
  extensions:{
    colorMeta:entries(colors,(key,canonical)=>({role:role(key),displayName:named(key),canonical, tonalRamp:(ramps[key]??[key]).map(k=>colors[k])})),
    typographyMeta:entries(typography,(name,style)=>({displayName:named(name),purpose:style.fontFamily + " at " + style.fontSize})),
    shadows:[{name:"Dialog",value:"0 20px 80px #12281F33",purpose:"Help only"}],
    motion:Object.entries(motion).map(([name,value])=>({name,value,purpose:named(name)})),
    breakpoints:[{name:"Tiny below",value:"23rem"},{name:"Mid",value:"44rem"},{name:"Wide",value:"64rem"}],
  },
  components:Object.entries(sample).map(component),
  narrative:{northStar:"Redline",overview:section("Overview"),keyCharacteristics:section("Components").split("\n"),
    rules:["Colors","Typography","Layout","Elevation & Depth","Shapes","Marks","Motion"].map(name=>({name,body:section(name),section:name.split(" ")[0].toLowerCase()})),
    dos:rules.filter(line=>line.startsWith("Do ")),donts:rules.filter(line=>line.startsWith("Don't "))},
};
mkdirSync(path(".impeccable/"), {recursive:true});
writeFileSync(path(".impeccable/design.json"),JSON.stringify(output,null,2)+"\n");
