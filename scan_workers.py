"""Bounded thread-pool scheduling; callbacks stay on the coordinator thread."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED


def parallel_results(items, operation, cancel, workers=4):
    if not isinstance(workers, int) or not 1 <= workers <= 16:
        raise ValueError('工作线程数必须在 1 到 16 之间')
    iterator = iter(items)
    pending = {}
    exhausted = False
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='image-scan') as pool:
        try:
            while not cancel():
                while not exhausted and len(pending) < workers * 2 and not cancel():
                    try:
                        item = next(iterator)
                    except StopIteration:
                        exhausted = True
                        break
                    if cancel():
                        break
                    pending[pool.submit(operation, item)] = item
                if not pending:
                    break
                done, _ = wait(pending, timeout=.1, return_when=FIRST_COMPLETED)
                for future in done:
                    item = pending.pop(future)
                    if cancel():
                        return
                    try:
                        result = future.result()
                    except Exception as error:
                        yield item, None, error
                    else:
                        yield item, result, None
        finally:
            for future in pending:
                future.cancel()
            # Let only already-running file operations finish before returning.
