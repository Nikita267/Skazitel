const fs=require("fs"), vm=require("vm"), assert=require("node:assert/strict");
const j=vm.runInNewContext(fs.readFileSync("app/static/journal.js","utf8")+"\njournalScreen;");
j.game={messages:[{content:"Ёж",archived:true},{content:"Дуб"}],codex:[{title:"Берег",text:"Ёж"}],lore:[{title:"Лёша",content:"Еж"}]};
assert.equal(j.journalHits("еж").length,3);
assert.equal(j.journalHits("дуб")[0].index,1);
assert.equal(j.journalHits("лес").length,0);
console.log("Поиск по истории — ok");
