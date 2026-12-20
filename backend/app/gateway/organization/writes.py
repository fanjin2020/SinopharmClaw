"""只处理指定唯一键冲突，其他约束错误交由事务回滚。"""

from sqlalchemy.dialects import postgresql, sqlite


async def insert_unique(db, table, keys, **values):
    insert = postgresql.insert if db.bind.dialect.name == "postgresql" else sqlite.insert
    stmt = insert(table).values(**values).on_conflict_do_nothing(index_elements=keys)
    return (await db.execute(stmt)).rowcount == 1
