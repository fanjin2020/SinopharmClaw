"""不同方言共用的绑定参数列表。空授权直接生成假条件。"""

from itertools import batched

import sqlalchemy as sa


def in_batches(column, values):
    batches = [column.in_(batch) for batch in batched(values, 900)]
    return sa.or_(*batches) if batches else sa.false()
