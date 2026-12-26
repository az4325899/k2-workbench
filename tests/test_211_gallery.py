"""Offline 2.11 release checks: DB migrations, gallery index, sharing and file life cycle."""
import io
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import core
from png_privacy import strip_png
from tools import rollback_db


@pytest.fixture
def lab(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    db = core.DBH(str(tmp_path / "sample.db"))
    for mod in (app, core):
        monkeypatch.setattr(mod, "DB", db)
        monkeypatch.setattr(mod, "OUT_ROOT", str(out))
    monkeypatch.setattr(app, "TRASH_DIR", str(out / "_trash"))
    db.set_settings({"outDir": str(out)})
    client = TestClient(app.app)
    def add(rel, batch=1, sharp=False, text=True, tags=None):
        p = out / rel
        p.parent.mkdir(exist_ok=True, parents=True)
        png = PngInfo()
        if text:
            png.add_text('prompt','sample')
        Image.new('RGBA',(40,30),(10,50,80,120)).save(p,pnginfo=png)
        snap = {"unet":"sample"}
        if sharp:
            snap["sharpenVariant"] = Path(core.sharpen_image(str(p),30)).name
        tid = db.x("INSERT INTO tasks(batch_id,status,creation_source) VALUES(?,'completed',?)",
                   (batch,json.dumps({"tags":tags or [],"origin":"manual"})))
        iid = db.x("INSERT INTO images(batch_id,task_id,path,thumb,loras,snapshot,w,h,ratio) VALUES(?,?,?,?,?,?,40,30,'4:3')",
                   (batch,tid,str(p),str(p.with_suffix('.jpg')),json.dumps([{'name':'a'},{'name':'b'}]),json.dumps(snap)))
        return iid,p
    yield client, db, add
    client.close()


def test_no_overwrite_private_copy_and_inspect(lab):
    client, _, add = lab
    a,p = add("a/same.png", text=False)
    b,q = add("b/same.png")
    before=[p.read_bytes(),q.read_bytes()]
    body={"ids":[a,b,999]}
    out=client.post('/api/export',json=body).json()
    dest=Path(out['dest'])
    assert out['exported']==2 and len(list(dest.glob('*.png')))==2
    assert out['failed'][0]['id']==999
    repeat=client.post('/api/export',json=dict(**body,dest=str(dest))).json()
    assert repeat['exported']==2 and len(list(dest.glob('*.png')))==4
    result=client.post('/api/share/inspect',json=body).json()
    assert [r['status'] for r in result['items']]==['clean','recipe','error']
    private=client.post('/api/share/export',json=body).json()
    assert private['private'] and private['exported']==2 and private['dest']!=out['dest']
    for f in private['files']:
        assert 'same' not in f['name']
        data=(Path(private['dest'])/f['name']).read_bytes()
        assert data==strip_png(before[0 if f['id']==a else 1])
    assert client.get('/api/share/png',params={'id':b}).content==strip_png(before[1])
    assert [p.read_bytes(),q.read_bytes()]==before
    q.write_bytes(b'bad')
    assert client.get('/api/share/png',params={'id':b}).status_code==422
    fail=client.post('/api/share/export',json={'ids':[b]}).json()
    assert not fail['exported'] and not list(Path(fail['dest']).iterdir())


def test_missing_thumb_and_tracked_variant(lab):
    client, db, add = lab
    iid, orig=add("series/first.png", sharp=True)
    data=orig.read_bytes()
    old=orig.with_name("first_sharp.png")
    out=client.post('/api/image/rename',json=dict(id=iid,name="next")).json()
    saved=Path(out["image"]["path"])
    side=saved.with_name('next_sharp.png')
    assert not orig.exists() and not old.exists() and side.is_file()
    t=client.post('/api/image/delete',json={"ids":[iid],"mode":"trash"}).json()
    assert not saved.exists() and not side.exists()
    assert client.post('/api/image/restore',json={"ids":t['trashIds']}).json()['restored']==1
    record=db.q("SELECT * FROM images WHERE id=?",(iid,),one=True)
    assert Path(record['thumb']).is_file() and saved.read_bytes()==data and side.is_file()
    assert json.loads(record['snapshot'])['sharpenVariant']==side.name
    assert not core.sharpen_image(str(saved),10)
    unknown=add('series/untracked.png')[0]
    sibling=side.with_name('untracked_sharp.png')
    sibling.write_bytes(b'untouched')
    app.image_delete(dict(ids=[unknown]))
    assert sibling.read_bytes()==b'untouched'


def test_scope_index_and_similar(lab):
    client,db,add=lab
    a,p=add("one.png",tags=['blue','sky'])
    b,q=add("two.png",tags=['blue'])
    c=client.post('/api/batches',json={'name':'Series 2'}).json()['id']
    parent=client.post('/api/batch/group',json={'action':'create','name':'Theme'}).json()['project']
    child=client.post('/api/batch/group',json={'action':'create','name':'Child','parent':parent,'ids':[1]}).json()['project']
    assert app.images(project=parent)['total']==2
    assert app.gallery_facets(project=parent)['tags']==[{'v':'blue','n':2},{'v':'sky','n':1}]
    assert app.images(anchor_id=a,scope='all',w=40,h=30,limit=1)['anchor_offset']==1
    assert app.images(scope='all',w=40,h=50)['total']==0
    db.set_settings({"loraPresets":[{"name":"test","id":7,"items":[{"name":"b"},{"name":"a"}]}]})
    assert app.images(scope='all',lora_group=7)['total']==2
    before=app.gallery_revision()['revision']
    db.x("UPDATE images SET snapshot='bad',loras='[]' WHERE id=?",(a,))
    assert app.gallery_revision()['revision']>before
    assert app.images(scope='all',lora_group=7)['total']==1
    assert app.images(scope='all',unet='sample')['total']==1
    db.x("UPDATE tasks SET prompt='test'")
    assert client.get('/api/gallery/same-prompt',params={'id':a}).json()['items'][0]['id']==b
    pair=client.post('/api/gallery/similar',json={'ids':[a,b]}).json()
    assert pair['pairs'][0]['distance']==0 and p.exists() and q.exists()
    plan=[dict(name='Season',ids=[1]),dict(name='Special',ids=[c,9999])]
    assert client.post('/api/batch/organize',json=plan).status_code==409
    assert app.images(project=child)['total']==2
    plan[-1]['ids']=[c]
    assert client.post('/api/batch/organize',json=plan).json()['count']==2
    assert app.images(project=parent)['total']==0
    assert client.get('/api/gallery/regen-policy').json()['batch']==0


def test_migration_aborts_before_writing_and_backup_with_wal(tmp_path, monkeypatch):
    path=tmp_path/'studio.db'
    db=core.DBH(str(path))
    with closing(sqlite3.connect(path)) as c:
        c.execute('PRAGMA user_version=4')
        c.execute('DROP TABLE gallery_facts')
        c.commit()
    with monkeypatch.context() as patch:
        patch.setattr(core.DBH,'_backup',lambda *_:'')
        with pytest.raises(RuntimeError,match='备份失败'):
            core.DBH(str(path))
    assert db.q('PRAGMA user_version',one=True)['user_version']==4
    assert not db.q("SELECT name FROM sqlite_master WHERE name='gallery_facts'")
    core.DBH(str(path))
    monkeypatch.setattr(rollback_db,'DB',path)
    assert Path(str(path)+'.v4.bak') in rollback_db.backups()
    with closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("INSERT INTO tasks(name) VALUES ('wal-committed')")
        c.commit()
        rollback_db.checked_copy(path,tmp_path/'copy.db')
    with closing(sqlite3.connect(tmp_path/'copy.db')) as c:
        assert c.execute("SELECT COUNT(*) FROM tasks WHERE name='wal-committed'").fetchone()[0]==1


def test_new_snapshot_does_not_copy_unrelated_preferences():
    eff=dict(core.DEFAULTS,loraMode='none',loraPresets=[{'name':'unrelated'}],civitaiProxy='local')
    snap,_=core.freeze_plan({'name':'demo','prompt':'sky','seed':0},eff,[],{})
    assert not {'loraPresets','civitaiProxy','loraPicks','loraFixed'}.intersection(snap)
    assert snap['seed']==0 and snap['snapshot_version']==4 and snap['workflow'] and snap['loras']==[]
