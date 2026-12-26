"""月结过程只保留当前账号的分组和请求页。封存时将费用明细分批写入同一事务。"""

from sinopharm.persistence.governance import billing_pages

SIZE = 100


class LedgerPage:
    def __init__(self, db, month, page, review_page, state, search, seal):
        self.db, self.month, self.seal = db, month, seal
        self.start, self.offset = (page - 1) * SIZE, (review_page - 1) * SIZE
        self.state, self.search = state, search.strip().casefold()
        self.items, self.queue, self.chunk = [], [], []
        self.lines = self.reviews = 0
        self.owner = self.last_account = None

    def review(self, kind, subject, label, company=None, revision=0):
        # 未指定归属的运行按账号排序，多个运行只展示一次账号归属操作。
        if kind == "account":
            if self.last_account == subject:
                return
            self.last_account = subject
        if self.state != "all" and self.state != ("assigned" if revision else "pending"):
            return
        if self.search and self.search not in (label + " " + subject).casefold():
            return
        if self.offset <= self.reviews < self.offset + SIZE:
            self.queue.append(dict(kind=kind, subject=subject, label=label, company=company, revision=revision))
        self.reviews += 1

    async def flush(self, buckets, *, final=False):
        for entry in buckets.values():
            if entry["amount"] is not None:
                entry["amount"] = format(entry["amount"], "f")
            if self.start <= self.lines < self.start + SIZE:
                self.items.append(entry)
            self.lines += 1
            if self.seal:
                self.chunk.append(entry)
                if len(self.chunk) == SIZE:
                    await self.store()
        buckets.clear()
        if final and self.chunk:
            await self.store()

    async def store(self):
        await self.db.execute(billing_pages.insert().values(month=self.month, page=(self.lines - 1) // SIZE + 1, items=self.chunk))
        self.chunk = []
