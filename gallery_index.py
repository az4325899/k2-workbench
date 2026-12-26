"""Rebuildable SQLite gallery projection. Originals and frozen recipes remain authoritative."""
import json

# Pure SQL triggers also work for legacy SQLite clients without a registered UDF.
_FIELDS = """i.id,i.batch_id,i.task_id,i.ratio,
    CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.unet') END,
    CASE WHEN json_valid(i.loras) THEN CASE WHEN json_type(i.loras)='array' THEN
        (SELECT json_group_array(n) FROM
            (SELECT CASE WHEN type='object' THEN json_extract(value,'$.name') END AS n
             FROM json_each(i.loras) ORDER BY n)) END END,
    CASE WHEN json_valid(t.creation_source) THEN json_extract(t.creation_source,'$.origin') END,
    CASE WHEN json_valid(t.creation_source) THEN CASE WHEN json_type(t.creation_source,'$.tags')='array'
        THEN json_extract(t.creation_source,'$.tags') END END"""
_FILL = "INSERT OR REPLACE INTO gallery_facts SELECT " + _FIELDS + " FROM images i LEFT JOIN tasks t ON t.id=i.task_id"
_TICK = "UPDATE gallery_epoch SET revision=revision+1 WHERE id=1;"

def member_key(names):
    return json.dumps(sorted(set(names)), ensure_ascii=False, separators=(',', ':'))


def install(c, rebuild=False):
    if 'parent_id' not in {r[1] for r in c.execute('PRAGMA table_info(projects)')}:
        c.execute('ALTER TABLE projects ADD COLUMN parent_id INTEGER NOT NULL DEFAULT 0')
    c.execute("CREATE TABLE IF NOT EXISTS gallery_epoch(id INTEGER PRIMARY KEY,revision INTEGER NOT NULL)")
    c.execute("INSERT OR IGNORE INTO gallery_epoch VALUES(1,1)")
    c.execute("""CREATE TABLE IF NOT EXISTS gallery_facts(
        id INTEGER PRIMARY KEY,batch_id INTEGER,task_id INTEGER,ratio TEXT,model TEXT,members TEXT,origin TEXT,tags TEXT)""")
    for col in ('batch_id','model','members','task_id'):
        c.execute(f"CREATE INDEX IF NOT EXISTS idx_fact_{col} ON gallery_facts({col},id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_image_task ON images(task_id)")
    for label,event,action in [
        ('insert','INSERT ON images',_FILL+' WHERE i.id=NEW.id;'),
        ('update','UPDATE OF snapshot,loras,ratio,batch_id,task_id ON images',_FILL+' WHERE i.id=NEW.id;'),
        ('meta','UPDATE OF path,rating,fav,prompt,seed,w,h ON images',''),
        ('delete','DELETE ON images','DELETE FROM gallery_facts WHERE id=OLD.id;'),
        ('origin','UPDATE OF creation_source ON tasks',_FILL+' WHERE i.task_id=NEW.id;'),
        ('task','DELETE ON tasks','UPDATE gallery_facts SET origin=NULL,tags=NULL WHERE task_id=OLD.id;'),
        ('name','UPDATE OF name,prompt ON tasks',''),
        ('group','UPDATE OF project_id ON batches',''),
        ('setting','UPDATE ON settings WHEN NEW.key=\'loraPresets\'','')
    ]:
        c.execute(f"CREATE TRIGGER IF NOT EXISTS gallery_{label} AFTER {event} BEGIN {action} {_TICK} END")
    if rebuild or c.execute("SELECT COUNT(*) FROM images").fetchone()[0] != c.execute("SELECT COUNT(*) FROM gallery_facts").fetchone()[0]:
        c.execute('DELETE FROM gallery_facts')
        c.execute(_FILL)
        c.execute(_TICK)
