"use strict";
const fs=require("fs"), vm=require("vm"), assert=require("node:assert/strict");
const ui=vm.runInNewContext(fs.readFileSync("app/static/pace.js","utf8")+"\npaceScreen;");
assert.ok(ui.phaseLine({kind:"mp",outcome:"ok",first_ms:1234,total_ms:4100,phases:{judge:1070}}).includes("Судья"));
assert.ok(ui.phaseLine({kind:"turn",outcome:"interrupted",first_ms:null,total_ms:100,phases:{}}).includes("обрыв"));
assert.ok(!ui.phaseLine({kind:"turn",outcome:"ok",first_ms:null,total_ms:0,phases:{}}).includes("NaN"));
console.log("Диагностика — ok");
