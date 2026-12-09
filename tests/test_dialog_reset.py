import pytest
from bridge.storage import Store

def test_local_history_reset_preserves_settings_and_update_deduplication(tmp_path):
    store=Store(tmp_path/'history.db')
    store.set('global_prompt','keep this')
    store.create(7,'a');store.create(8,'b')
    store.execute("INSERT INTO messages(id,dialog,role,content) VALUES(1,1,'user','private')")
    store.execute("INSERT INTO inbox(id,payload,status) VALUES(99,'private request','running')")
    with pytest.raises(ValueError):store.reset_dialogs()
    assert len(store.rows('SELECT id FROM dialogs'))==2
    store.execute("UPDATE inbox SET status='done'")
    store.reset_dialogs()
    assert not store.rows('SELECT id FROM messages')
    assert store.rows('SELECT payload FROM inbox WHERE id=99')[0]['payload']=='{}'
    assert store.get('global_prompt')=='keep this'
    assert store.create(7,'a')==1
    store.db.close()
