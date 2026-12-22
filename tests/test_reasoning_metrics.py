from contextvars import Context, copy_context

from panda.ai.reasoning_metrics import get_metrics, record_metric, reset_metrics
from panda.storage.database import DatabaseManager, _migration_v1
from panda.storage.models import CommandHistoryEntry
from panda.storage.repositories import HistoryRepo


def test_history_metrics_round_trip(panda_config):
    db = DatabaseManager(panda_config.db_path)
    try:
        with db.transaction() as conn:
            _migration_v1(conn)
            conn.execute("""INSERT INTO command_history(created_at,source,raw_input,status)
                            VALUES(CURRENT_TIMESTAMP,'text','old','success')""")
        db.initialize()
        repo = HistoryRepo(db)
        assert repo.list_recent()[0].reasoning_metrics == []
        reset_metrics()
        first = dict(model="gemma4:e4b", task="chat", reason="simples", think=False,
                     elapsed_ms=250, input_tokens=None, output_tokens=None)
        second = dict(first, think=True, reason="nova tentativa", input_tokens=210, output_tokens=32)
        record_metric(**first)
        assert Context().run(get_metrics) == []
        snapshot = get_metrics()
        copy_context().run(record_metric, **second)
        assert snapshot == [first]
        key = repo.record(CommandHistoryEntry(raw_input="oi", reasoning_metrics=get_metrics()))
        reset_metrics()
        assert get_metrics() == []
        assert repo.get_by_id(key).reasoning_metrics == [first, second]
    finally:
        db.close()
