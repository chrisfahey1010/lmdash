import sys

import pytest


def test_physical_only_and_unavailable():
    from lmdash.windows_telemetry import ram_info
    assert ram_info(lambda: (20, 4)) == {'total_bytes': 20, 'available_bytes': 4, 'used_bytes': 16}
    for bad in [(0, 0), (1, -1), (2, 3), (True, 0)]:
        assert ram_info(lambda: bad) is None

    def unavailable():
        raise OSError()
    assert ram_info(unavailable) is None


def test_dedicated_usage_requires_unique_adapter_luid():
    from lmdash.windows_telemetry import gpu_info
    adapters = [('one', 'GPU', 100, 900), ('two', 'Integrated', 50, 500)]
    def read():
        return adapters, [('two', 25), ('one', 45)]
    assert gpu_info(None, read) is None
    assert gpu_info('GPU', read) == {'name': 'GPU', 'total_bytes': 100, 'used_bytes': 45,
                                     'shared_capacity_bytes': 900, 'kind': 'dedicated'}
    assert gpu_info('GPU', lambda: (adapters, [('two', 10)])) is None
    assert gpu_info('GPU', lambda: (adapters, [('one', 101)])) is None
    assert gpu_info('GPU', lambda: (adapters, [('one', 1), ('one', 2)])) is None
    adapters.append(('three', 'GPU', 100, 900))
    assert gpu_info('GPU', read) is None


@pytest.mark.skipif(sys.platform != 'win32', reason='native Windows memory counters')
def test_native_memory():
    from lmdash.windows_telemetry import ram_info, gpu_info
    assert ram_info()['total_bytes'] > 0
    gpu = gpu_info()
    assert not gpu or 0 <= gpu['used_bytes'] <= gpu['total_bytes']
