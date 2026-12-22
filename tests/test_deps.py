"""Store singletons built by concurrent first requests."""

import threading

from app.config import Settings
from app.deps import get_metadata_store, reset_store_caches


def test_concurrent_first_requests_share_one_metadata_store(tmp_data_dir):
    reset_store_caches()
    settings = Settings(data_dir=tmp_data_dir)
    barrier = threading.Barrier(8)
    stores, errors = [], []

    def open_store() -> None:
        barrier.wait()
        try:
            stores.append(get_metadata_store(settings))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    reset_store_caches()

    assert errors == []
    assert len({id(store) for store in stores}) == 1
