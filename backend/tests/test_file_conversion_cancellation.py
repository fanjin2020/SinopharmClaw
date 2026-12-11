"""A cancelled conversion must retain its source until its worker exits."""

from __future__ import annotations

import asyncio
import threading

import pytest

from deerflow.utils import file_conversion


@pytest.mark.asyncio
@pytest.mark.parametrize("file_size", [100, 1024 * 1024 + 1], ids=["small", "large"])
@pytest.mark.parametrize("conversion_fails", [False, True], ids=["success", "failure"])
async def test_cancelled_conversion_drains_worker_before_source_cleanup(tmp_path, monkeypatch, conversion_fails, file_size):
    source = tmp_path / "document.pdf"
    source.write_bytes(b"x" * file_size)
    output = tmp_path / "converted.md"
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    source_read = threading.Event()
    cleanup_before_finish = []
    loop = asyncio.get_running_loop()
    worker_started = asyncio.Event()

    loop_thread = threading.get_ident()
    worker_threads = []

    def convert(path, _converter):
        worker_threads.append(threading.get_ident())
        started.set()
        loop.call_soon_threadsafe(worker_started.set)
        try:
            # 内入式回归必须达到测试机构的诊断，
            # 而不是停放等待自身释放的事件回路。
            if worker_threads[0] != loop_thread:
                assert release.wait(timeout=10), "test did not release conversion worker"
            # 转换器在整个转换过程中可以重新打开/读取源。
            assert path.read_bytes().startswith(b"x")
            source_read.set()
            if conversion_fails:
                raise ValueError("synthetic converter failure")
            return "# Converted document"
        finally:
            finished.set()

    monkeypatch.setattr(file_conversion, "_get_pdf_converter", lambda: "auto")
    monkeypatch.setattr(file_conversion, "_do_convert", convert)

    async def ingest():
        try:
            return await file_conversion.convert_file_to_markdown(source, output_path=output)
        finally:
            # UploadIngestionSession 最终去除其私人来源。
            cleanup_before_finish.append(not finished.is_set())
            source.unlink(missing_ok=True)

    task = asyncio.create_task(ingest())
    try:
        await asyncio.wait_for(worker_started.wait(), timeout=10)
        assert started.is_set()
        assert len(worker_threads) == 1
        assert worker_threads[0] != loop_thread, "converter must not block the event loop"
        task.cancel()
        # ield 调度器转弯，不是一站墙-时钟延迟，所以
        # 取消会到达被暂停等待，而工人则被解除活动所持有。
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not cleanup_before_finish, "caller cleaned the source while the converter was still running"
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(finished.wait, 10)
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert cleanup_before_finish == [False]
    assert source_read.is_set()
    assert not source.exists()
    assert not output.exists()
