"""Дневник, история и канон."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from stack import test_interrupted as t
from app import journal, storage, turn
from app.main import app
from fastapi.testclient import TestClient
tc=TestClient(app)
g=t._game()
url="/api/games/"+g["id"]+"/journal"
def add(**kw):
    r=tc.post(url,json=kw)
    assert r.status_code==200,r.text
    return r.json()
assert tc.post(url,json={"kind":"bookmark","index":12}).status_code==404
add(kind="bookmark",index=0)
d=add(kind="promise",text="Вернуть амулет",due=1)
assert "Вернуть амулет" in turn._history(storage.load(g["id"]))[0]["content"]
assert tc.get(url).json()["marks"]==[0]
with t.patched(tokens=["Он исчезает."],state={"hp_change":-2}):
    t._turn(tc,g["id"])
j=tc.get(url).json()
assert j["turn"]==1 and j["changes"][0]["hp"]==-2 and "исчезает" in j["recap"]
row=j["entries"][0]
assert tc.patch(url+"/"+row["id"]).status_code==200
assert "Вернуть амулет" not in journal.context(storage.load(g["id"]),"")
add(kind="fact",title="Башня",text="Стоит")
add(kind="fact",title="Башня",text="Пала")
g=storage.load(g["id"])
assert "Пала" in journal.context(g,"") and "Стоит" not in journal.context(g,"")
world={"lore":[{"title":"Башня","content":"Древняя башня стоит."}]}
journal.contribute(world,g)
assert world["lore"][0]["content"]=="Пала"
assert tc.get(url).json()["entries"][0]["source"] and tc.get(url).json()["entries"][0]["ts"]
print("Дневник и канон — ok")
