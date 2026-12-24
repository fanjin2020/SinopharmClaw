"""local_fs backend -- the default blob store (content-addressed files).

Holds the store class (:mod:`local_fs_store`): content-addressed files under
``<root>/<kind>/<sha256[:2]>/<sha256>`` plus a JSON sidecar carrying what the
bytes cannot say, published atomically and verified on read.
"""

from .local_fs_store import LocalFsBlobStore

#: Class: `~sinopharm.storage.contract.BlobStore`
# 子类此:后端曝光。 被工厂发现
# ``_scan_backends`` 下放:文件夹名下的机制 ``local_fs``.
STORE_CLASS = LocalFsBlobStore
