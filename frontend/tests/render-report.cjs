// Offline React rendering against an exported 2.4 run, no external services.
const fs=require("node:fs"),ts=require("typescript"),React=require('react');
const assert=require("node:assert/strict"), {renderToStaticMarkup}=require("react-dom/server");
for (const ext of [".ts",".tsx"]) require.extensions[ext]=function(mod,file){
  mod._compile(ts.transpileModule(fs.readFileSync(file,"utf8"),{fileName:file,compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX}}).outputText,file)
};
const Results=require("../components/ResultsPanel.tsx").default;
const Brief=require("../components/Brief.tsx").default;
const report=JSON.parse(fs.readFileSync(process.argv[2],"utf8"));
for(const activeStrategyId of ['baseline','closure','managed_diversion']){
  const html=renderToStaticMarkup(React.createElement(Results,{report,activeStrategyId}));
  assert(html.includes('Baseline road use'));assert(html.includes(report.exposure.message));
  assert(!html.includes('NaN'));
}
const print=renderToStaticMarkup(React.createElement(Brief,{r:report}));
assert(print.includes(report.exposure.message));assert(!print.includes('NaN'));
console.log('PASS: three policy views and print brief for',report.id)
